"""GitHub Pages RSS feed & artwork publisher (never commits MP3 audio files)."""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

import feedparser

from ..shows import ShowDefinition, load_shows_registry, resolve_show_paths
from ..utils import atomic_write_bytes, ensure_dir
from .feed_validator import validate_rss_feed_xml
from .spotify_rss import RssEpisodeInput, build_spotify_rss_xml, get_mp3_duration_seconds

logger = logging.getLogger(__name__)


def stage_show_for_github_pages(
    base_dir: Path,
    show: ShowDefinition,
    feed_xml_bytes: bytes,
    *,
    docs_dir_name: str = "docs",
) -> Path:
    """Write show RSS feed and artwork into docs/podcasts/ for GitHub Pages."""
    docs_podcasts = base_dir / docs_dir_name / "podcasts"
    ensure_dir(docs_podcasts)

    target_feed = docs_podcasts / show.feed_filename
    atomic_write_bytes(target_feed, feed_xml_bytes)

    # Also keep show-wise local copy in podcasts/<show_id>/feed.xml
    show_paths = resolve_show_paths(base_dir, show.id, create=True)
    atomic_write_bytes(show_paths.feed_xml_path, feed_xml_bytes)

    if show.artwork_path:
        src_art = base_dir / show.artwork_path
        if src_art.is_file():
            art_dir = docs_podcasts / show.id / "artwork"
            ensure_dir(art_dir)
            shutil.copy2(src_art, art_dir / src_art.name)
            shutil.copy2(src_art, show_paths.artwork_dir / src_art.name)

    return target_feed


def push_github_pages(
    base_dir: Path,
    show: ShowDefinition,
    *,
    docs_dir_name: str = "docs",
    commit_message: str | None = None,
) -> bool:
    """Commit and push only RSS feeds and artwork in docs/podcasts/ when enabled."""
    if os.getenv("GITHUB_PAGES_AUTO_PUSH", "false").lower() not in {"1", "true", "yes"}:
        logger.info("GITHUB_PAGES_AUTO_PUSH is disabled; staged feed at %s/podcasts/%s", docs_dir_name, show.feed_filename)
        return False

    docs_podcasts = f"{docs_dir_name}/podcasts"
    msg = commit_message or f"chore(rss): update {show.id} podcast feed"
    subprocess.run(["git", "add", docs_podcasts], cwd=str(base_dir), check=True)
    diff = subprocess.run(["git", "diff", "--cached", "--quiet"], cwd=str(base_dir))
    if diff.returncode == 0:
        logger.info("No RSS changes to push for %s.", show.id)
        return False

    subprocess.run(["git", "commit", "-m", msg], cwd=str(base_dir), check=True)
    subprocess.run(["git", "push"], cwd=str(base_dir), check=True)
    logger.info("Pushed updated RSS feed for %s to GitHub Pages.", show.id)
    return True


def _parse_existing_rss_episodes(feed_path: Path) -> list[RssEpisodeInput]:
    if not feed_path.is_file():
        return []
    parsed = feedparser.parse(str(feed_path))
    items: list[RssEpisodeInput] = []
    for entry in parsed.entries:
        media_url = ""
        size_bytes = 0
        for link in entry.get("links", []):
            if link.get("rel") == "enclosure" or str(link.get("type", "")).startswith("audio/"):
                media_url = str(link.get("href", ""))
                try:
                    size_bytes = int(link.get("length", 0) or 0)
                except ValueError:
                    size_bytes = 0
                break
        if not media_url:
            continue
        pub_raw = entry.get("published", "")
        try:
            pub_dt = parsedate_to_datetime(pub_raw) if pub_raw else datetime.now(timezone.utc)
        except Exception:
            pub_dt = datetime.now(timezone.utc)
        dur_raw = str(entry.get("itunes_duration", "0"))
        dur_secs = 0
        if ":" in dur_raw:
            parts = [int(p) for p in dur_raw.split(":") if p.isdigit()]
            if len(parts) == 2:
                dur_secs = parts[0] * 60 + parts[1]
            elif len(parts) == 3:
                dur_secs = parts[0] * 3600 + parts[1] * 60 + parts[2]
        elif dur_raw.isdigit():
            dur_secs = int(dur_raw)

        items.append(
            RssEpisodeInput(
                guid=str(entry.get("id") or entry.get("guid") or media_url),
                title=str(entry.get("title", "Untitled")),
                description=str(entry.get("summary", "") or entry.get("title", "")),
                pub_date=pub_dt,
                media_url=media_url,
                size_bytes=size_bytes,
                duration_seconds=dur_secs,
            )
        )
    return items


def merge_and_publish_show_rss(
    *,
    base_dir: Path,
    show_id_hint: str,
    episode_guid: str,
    title: str,
    description: str,
    pub_date: datetime,
    media_url: str,
    audio_path: Path,
) -> Path | None:
    """Merge a newly published episode into the show's RSS feed, validate, stage, and push."""
    registry_path = base_dir / "shows.json"
    if not registry_path.is_file():
        return None

    pages_base, shows = load_shows_registry(base_dir, registry_path)
    normalized = show_id_hint.replace("_", "-").strip()
    show = shows.get(show_id_hint) or shows.get(normalized)
    if show is None and normalized in {"daily-news-podcast", "default"}:
        show = shows.get("morning-briefing")
    if show is None:
        logger.warning("Show '%s' not found in shows.json; skipping RSS feed update.", show_id_hint)
        return None

    docs_feed = base_dir / "docs" / "podcasts" / show.feed_filename
    existing = _parse_existing_rss_episodes(docs_feed)
    by_guid = {ep.guid: ep for ep in existing}

    size_bytes = audio_path.stat().st_size if audio_path.is_file() else 0
    duration_seconds = get_mp3_duration_seconds(audio_path) if audio_path.is_file() else 0
    new_ep = RssEpisodeInput(
        guid=episode_guid,
        title=title,
        description=description,
        pub_date=pub_date,
        media_url=media_url,
        size_bytes=size_bytes,
        duration_seconds=duration_seconds,
    )
    by_guid[new_ep.guid] = new_ep

    xml_bytes = build_spotify_rss_xml(
        show,
        list(by_guid.values()),
        feed_base_url=pages_base,
    )
    validation = validate_rss_feed_xml(xml_bytes)
    if not validation.ok:
        logger.warning("RSS feed validation warnings/errors for %s: %s", show.id, validation.errors)

    staged = stage_show_for_github_pages(base_dir, show, xml_bytes)
    push_github_pages(base_dir, show)
    return staged
