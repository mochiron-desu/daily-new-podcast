"""End-to-end daily podcast pipeline orchestrator."""

from __future__ import annotations

import logging
from collections import Counter
from dataclasses import dataclass, replace
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from opentelemetry import trace

from .config import AppConfig
from .harvester import build_dossier, build_weekly_dossier, harvest_feeds
from .harvester.chronicle_dossier import build_chronicle_dossier
from .harvester.chronicle_engine import (
    CATEGORY_DISPLAY_NAMES,
    ensure_chronicle_bank_fresh,
    harvest_category_topics,
    load_chronicle_topics,
    select_today_chronicle_topic,
)
from .harvester.debate_dossier import build_debate_dossier
from .harvester.topic_engine import (
    DebateTopic,
    SidePerspective,
    ensure_topic_bank_fresh,
    fetch_1000wordphilosophy_topics,
    load_local_topics,
    select_today_topic,
)
from .memory import (
    CustomEpisodeRecord,
    StateDB,
    build_continuity_prompt,
    build_weekly_synthesis_prompt,
    match_developing_arcs,
)
from .memory.b2_sync import download_state_db, upload_state_db
from .memory.chronicle_prompt import build_chronicle_prompt
from .memory.debate_prompt import build_debate_prompt
from .notifications import TelegramNotifier
from .processor import master_episode_audio, transcribe_audio_to_vtt
from .producer import NotebookLMAuthError, generate_ephemeral_audio
from .publisher import PublisherBackend, build_publisher
from .publisher.github_pages import (
    merge_and_publish_show_rss,
    publish_dossier_to_github_pages,
    push_staged_github_pages_bundle,
    stage_transcript_for_github_pages,
)
from .utils import ensure_dir, now_in_timezone

logger = logging.getLogger(__name__)
_tracer = trace.get_tracer(__name__)


@dataclass(frozen=True)
class PipelineResult:
    episode_date: str
    status: str  # published | skipped_already_published | skipped_locked | dry_run_complete | failed
    title: str
    node_id: str
    audio_path: str = ""
    remote_media_url: str = ""
    dossier_md_path: str = ""
    dossier_pdf_path: str = ""
    prompt_path: str = ""
    transcript_vtt_path: str = ""
    error_kind: str = ""
    error_message: str = ""


def prune_storage_artifacts(storage: Any, *, preserve_mp3: bool = False) -> int:
    """Remove historical dossiers, prompts, transcripts, and optionally mp3 episodes to save volume disk."""
    deleted = 0
    dirs_to_clean = [
        getattr(storage, "dossiers_dir", None),
        getattr(storage, "prompts_dir", None),
        getattr(storage, "transcripts_dir", None),
    ]
    for folder in dirs_to_clean:
        if folder is not None and Path(folder).is_dir():
            for item in Path(folder).iterdir():
                if item.is_file():
                    item.unlink(missing_ok=True)
                    deleted += 1

    episodes_dir = getattr(storage, "episodes_dir", None)
    if not preserve_mp3 and episodes_dir is not None and Path(episodes_dir).is_dir():
        for item in Path(episodes_dir).iterdir():
            if item.is_file() and item.suffix in {".mp3", ".m4a"}:
                item.unlink(missing_ok=True)
                deleted += 1

    return deleted


def _build_episode_description(
    episode_date: date,
    show_title: str,
    clusters: list,
    matched_arcs: list,
) -> str:
    lines: list[str] = [
        f"{show_title} ({episode_date.strftime('%b %d, %Y')}):",
    ]
    seen_cats: set[str] = set()
    picked: list = []
    # Pick top story from distinct categories first to ensure balanced show notes
    for cluster in clusters:
        if cluster.category not in seen_cats:
            picked.append(cluster)
            seen_cats.add(cluster.category)
        if len(picked) >= 5:
            break
    if len(picked) < 4:
        for cluster in clusters:
            if cluster not in picked:
                picked.append(cluster)
            if len(picked) >= 4:
                break
    for cluster in picked:
        lines.append(f"• [{cluster.category}] {cluster.headline}")
    if matched_arcs and len("\n".join(lines)) < 380:
        lines.append(f"Updates: {', '.join(a.title[:45] for a in matched_arcs[:2])}")
    text = "\n".join(lines).strip()
    if len(text) > 495:
        text = text[:492].rstrip() + "..."
    return text


async def run_daily_pipeline(
    cfg: AppConfig,
    db: StateDB | None = None,
    publisher: PublisherBackend | None = None,
    notifier: TelegramNotifier | None = None,
    *,
    target_date: date | None = None,
    dry_run: bool = False,
    skip_notebooklm: bool = False,
    force: bool = False,
    weekly: bool | None = None,
) -> PipelineResult:
    """Execute the daily news podcast pipeline idempotently for target_date."""
    with _tracer.start_as_current_span("pipeline.run_once") as span:
        span.set_attribute("podcast.show_id", cfg.podcast.show_id)
        result = await _run_daily_pipeline_impl(
            cfg,
            db=db,
            publisher=publisher,
            notifier=notifier,
            target_date=target_date,
            dry_run=dry_run,
            skip_notebooklm=skip_notebooklm,
            force=force,
            weekly=weekly,
        )
        span.set_attribute("podcast.episode_date", result.episode_date)
        span.set_attribute("podcast.status", result.status)
        return result


async def _run_daily_pipeline_impl(
    cfg: AppConfig,
    db: StateDB | None = None,
    publisher: PublisherBackend | None = None,
    notifier: TelegramNotifier | None = None,
    *,
    target_date: date | None = None,
    dry_run: bool = False,
    skip_notebooklm: bool = False,
    force: bool = False,
    weekly: bool | None = None,
) -> PipelineResult:
    ensure_dir(cfg.storage.root)
    if db is None and cfg.backblaze.enabled and not dry_run:
        try:
            await download_state_db(cfg.backblaze, cfg.podcast.show_id, cfg.storage.db_path)
        except Exception as b2_exc:
            logger.warning("B2 state download failed (continuing with local state): %s", b2_exc)

    state_db = db or StateDB(cfg.storage.db_path)
    pub = publisher or build_publisher(cfg, state_db)
    tg = notifier or TelegramNotifier(cfg.telegram)

    ep_date = target_date or now_in_timezone(cfg.schedule.timezone).date()
    date_str = ep_date.isoformat()
    custom_episode: CustomEpisodeRecord | None = None
    if cfg.podcast.show_type == "debate":
        custom_episode = state_db.get_next_custom_episode()
    if cfg.podcast.show_type != "news":
        is_weekly = False
    elif weekly is not None:
        is_weekly = weekly
    else:
        day_name = ep_date.strftime("%A").lower()
        is_weekly = bool(
            cfg.podcast.weekly_synthesis_day
            and cfg.podcast.weekly_synthesis_day.strip().lower() == day_name
        )

    title_tmpl = (
        cfg.podcast.weekly_title_template if is_weekly else cfg.podcast.episode_title_template
    )
    episode_title = title_tmpl.format(
        date=date_str,
        topic=custom_episode.title if custom_episode else cfg.podcast.show_title,
    )
    effective_podcast_cfg = (
        replace(cfg.podcast, audio_length=cfg.podcast.weekly_audio_length)
        if is_weekly
        else cfg.podcast
    )
    node_id = cfg.failover.node_id

    async def _notify(stage: str, detail: str = "", *, status: str = "info") -> None:
        if dry_run:
            return
        await tg.send_stage(
            stage,
            detail,
            status=status,
            episode_date=ep_date,
            node_id=node_id,
            show_title=cfg.podcast.show_title,
        )

    if not force and cfg.schedule.run_days:
        today_weekday = ep_date.strftime("%A").lower()
        if today_weekday not in cfg.schedule.run_days:
            logger.info(
                "Skipping run for %s (%s): scheduled run_days=%s.",
                date_str,
                today_weekday,
                list(cfg.schedule.run_days),
            )
            return PipelineResult(
                episode_date=date_str,
                status="skipped_off_day",
                title=episode_title,
                node_id=node_id,
            )

    if not force:
        local_ep = state_db.get_episode_by_date(ep_date)
        if local_ep is not None and local_ep.status == "published":
            logger.info("Episode for %s already marked published locally.", date_str)
            return PipelineResult(
                episode_date=date_str,
                status="skipped_already_published",
                title=local_ep.title,
                node_id=local_ep.source_node or node_id,
                audio_path=local_ep.audio_path,
                remote_media_url=local_ep.remote_media_url,
            )

        if not dry_run:
            try:
                existing_remote = await pub.has_episode_for_date(ep_date, episode_title)
            except Exception as exc:
                logger.warning("Remote duplicate check failed (continuing cautiously): %s", exc)
                existing_remote = None

            if existing_remote is not None:
                logger.info(
                    "Episode for %s already exists on remote publisher (%s). Syncing state.",
                    date_str,
                    existing_remote.title,
                )
                state_db.upsert_episode(
                    episode_date=ep_date,
                    title=existing_remote.title,
                    status="published",
                    source_node="remote-detected",
                    remote_media_url=existing_remote.media_url,
                )
                return PipelineResult(
                    episode_date=date_str,
                    status="skipped_already_published",
                    title=existing_remote.title,
                    node_id="remote-detected",
                    remote_media_url=existing_remote.media_url,
                )

    acquired, existing_lock = state_db.acquire_lock(
        ep_date,
        node_id=node_id,
        node_priority=cfg.failover.node_priority,
        ttl_seconds=cfg.schedule.lock_ttl_seconds,
    )
    if not acquired:
        logger.info(
            "Skipping run for %s: locked by '%s' until %s",
            date_str,
            existing_lock.owner_node_id,
            existing_lock.expires_at,
        )
        return PipelineResult(
            episode_date=date_str,
            status="skipped_locked",
            title=episode_title,
            node_id=existing_lock.owner_node_id,
        )

    raw_m4a_path = cfg.storage.episodes_dir / f"{date_str}_raw.m4a"
    final_mp3_path = cfg.storage.episodes_dir / f"{date_str}.mp3"

    try:
        if not dry_run:
            state_db.upsert_episode(
                episode_date=ep_date,
                title=episode_title,
                status="running",
                source_node=node_id,
            )
            await _notify(
                "Pipeline Started",
                f"Format: `{cfg.podcast.audio_format}` / `{cfg.podcast.audio_length}`\n"
                f"Feeds configured: {len(cfg.feeds)}",
                status="running",
            )

        # Ingestion & Dossier Compilation
        if cfg.podcast.show_type == "chronicle":
            topics_dir = cfg.podcast.topics_dir or (cfg.base_dir / "topics" / cfg.podcast.show_id)
            try:
                ensure_chronicle_bank_fresh(topics_dir, state_db, min_unplayed_per_category=4)
            except Exception as refresh_exc:
                logger.warning("Chronicle topic auto-replenish warning: %s", refresh_exc)

            available_chronicle_topics = load_chronicle_topics(topics_dir)
            if not available_chronicle_topics:
                for cat in CATEGORY_DISPLAY_NAMES:
                    available_chronicle_topics.extend(harvest_category_topics(cat, limit=5))
            if not available_chronicle_topics:
                raise RuntimeError("No chronicle topics could be loaded or harvested.")

            chronicle_topic = select_today_chronicle_topic(
                available_chronicle_topics,
                state_db,
                ep_date,
                topics_dir=topics_dir,
            )
            logger.info(
                "Selected chronicle topic: '%s' (category=%s, source=%s)",
                chronicle_topic.title,
                chronicle_topic.category,
                chronicle_topic.source_name,
            )
            episode_title = cfg.podcast.episode_title_template.format(
                date=date_str,
                topic=chronicle_topic.title,
            )
            dossier = build_chronicle_dossier(
                topic=chronicle_topic,
                episode_date=ep_date,
                show_title=cfg.podcast.show_title,
                dossiers_dir=cfg.storage.dossiers_dir,
            )
            prompt_text, prompt_path = build_chronicle_prompt(
                episode_date=ep_date,
                show_title=cfg.podcast.show_title,
                topic=chronicle_topic,
                prompts_dir=cfg.storage.prompts_dir,
                audio_format=cfg.podcast.audio_format,
                audio_length=cfg.podcast.audio_length,
            )
            cat_label = CATEGORY_DISPLAY_NAMES.get(
                chronicle_topic.category, chronicle_topic.category.replace("_", " ").title()
            )
            description = (
                f"{cfg.podcast.show_title} ({ep_date.strftime('%b %d, %Y')}) - {cat_label}\n"
                f"{chronicle_topic.title}\n"
                f"{chronicle_topic.summary[:260]}"
            ).strip()[:495]
            clusters = []
            matched_arcs = []
        elif cfg.podcast.show_type == "debate":
            if custom_episode is not None:
                topic = DebateTopic(
                    id=f"custom-{custom_episode.queue_id}",
                    title=custom_episode.title,
                    category="custom",
                    question=custom_episode.title,
                    side_a=SidePerspective(
                        name="The strongest position supported by the supplied material",
                        thinkers="As identified from the supplied material",
                        thesis="Build the strongest charitable case supported by the source material.",
                    ),
                    side_b=SidePerspective(
                        name="The strongest opposing position",
                        thinkers="As identified from the supplied material",
                        thesis="Build the strongest serious objection or alternative interpretation supported by the source material.",
                    ),
                    thought_experiment=(
                        "Use the concrete cases, examples, or dilemmas in the supplied material. "
                        "If none are present, construct a clearly labeled test case without inventing factual claims."
                    ),
                    reading_excerpt=custom_episode.material,
                )
                logger.info("Using queued custom episode material: '%s'", custom_episode.title)
            else:
                topic = None
            topics_dir = cfg.podcast.topics_dir or (cfg.base_dir / "topics")
            if topic is None:
                # Auto-replenish from the web if unplayed topics run low
                try:
                    ensure_topic_bank_fresh(topics_dir, state_db, min_unplayed_threshold=4)
                except Exception as refresh_exc:
                    logger.warning("Topic auto-replenish warning: %s", refresh_exc)

                available_topics = load_local_topics(topics_dir)
                if not available_topics:
                    available_topics = fetch_1000wordphilosophy_topics(limit=10)
                if not available_topics:
                    raise RuntimeError("No debate topics could be loaded or fetched from topic bank.")

                topic = select_today_topic(
                    available_topics,
                    state_db,
                    ep_date,
                    topics_dir=topics_dir,
                )
            logger.info("Selected debate topic: '%s' (category=%s)", topic.title, topic.category)
            episode_title = cfg.podcast.episode_title_template.format(
                date=date_str,
                topic=topic.title,
            )

            dossier = build_debate_dossier(
                topic=topic,
                episode_date=ep_date,
                show_title=cfg.podcast.show_title,
                dossiers_dir=cfg.storage.dossiers_dir,
            )
            prompt_text, prompt_path = build_debate_prompt(
                episode_date=ep_date,
                show_title=cfg.podcast.show_title,
                topic=topic,
                prompts_dir=cfg.storage.prompts_dir,
                audio_format=cfg.podcast.audio_format,
                audio_length=cfg.podcast.audio_length,
            )
            desc_lines = [
                f"{cfg.podcast.show_title}: {topic.title} ({ep_date.strftime('%b %d, %Y')})",
                f"Question: {topic.question}",
                f"• {topic.side_a.name} ({topic.side_a.thinkers})",
                f"• {topic.side_b.name} ({topic.side_b.thinkers})",
            ]
            if topic.thought_experiment:
                desc_lines.append(f"Focus: {topic.thought_experiment[:140]}...")
            description = "\n".join(desc_lines).strip()
            clusters = []
            matched_arcs = []
        else:
            # 1. Harvest & cluster RSS news
            clusters = await harvest_feeds(cfg.feeds, cfg.harvester)

            # 2. Match against developing story arcs
            developing_arcs = state_db.get_developing_arcs()
            matched_arcs = match_developing_arcs(
                developing_arcs,
                clusters,
                threshold=cfg.harvester.arc_match_threshold,
            )

            # 3. Build Markdown + PDF dossier and Continuity / Weekly Synthesis Prompt
            if is_weekly:
                since_date = ep_date - timedelta(days=6)
                weekly_arcs = state_db.get_arcs_since(since_date)
                weekly_episodes = state_db.get_episodes_since(since_date, before_date=ep_date)
                dossier = build_weekly_dossier(
                    episode_date=ep_date,
                    show_title=cfg.podcast.show_title,
                    weekly_arcs=weekly_arcs,
                    weekly_episodes=weekly_episodes,
                    fresh_clusters=clusters,
                    matched_arcs=matched_arcs,
                    dossiers_dir=cfg.storage.dossiers_dir,
                    cfg=cfg.harvester,
                )
                prompt_text, prompt_path = build_weekly_synthesis_prompt(
                    episode_date=ep_date,
                    show_title=cfg.podcast.show_title,
                    weekly_arcs=weekly_arcs,
                    weekly_episodes=weekly_episodes,
                    fresh_clusters=clusters,
                    prompts_dir=cfg.storage.prompts_dir,
                )
                arc_titles = [f"• [Arc] {a.title}" for a in weekly_arcs[:3]]
                fresh_titles = [f"• [{c.category}] {c.headline}" for c in clusters[:2]]
                desc_body = "\n".join(arc_titles + fresh_titles)
                description = (
                    f"{cfg.podcast.show_title} Week in Review ({ep_date.strftime('%b %d, %Y')}):\n"
                    f"{desc_body}"
                ).strip()[:495]
            else:
                dossier = build_dossier(
                    episode_date=ep_date,
                    show_title=cfg.podcast.show_title,
                    clusters=clusters,
                    matched_arcs=matched_arcs,
                    dossiers_dir=cfg.storage.dossiers_dir,
                    cfg=cfg.harvester,
                )
                prompt_text, prompt_path = build_continuity_prompt(
                    episode_date=ep_date,
                    show_title=cfg.podcast.show_title,
                    matched_arcs=matched_arcs,
                    clusters=clusters,
                    prompts_dir=cfg.storage.prompts_dir,
                    audio_format=cfg.podcast.audio_format,
                    audio_length=cfg.podcast.audio_length,
                )
                description = _build_episode_description(
                    ep_date, cfg.podcast.show_title, clusters, matched_arcs
                )

        if dry_run or skip_notebooklm:
            logger.info(
                "Dry run / skip-notebooklm complete for %s. Dossier=%s, Prompt=%s",
                date_str,
                dossier.pdf_path,
                prompt_path,
            )
            return PipelineResult(
                episode_date=date_str,
                status="dry_run_complete",
                title=episode_title,
                node_id=node_id,
                dossier_md_path=str(dossier.markdown_path),
                dossier_pdf_path=str(dossier.pdf_path),
                prompt_path=str(prompt_path),
            )

        if cfg.podcast.show_type == "chronicle":
            await _notify(
                "Chronicle Dossier Ready",
                f"Subject: *{chronicle_topic.title}*\n"
                f"Category: `{chronicle_topic.category}`\n"
                f"Source: {chronicle_topic.source_name}",
                status="info",
            )
        elif cfg.podcast.show_type == "debate":
            await _notify(
                "Debate Dossier Ready",
                f"Topic: *{topic.title}*\nCategory: `{topic.category}`\nQuestion: {topic.question}",
                status="info",
            )
        else:
            cat_counts = Counter(c.category for c in clusters)
            cat_summary = ", ".join(f"{cat}: {cnt}" for cat, cnt in cat_counts.items())
            await _notify(
                "News Harvested & Dossier Ready",
                f"Clusters: {len(clusters)} ({cat_summary})\n"
                f"Matched developing arcs: {len(matched_arcs)}",
                status="info",
            )

        # 4. Generate ephemeral NotebookLM audio overview (.m4a)
        await _notify(
            "Generating NotebookLM Audio",
            f"Uploading `{dossier.pdf_path.name}` and generating `{effective_podcast_cfg.audio_format}` ({effective_podcast_cfg.audio_length}) overview...",
            status="running",
        )
        await generate_ephemeral_audio(
            episode_date=ep_date,
            dossier_path=dossier.pdf_path,
            prompt_text=prompt_text,
            output_audio_path=raw_m4a_path,
            notebooklm_cfg=cfg.notebooklm,
            podcast_cfg=effective_podcast_cfg,
            storage_root=cfg.storage.root,
            prefer_writable_seed=(cfg.failover.node_role == "primary"),
        )
        raw_kb = raw_m4a_path.stat().st_size // 1024
        await _notify(
            "NotebookLM Audio Downloaded",
            f"Raw audio downloaded (`{raw_kb} KB`). Starting ffmpeg mastering...",
            status="info",
        )

        # 5. Master broadcast MP3 via ffmpeg
        mastered_mp3 = master_episode_audio(
            raw_audio_path=raw_m4a_path,
            output_mp3_path=final_mp3_path,
            episode_title=episode_title,
            episode_date=ep_date,
            podcast_cfg=cfg.podcast,
            ffmpeg_bin=cfg.ffmpeg_bin,
        )
        raw_m4a_path.unlink(missing_ok=True)
        mp3_kb = mastered_mp3.stat().st_size // 1024

        # 5b. Optional zero-CPU WebVTT transcription via Groq Whisper free tier
        transcripts_dir = cfg.storage.transcripts_dir or (cfg.storage.root / "transcripts")
        generated_vtt = await transcribe_audio_to_vtt(
            audio_path=mastered_mp3,
            output_vtt_path=transcripts_dir / f"{date_str}.vtt",
            cfg=cfg.transcription,
            language=cfg.podcast.language,
            ffmpeg_bin=cfg.ffmpeg_bin,
        )

        await _notify(
            "Audio Mastered & Uploading",
            f"Mastered `{mastered_mp3.name}` ({mp3_kb} KB). Publishing to `{cfg.publisher_backend}`...",
            status="info",
        )

        # 6. Publish to Internet Archive (or configured backend)
        published = await pub.publish(
            audio_path=mastered_mp3,
            title=episode_title,
            description=description,
            episode_date=ep_date,
        )

        # 6b. Update show-specific Spotify RSS feed & stage/push to GitHub Pages in a single commit
        if cfg.publisher_backend == "internet_archive" and published.media_url:
            ep_guid = f"{cfg.podcast.show_id.replace('_', '-')}-{date_str}"
            staged_vtt: Path | None = None
            transcript_public_url = ""
            if generated_vtt is not None:
                vtt_res = stage_transcript_for_github_pages(
                    base_dir=cfg.base_dir,
                    show_id_hint=cfg.podcast.show_id,
                    episode_date=date_str,
                    vtt_path=generated_vtt,
                )
                if vtt_res is not None:
                    staged_vtt, transcript_public_url = vtt_res

            staged_rss = merge_and_publish_show_rss(
                base_dir=cfg.base_dir,
                show_id_hint=cfg.podcast.show_id,
                episode_guid=ep_guid,
                title=published.title,
                description=description,
                pub_date=now_in_timezone(cfg.schedule.timezone),
                media_url=published.media_url,
                audio_path=mastered_mp3,
                transcript_url=transcript_public_url,
                auto_push=False,
            )
            staged_dossier = publish_dossier_to_github_pages(
                base_dir=cfg.base_dir,
                show_id_hint=cfg.podcast.show_id,
                episode_date=date_str,
                episode_guid=ep_guid,
                title=published.title,
                dossier_md_path=dossier.markdown_path,
                category=(
                    chronicle_topic.category
                    if cfg.podcast.show_type == "chronicle"
                    else (
                        topic.category
                        if cfg.podcast.show_type == "debate"
                        else ("Weekly Synthesis" if is_weekly else "")
                    )
                ),
                transcript_url=transcript_public_url,
                auto_push=False,
            )
            staged_files = [p for p in (staged_rss, staged_dossier, staged_vtt) if p is not None]
            if staged_dossier is not None:
                manifest_file = staged_dossier.parent / "manifest.json"
                if manifest_file.is_file():
                    staged_files.append(manifest_file)
            if staged_files:
                push_staged_github_pages_bundle(
                    cfg.base_dir,
                    staged_files,
                    commit_message=f"chore(publish): {cfg.podcast.show_id} {date_str} feed and dossier",
                )

        # 7. Persist episode & update continuity memory
        if cfg.podcast.show_type == "chronicle":
            state_db.upsert_episode(
                episode_date=ep_date,
                title=published.title,
                status="published",
                source_node=node_id,
                audio_path=str(mastered_mp3),
                remote_media_url=published.media_url,
                summary_text=description,
                topics_covered=[chronicle_topic.title],
            )
            state_db.record_topic_aired(
                topic_id=chronicle_topic.id,
                category=chronicle_topic.category,
                title=chronicle_topic.title,
                episode_date=ep_date,
                source_url=chronicle_topic.source_urls[0] if chronicle_topic.source_urls else "",
            )
            summary_preview = (
                f"• [{chronicle_topic.category}] {chronicle_topic.title}\n"
                f"• Source: {chronicle_topic.source_name}"
            )
        elif cfg.podcast.show_type == "debate":
            state_db.upsert_episode(
                episode_date=ep_date,
                title=published.title,
                status="published",
                source_node=node_id,
                audio_path=str(mastered_mp3),
                remote_media_url=published.media_url,
                summary_text=description,
                topics_covered=[topic.title],
            )
            state_db.record_topic_aired(
                topic_id=topic.id,
                category=topic.category,
                title=topic.title,
                episode_date=ep_date,
                source_url=topic.source_urls[0] if topic.source_urls else "",
            )
            if custom_episode is not None:
                state_db.consume_custom_episode(custom_episode.queue_id)
            summary_preview = f"• [{topic.category}] {topic.title}\n• Q: {topic.question}"
        else:
            topics = [c.headline for c in clusters[:8]]
            state_db.upsert_episode(
                episode_date=ep_date,
                title=published.title,
                status="published",
                source_node=node_id,
                audio_path=str(mastered_mp3),
                remote_media_url=published.media_url,
                summary_text=description,
                topics_covered=topics,
            )
            state_db.update_story_arcs_after_episode(
                episode_date=ep_date,
                matched_arcs=matched_arcs,
                all_clusters=clusters,
                source_node=node_id,
                stale_arc_days=cfg.harvester.stale_arc_days,
            )
            summary_preview = "\n".join(f"• [{c.category}] {c.headline}" for c in clusters[:4])

        # 7b. Sync updated state.sqlite back to Backblaze B2 (if enabled)
        if cfg.backblaze.enabled and not dry_run:
            try:
                await upload_state_db(cfg.backblaze, cfg.podcast.show_id, cfg.storage.db_path)
            except Exception as b2_exc:
                logger.warning("B2 state upload failed (episode still published): %s", b2_exc)

        await _notify(
            "Episode Published",
            f"*{published.title}*\n"
            f"Media: {published.media_url or 'local'}\n\n"
            f"{summary_preview}",
            status="success",
        )

        # 8. Send generated artifacts via Telegram (if enabled)
        if cfg.telegram.send_artifacts and tg.enabled:
            logger.info("Sending podcast media and dossier artifacts via Telegram for %s", date_str)
            if mastered_mp3.is_file():
                await tg.send_audio(
                    mastered_mp3,
                    title=published.title,
                    performer=cfg.podcast.show_title,
                    caption=f"🎙️ *{published.title}*",
                )
            if cfg.telegram.send_pdf and dossier.pdf_path.is_file():
                await tg.send_document(
                    dossier.pdf_path,
                    caption=f"📄 {cfg.podcast.show_title} Dossier ({date_str})",
                )

        # 9. Clean up generated media/build artifacts to save volume storage
        if cfg.storage.cleanup_after_publish:
            logger.info("Cleaning up generated build artifacts for %s from storage", date_str)
            pruned_count = prune_storage_artifacts(
                cfg.storage,
                preserve_mp3=(cfg.publisher_backend == "local_rss"),
            )
            logger.info("Pruned %d storage artifacts", pruned_count)

        logger.info("Pipeline completed successfully for %s on node '%s'", date_str, node_id)
        return PipelineResult(
            episode_date=date_str,
            status="published",
            title=published.title,
            node_id=node_id,
            audio_path=str(mastered_mp3),
            remote_media_url=published.media_url,
            dossier_md_path=str(dossier.markdown_path),
            dossier_pdf_path=str(dossier.pdf_path),
            prompt_path=str(prompt_path),
            transcript_vtt_path=str(generated_vtt) if generated_vtt else "",
        )

    except NotebookLMAuthError as exc:
        logger.error("NotebookLM auth failure on node '%s': %s", node_id, exc)
        if not dry_run:
            state_db.upsert_episode(
                episode_date=ep_date,
                title=episode_title,
                status="failed",
                source_node=node_id,
                error_kind="auth_error",
                error_message=str(exc),
            )
            await _notify(
                "Pipeline Failed (NotebookLM Auth)",
                f"Error: `{exc}`\nRefresh NotebookLM cookies or let local failover handle it.",
                status="failure",
            )
        return PipelineResult(
            episode_date=date_str,
            status="failed",
            title=episode_title,
            node_id=node_id,
            error_kind="auth_error",
            error_message=str(exc),
        )

    except Exception as exc:
        logger.exception("Pipeline failed on node '%s' for %s", node_id, date_str)
        error_kind = type(exc).__name__
        if not dry_run:
            state_db.upsert_episode(
                episode_date=ep_date,
                title=episode_title,
                status="failed",
                source_node=node_id,
                error_kind=error_kind,
                error_message=str(exc),
            )
            await _notify(
                f"Pipeline Failed ({error_kind})",
                f"Error: `{exc}`",
                status="failure",
            )
        return PipelineResult(
            episode_date=ep_date,
            status="failed",
            title=episode_title,
            node_id=node_id,
            error_kind=error_kind,
            error_message=str(exc),
        )

    finally:
        state_db.release_lock(ep_date, node_id)

