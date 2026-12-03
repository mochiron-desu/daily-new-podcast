"""Tests for SQLite continuity state, prompt synthesis, locks, and multi-node merge."""

from __future__ import annotations

from datetime import date, datetime, timezone
from pathlib import Path

from src.harvester.rss_fetcher import StoryCluster
from src.memory import StateDB, build_continuity_prompt, match_developing_arcs


def test_story_arc_continuity_and_prompt(tmp_path: Path) -> None:
    db = StateDB(tmp_path / "state.sqlite")
    day1_cluster = StoryCluster(
        cluster_id="senate-tech-bill",
        headline="Senate committee debates landmark tech antitrust bill",
        category="World",
        sources=["BBC World"],
        urls=["https://example.com/1"],
        summaries=["Committee hearings begin ahead of key Tuesday markup vote."],
        keywords={"senate", "committee", "tech", "antitrust", "bill"},
        score=2.5,
        latest_published=datetime(2026, 11, 9, 5, 0, tzinfo=timezone.utc),
    )

    db.update_story_arcs_after_episode(
        episode_date=date(2026, 11, 9),
        matched_arcs=[],
        all_clusters=[day1_cluster],
        source_node="railway-primary",
    )

    arcs = db.get_developing_arcs()
    assert len(arcs) == 1

    day2_cluster = StoryCluster(
        cluster_id="senate-tech-bill-passes",
        headline="Senate tech antitrust bill passes committee vote",
        category="World",
        sources=["NPR World"],
        urls=["https://example.com/2"],
        summaries=["Bill advances to full Senate floor vote next week."],
        keywords={"senate", "tech", "antitrust", "bill", "passes", "committee", "vote"},
        score=3.0,
        latest_published=datetime(2026, 11, 10, 5, 0, tzinfo=timezone.utc),
    )
    matched = match_developing_arcs(arcs, [day2_cluster], threshold=0.22)
    assert len(matched) == 1

    prompt_text, prompt_path = build_continuity_prompt(
        episode_date=date(2026, 11, 10),
        show_title="Daily Morning Brief",
        matched_arcs=matched,
        clusters=[day2_cluster],
        prompts_dir=tmp_path / "prompts",
        audio_format="brief",
        audio_length="short",
    )
    assert prompt_path.is_file()
    assert "CONTEXT & CONTINUITY FROM PREVIOUS EPISODES" in prompt_text
    assert "Picking up where we left off" in prompt_text
    assert "NO deep dives" in prompt_text
    assert "Indian National news, International affairs, Sports, and Tech" in prompt_text


def test_deep_dive_news_show_prompt_with_regional_and_banter(tmp_path: Path) -> None:
    nat_cluster = StoryCluster(
        cluster_id="parliament-session",
        headline="Parliament winter session begins with key economic agenda",
        category="National",
        sources=["The Hindu - National"],
        urls=["https://example.com/nat"],
        summaries=["Government presents three key finance bills."],
        keywords={"parliament", "session", "winter", "economic"},
        score=2.0,
        latest_published=datetime(2026, 11, 10, 5, 0, tzinfo=timezone.utc),
    )
    reg_cluster = StoryCluster(
        cluster_id="bengaluru-metro-extension",
        headline="Bengaluru Metro Phase 2 pink line passes final safety inspection",
        category="Regional",
        sources=["The Hindu - Cities"],
        urls=["https://example.com/reg"],
        summaries=["Commercial passenger runs to begin next Monday after clearance."],
        keywords={"bengaluru", "metro", "pink", "line", "safety"},
        score=1.9,
        latest_published=datetime(2026, 11, 10, 5, 0, tzinfo=timezone.utc),
    )
    intl_cluster = StoryCluster(
        cluster_id="g20-summit-climate",
        headline="Global climate summit reaches breakthrough on loss and damage fund",
        category="International",
        sources=["The Hindu - International"],
        urls=["https://example.com/intl"],
        summaries=["Delegates approve 100B operational framework."],
        keywords={"climate", "summit", "breakthrough"},
        score=1.8,
        latest_published=datetime(2026, 11, 10, 5, 0, tzinfo=timezone.utc),
    )

    prompt_text, prompt_path = build_continuity_prompt(
        episode_date=date(2026, 11, 10),
        show_title="Daily Morning Brief",
        matched_arcs=[],
        clusters=[nat_cluster, reg_cluster, intl_cluster],
        prompts_dir=tmp_path / "prompts",
        audio_format="deep-dive",
        audio_length="default",
    )
    assert prompt_path.is_file()
    assert "Beat 1: Indian National Headlines" in prompt_text
    assert "Beat 2: Regional & State Desks" in prompt_text
    assert "Beat 3: International Affairs" in prompt_text
    assert "Parliament winter session" in prompt_text
    assert "Bengaluru Metro Phase 2" in prompt_text
    assert "HOST PRESENTATION, CHARACTER & BANTER INSTRUCTIONS" in prompt_text
    assert "Maximum Information Density" in prompt_text
    assert "Strong Indian Regional Coverage" in prompt_text
    assert "genuine chemistry, quick back-and-forth banter" in prompt_text



def test_state_merge_prefers_published_and_newer_arcs(tmp_path: Path) -> None:
    railway_db = StateDB(tmp_path / "railway.sqlite")
    local_db = StateDB(tmp_path / "local.sqlite")

    # Railway failed on 2026-11-10
    railway_db.upsert_episode(
        episode_date=date(2026, 11, 10),
        title="Daily Brief — 2026-11-10",
        status="failed",
        source_node="railway-primary",
        error_kind="auth_error",
        error_message="Cookies expired",
    )
    # Local fallback succeeded and published
    local_db.upsert_episode(
        episode_date=date(2026, 11, 10),
        title="Daily Brief — 2026-11-10",
        status="published",
        source_node="suraj-linux",
        remote_media_url="https://podbean.example/ep1.mp3",
    )

    counts = railway_db.merge_state(local_db.export_state())
    assert counts["episodes"] == 1
    merged_ep = railway_db.get_episode_by_date(date(2026, 11, 10))
    assert merged_ep is not None
    assert merged_ep.status == "published"
    assert merged_ep.source_node == "suraj-linux"


def test_lock_mutual_exclusion_and_release(tmp_path: Path) -> None:
    db = StateDB(tmp_path / "locks.sqlite")
    ok1, lock1 = db.acquire_lock("2026-11-10", node_id="node-a", node_priority=1, ttl_seconds=600)
    assert ok1 is True
    assert lock1.owner_node_id == "node-a"

    ok2, lock2 = db.acquire_lock("2026-11-10", node_id="node-b", node_priority=10, ttl_seconds=600)
    assert ok2 is False
    assert lock2.owner_node_id == "node-a"

    ok_same, _ = db.acquire_lock("2026-11-10", node_id="node-a", node_priority=1, ttl_seconds=600)
    assert ok_same is False

    assert db.release_lock("2026-11-10", "node-b") is False
    assert db.release_lock("2026-11-10", "node-a") is True

    ok3, _ = db.acquire_lock("2026-11-10", node_id="node-b", node_priority=10, ttl_seconds=600)
    assert ok3 is True


async def test_weekly_synthesis_dossier_prompt_and_sunday_pipeline(
    tmp_path: Path, monkeypatch
) -> None:
    from dataclasses import replace
    from src.config import FeedConfig, HarvesterConfig, load_config
    from src.harvester import build_weekly_dossier
    from src.memory import build_weekly_synthesis_prompt
    from src.pipeline import run_daily_pipeline

    db = StateDB(tmp_path / "weekly.sqlite")
    mon_cluster = StoryCluster(
        cluster_id="rbi-rate-review",
        headline="RBI MPC begins three-day monetary policy review in Mumbai",
        category="National",
        sources=["Livemint"],
        urls=["https://example.com/rbi-1"],
        summaries=["Repo rate expected to hold steady amid food inflation focus."],
        keywords={"rbi", "mpc", "monetary", "policy", "repo"},
        score=2.2,
        latest_published=datetime(2026, 11, 30, 5, 0, tzinfo=timezone.utc),
    )
    db.update_story_arcs_after_episode(
        episode_date=date(2026, 11, 30),
        matched_arcs=[],
        all_clusters=[mon_cluster],
        source_node="railway-primary",
    )
    wed_cluster = StoryCluster(
        cluster_id="rbi-holds-repo",
        headline="RBI holds repo rate at 6.5% and raises GDP forecast",
        category="National",
        sources=["The Hindu"],
        urls=["https://example.com/rbi-2"],
        summaries=["MPC votes 5-1 to keep benchmark rate unchanged."],
        keywords={"rbi", "mpc", "repo", "rate", "monetary", "policy"},
        score=2.8,
        latest_published=datetime(2026, 12, 2, 5, 0, tzinfo=timezone.utc),
    )
    matched = match_developing_arcs(db.get_developing_arcs(), [wed_cluster])
    db.update_story_arcs_after_episode(
        episode_date=date(2026, 12, 2),
        matched_arcs=matched,
        all_clusters=[wed_cluster],
        source_node="railway-primary",
    )
    db.upsert_episode(
        episode_date=date(2026, 12, 2),
        title="Daily Brief - 2026-12-02",
        status="published",
        source_node="railway-primary",
        summary_text="Daily Morning Brief:\n• [National] RBI holds repo rate at 6.5%",
        topics_covered=["RBI holds repo rate at 6.5%"],
    )

    sunday = date(2026, 12, 6)  # Sunday
    weekly_arcs = db.get_arcs_since(date(2026, 11, 30))
    weekly_eps = db.get_episodes_since(date(2026, 11, 30), before_date=sunday)
    assert len(weekly_arcs) == 1
    assert "2026-11-30" in weekly_arcs[0].cumulative_summary
    assert "2026-12-02" in weekly_arcs[0].cumulative_summary
    assert len(weekly_eps) == 1

    dossier = build_weekly_dossier(
        episode_date=sunday,
        show_title="Daily Morning Brief",
        weekly_arcs=weekly_arcs,
        weekly_episodes=weekly_eps,
        fresh_clusters=[wed_cluster],
        matched_arcs=[],
        dossiers_dir=tmp_path / "dossiers",
        cfg=HarvesterConfig(),
    )
    assert "Week in Review Dossier" in dossier.markdown_text
    assert "Defining Story Arcs of the Week" in dossier.markdown_text

    prompt_txt, _ = build_weekly_synthesis_prompt(
        episode_date=sunday,
        show_title="Daily Morning Brief",
        weekly_arcs=weekly_arcs,
        weekly_episodes=weekly_eps,
        fresh_clusters=[wed_cluster],
        prompts_dir=tmp_path / "prompts",
    )
    assert "Week in Review" in prompt_txt
    assert "Three Things to Watch Next Week" in prompt_txt

    monkeypatch.setenv("STORAGE_DIR", str(tmp_path / "pipe_storage"))
    cfg = load_config(
        base_dir=Path(__file__).resolve().parent.parent,
        env_file=tmp_path / "empty.env",
    )
    cfg = replace(
        cfg,
        feeds=(FeedConfig(name="Test", category="National", url="https://example.com/rss"),),
    )

    async def fake_harvest(*args, **kwargs):
        return [wed_cluster]

    monkeypatch.setattr("src.pipeline.harvest_feeds", fake_harvest)
    res = await run_daily_pipeline(cfg, db=db, target_date=sunday, dry_run=True)
    assert res.status == "dry_run_complete"
    assert res.title == "Week in Review - 2026-12-06"


