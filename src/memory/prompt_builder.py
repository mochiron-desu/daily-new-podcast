"""Story arc matching and NotebookLM continuity prompt synthesis."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path
from typing import Sequence

from ..harvester.dossier_builder import MatchedArcContext
from ..harvester.rss_fetcher import StoryCluster
from ..utils import atomic_write_text, ensure_dir, jaccard_similarity, tokenize_keywords
from .db import EpisodeRecord, StoryArcRecord


def match_developing_arcs(
    arcs: Sequence[StoryArcRecord],
    clusters: Sequence[StoryCluster],
    threshold: float = 0.22,
) -> list[MatchedArcContext]:
    """Match active developing story arcs against today's harvested clusters."""
    matched: list[MatchedArcContext] = []
    used_cluster_ids: set[str] = set()

    for arc in arcs:
        arc_tokens = tokenize_keywords(f"{arc.title} {arc.cumulative_summary}")
        best_cluster: StoryCluster | None = None
        best_sim = 0.0
        for cluster in clusters:
            if cluster.cluster_id in used_cluster_ids:
                continue
            sim = jaccard_similarity(arc_tokens, cluster.keywords)
            if sim >= threshold and sim > best_sim:
                best_sim = sim
                best_cluster = cluster

        if best_cluster is not None:
            used_cluster_ids.add(best_cluster.cluster_id)
            matched.append(
                MatchedArcContext(
                    topic_slug=arc.topic_slug,
                    title=arc.title,
                    first_reported_date=arc.first_reported_date,
                    last_updated_date=arc.last_updated_date,
                    cumulative_summary=arc.cumulative_summary,
                    open_questions=arc.open_questions,
                    matched_cluster=best_cluster,
                )
            )
    return matched


def build_continuity_prompt(
    *,
    episode_date: date,
    show_title: str,
    matched_arcs: Sequence[MatchedArcContext],
    clusters: Sequence[StoryCluster],
    prompts_dir: Path,
    audio_format: str = "deep-dive",
    audio_length: str = "default",
) -> tuple[str, Path]:
    """Generate and persist the NotebookLM Audio Overview instructions with continuity."""
    date_label = episode_date.strftime("%B %d, %Y")
    is_brief = audio_format.lower() == "brief" or audio_length.lower() == "short"

    if is_brief:
        opener = (
            f"You are delivering '{show_title}', a short, crisp, to-the-point Indian and global "
            f"morning news briefing for {date_label}."
        )
    else:
        opener = (
            f"You are the dynamic, charismatic co-hosts of '{show_title}'—a lively, high-information, "
            f"personality-packed morning news podcast for {date_label}."
        )

    lines: list[str] = [
        opener,
        "Open by briefly welcoming listeners to today's morning edition with high energy and authentic broadcast presence.",
        "",
    ]

    if matched_arcs:
        lines.append("CONTEXT & CONTINUITY FROM PREVIOUS EPISODES:")
        lines.append("Yesterday / recently we discussed these ongoing story arcs:")
        for arc in matched_arcs:
            last_line = arc.cumulative_summary.splitlines()[-1] if arc.cumulative_summary else ""
            lines.append(
                f"- Story Arc [{arc.title}] (last covered {arc.last_updated_date}): {last_line}"
            )
            lines.append(
                f"  -> Today's development: {arc.matched_cluster.headline}"
            )
        lines.append("")

    if is_brief:
        top_headlines = [c.headline for c in clusters[:6]]
        if top_headlines:
            lines.append("TODAY'S TOP HEADLINES TO ANCHOR THE BRIEFING:")
            for idx, headline in enumerate(top_headlines, start=1):
                lines.append(f"{idx}. {headline}")
            lines.append("")

        lines.extend(
            [
                "DELIVERY INSTRUCTIONS:",
                "1. Keep it short, crisp, and strictly to the point—NO deep dives, NO long banter, and NO filler.",
                "2. Cover all beats cleanly in order: Indian National news, International affairs, Sports, and Tech (including Regional updates).",
                "3. Give 1-2 punchy sentences per story: what happened and why it matters.",
                '4. For developing stories listed above, bridge in one quick phrase ("Picking up where we left off on [topic]...") before stating today\'s update.',
                "5. Do not mention PDFs, dossiers, RSS feeds, or source formatting—speak like a sharp morning news anchor.",
            ]
        )
    else:
        # Full deep-dive news show format with character, banter, and rich information density
        nat_clusters = [c for c in clusters if c.category == "National"]
        reg_clusters = [c for c in clusters if c.category == "Regional"]
        intl_clusters = [c for c in clusters if c.category == "International"]
        sports_clusters = [c for c in clusters if c.category == "Sports"]
        tech_clusters = [c for c in clusters if c.category == "Tech"]
        other_clusters = [
            c
            for c in clusters
            if c.category not in {"National", "Regional", "International", "Sports", "Tech"}
        ]

        lines.append("CURATED STORIES TO COVER IN TODAY'S SHOW:")
        if nat_clusters:
            lines.append("\n[Beat 1: Indian National Headlines — Governance, Politics, Security & Courts]")
            for c in nat_clusters[:8]:
                detail = f" — Details: {c.merged_summary[:140]}..." if c.merged_summary else ""
                lines.append(f"• {c.headline}{detail}")

        if reg_clusters:
            lines.append("\n[Beat 2: Regional & State Desks — Key Developments Across Indian States & Cities]")
            for c in reg_clusters[:8]:
                detail = f" — Details: {c.merged_summary[:140]}..." if c.merged_summary else ""
                lines.append(f"• {c.headline}{detail}")

        if intl_clusters:
            lines.append("\n[Beat 3: International Affairs & Geopolitics]")
            for c in intl_clusters[:5]:
                detail = f" — Details: {c.merged_summary[:120]}..." if c.merged_summary else ""
                lines.append(f"• {c.headline}{detail}")

        if sports_clusters:
            lines.append("\n[Beat 4: Sports]")
            for c in sports_clusters[:4]:
                detail = f" — Details: {c.merged_summary[:100]}..." if c.merged_summary else ""
                lines.append(f"• {c.headline}{detail}")

        if tech_clusters:
            lines.append("\n[Beat 5: Technology, Business & Startups]")
            for c in tech_clusters[:4]:
                detail = f" — Details: {c.merged_summary[:100]}..." if c.merged_summary else ""
                lines.append(f"• {c.headline}{detail}")

        if other_clusters:
            lines.append("\n[Beat 6: Additional General Highlights]")
            for c in other_clusters[:3]:
                lines.append(f"• {c.headline}")
        lines.append("")

        lines.extend(
            [
                "HOST PRESENTATION, CHARACTER & BANTER INSTRUCTIONS:",
                "1. News Show Host Dynamics & Character: You are two charismatic, quick-witted co-hosts on a flagship morning news show. Have genuine chemistry, quick back-and-forth banter, witty observations, and authentic reactions ('Wait, seriously?', 'Hold on, let me get this straight', 'Let's break down why this is huge'). One host brings sharp analytical breakdowns while the other brings grounded, relatable perspectives and witty analogies. Keep banter snappy, intelligent, and natural—never stiff or robotic.",
                "2. Maximum Information Density: Cram as much factual information, key names, data points, state/city context, and background into the show as humanly possible! Do NOT rush past stories with vague 1-sentence summaries, and do NOT get bogged down on only one topic. Cover ALL the curated stories listed above across all beats thoroughly.",
                "3. Strong Indian Regional Coverage: Give dedicated, substantive airtime to Regional and State news alongside National headlines. Explicitly name the states, cities, and local regions involved (e.g., Delhi, Bengaluru, Mumbai, Chennai, Hyderabad, UP, Kerala, Bengal), highlighting civic issues, state politics, local infrastructure, and everyday citizen impact.",
                "4. Full-Length Show Pacing (~10-15 minutes): Keep up momentum with brisk transitions between beats: National Headlines -> Regional & State Desk -> International Affairs -> Sports -> Tech & Business. Use conversational segues with personality.",
                '5. Continuity from Past Episodes: For developing story arcs listed above, naturally bridge the storyline: "Picking up where we left off on [topic]..." before explaining today\'s update.',
                "6. Authentic Broadcast Realism: Never mention 'PDFs', 'dossiers', 'prompts', 'RSS feeds', or 'bullet points'. Speak purely as seasoned broadcast journalists live in the studio.",
            ]
        )

    prompt_text = "\n".join(lines).strip() + "\n"
    ensure_dir(prompts_dir)
    prompt_path = prompts_dir / f"prompt_{episode_date.isoformat()}.txt"
    atomic_write_text(prompt_path, prompt_text)
    return prompt_text, prompt_path


def build_weekly_synthesis_prompt(
    *,
    episode_date: date,
    show_title: str,
    weekly_arcs: Sequence[StoryArcRecord],
    weekly_episodes: Sequence[EpisodeRecord],
    fresh_clusters: Sequence[StoryCluster],
    prompts_dir: Path,
) -> tuple[str, Path]:
    """Generate and persist NotebookLM instructions for the flagship 'Week in Review' synthesis show."""
    start_label = (episode_date - timedelta(days=6)).strftime("%B %d")
    end_label = episode_date.strftime("%B %d, %Y")
    lines: list[str] = [
        f"You are the charismatic co-hosts of '{show_title}', hosting the flagship Sunday 'Week in Review' "
        f"edition covering {start_label} to {end_label}.",
        "Welcome listeners warmly to the weekend synthesis edition, where you zoom out from daily noise to connect the dots across the week's biggest stories.",
        "",
    ]

    if weekly_arcs:
        lines.append("DEFINING MULTI-DAY STORY ARCS OF THE WEEK:")
        for idx, arc in enumerate(weekly_arcs[:10], start=1):
            span = (
                f"{arc.first_reported_date} to {arc.last_updated_date}"
                if arc.last_updated_date != arc.first_reported_date
                else arc.last_updated_date
            )
            latest_line = arc.cumulative_summary.splitlines()[-1] if arc.cumulative_summary else ""
            lines.append(f"{idx}. [{arc.title}] ({span}) -> {latest_line[:180]}")
        lines.append("")

    if fresh_clusters:
        lines.append("FRESH WEEKEND HEADLINES TO INTEGRATE:")
        for c in fresh_clusters[:6]:
            lines.append(f"• [{c.category}] {c.headline}")
        lines.append("")

    lines.extend(
        [
            "WEEKLY SYNTHESIS DELIVERY INSTRUCTIONS:",
            "1. Synthesize, Don't Just List: Group related events into clear thematic chapters (Indian Governance & Courts, State & Civic Developments, Global Geopolitics, Tech/Economy, and Sports). Explain how stories evolved from the start of the week to today.",
            "2. Trace Cause & Effect: Highlight what changed mid-week, where initial expectations were overturned, and what concrete stakes carry into next week.",
            "3. Weave in Weekend Breaking News: Cover the fresh weekend headlines seamlessly so listeners are caught up for Monday morning.",
            "4. Flagship Weekend Pacing (~12-15 minutes): Maintain sharp chemistry, analytical pushback, and grounded Indian regional context without mentioning PDFs, dossiers, or RSS feeds.",
            "5. Close with 'Three Things to Watch Next Week': End the show by naming the top three unresolved developments listeners should keep an eye on.",
        ]
    )

    prompt_text = "\n".join(lines).strip() + "\n"
    ensure_dir(prompts_dir)
    prompt_path = prompts_dir / f"prompt_{episode_date.isoformat()}.txt"
    atomic_write_text(prompt_path, prompt_text)
    return prompt_text, prompt_path

