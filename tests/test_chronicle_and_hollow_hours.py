from __future__ import annotations

import asyncio
from datetime import date
from pathlib import Path

import pytest

from src.config import load_config
from src.harvester.chronicle_dossier import build_chronicle_dossier
from src.harvester.chronicle_engine import (
    CHRONICLE_ROTATION,
    ChronicleTopic,
    ensure_chronicle_bank_fresh,
    load_chronicle_topics,
    next_chronicle_category,
    save_chronicle_topic_to_yaml,
    select_today_chronicle_topic,
)
from src.memory.chronicle_prompt import build_chronicle_prompt
from src.memory.db import StateDB
from src.pipeline import run_daily_pipeline
from src.shows import load_shows_registry


def _make_topic(topic_id: str, category: str, title: str | None = None) -> ChronicleTopic:
    return ChronicleTopic(
        id=topic_id,
        title=title or topic_id.replace("-", " ").title(),
        category=category,
        summary="A documented summary of the case and historical background.",
        body=("Detailed documented evidence and historical timeline. " * 60).strip(),
        source_name="Wikipedia",
        source_urls=(f"https://en.wikipedia.org/wiki/{topic_id}",),
        tags=(category,),
    )


def test_hollow_hours_config_and_registry() -> None:
    repo_root = Path(__file__).resolve().parent.parent
    cfg = load_config(base_dir=repo_root, config_path=repo_root / "configs" / "the_hollow_hours.yaml")
    assert cfg.podcast.show_id == "the_hollow_hours"
    assert cfg.podcast.show_type == "chronicle"
    assert cfg.podcast.show_title == "The Hollow Hours"
    assert cfg.podcast.audio_format == "deep-dive"
    assert cfg.podcast.audio_length == "long"

    _, shows = load_shows_registry(repo_root)
    assert "the-hollow-hours" in shows
    show = shows["the-hollow-hours"]
    assert show.title == "The Hollow Hours"
    assert show.archive_identifier == "the-hollow-hours-podcast"


def test_three_day_rotation_and_no_repeat(tmp_path: Path) -> None:
    db = StateDB(tmp_path / "state.sqlite")
    topics_dir = tmp_path / "topics"
    topics = [
        _make_topic("bell-witch", "folklore", "The Bell Witch"),
        _make_topic("borley-rectory", "folklore", "Borley Rectory"),
        _make_topic("somers-ton-man", "cold_cases", "Somerton Man"),
        _make_topic("maura-murray", "cold_cases", "Disappearance of Maura Murray"),
        _make_topic("dyatlov-pass", "historical_mysteries", "Dyatlov Pass Incident"),
        _make_topic("mary-celeste", "historical_mysteries", "Mary Celeste"),
    ]
    for t in topics:
        save_chronicle_topic_to_yaml(t, topics_dir)

    loaded = load_chronicle_topics(topics_dir)
    assert len(loaded) == 6

    # Day 1 -> Day 2 -> Day 3 -> Day 4 (skipping a calendar day still advances cleanly)
    d1 = date(2026, 12, 18)
    first_cat = next_chronicle_category(db, d1)
    assert first_cat in CHRONICLE_ROTATION

    picked_ids: list[str] = []
    picked_cats: list[str] = []
    dates = [date(2026, 12, 18), date(2026, 12, 19), date(2026, 12, 21), date(2026, 12, 22)]

    for idx, ep_date in enumerate(dates):
        topic = select_today_chronicle_topic(loaded, db, ep_date, topics_dir=topics_dir)
        assert topic.id not in picked_ids
        picked_ids.append(topic.id)
        picked_cats.append(topic.category)
        db.record_topic_aired(topic.id, topic.category, topic.title, ep_date, topic.source_urls[0])
        if idx > 0:
            prev_idx = CHRONICLE_ROTATION.index(picked_cats[idx - 1])
            expected_cat = CHRONICLE_ROTATION[(prev_idx + 1) % len(CHRONICLE_ROTATION)]
            assert topic.category == expected_cat

    assert len(set(picked_ids)) == 4


def test_auto_replenish_deduplicates_against_aired(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db = StateDB(tmp_path / "state.sqlite")
    topics_dir = tmp_path / "topics"
    db.record_topic_aired("already-aired", "folklore", "Already Aired Case", date(2026, 12, 1), "")

    def fake_harvest(category: str, *, limit: int = 8) -> list[ChronicleTopic]:
        if category == "folklore":
            return [
                _make_topic("already-aired", "folklore", "Already Aired Case"),
                _make_topic("new-folklore", "folklore", "New Folklore Case"),
            ]
        return [_make_topic(f"new-{category}", category, f"New {category}")]

    monkeypatch.setattr("src.harvester.chronicle_engine.harvest_category_topics", fake_harvest)
    added = ensure_chronicle_bank_fresh(topics_dir, db, min_unplayed_per_category=1)
    assert added == 3
    ids = {t.id for t in load_chronicle_topics(topics_dir)}
    assert "already-aired" not in ids
    assert {"new-folklore", "new-cold_cases", "new-historical_mysteries"}.issubset(ids)


def test_dossier_prompt_and_pipeline_dry_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo_root = Path(__file__).resolve().parent.parent
    topics_dir = tmp_path / "topics"
    for cat in CHRONICLE_ROTATION:
        save_chronicle_topic_to_yaml(_make_topic(f"sample-{cat}", cat), topics_dir)

    topic = _make_topic("spring-heeled-jack", "folklore", "Spring-Heeled Jack")
    dossier = build_chronicle_dossier(
        topic=topic,
        episode_date=date(2026, 12, 18),
        show_title="The Hollow Hours",
        dossiers_dir=tmp_path / "dossiers",
    )
    assert dossier.markdown_path.is_file()
    assert dossier.pdf_path.is_file()
    assert "Spring-Heeled Jack" in dossier.markdown_text

    prompt_text, prompt_path = build_chronicle_prompt(
        episode_date=date(2026, 12, 18),
        show_title="The Hollow Hours",
        topic=topic,
        prompts_dir=tmp_path / "prompts",
    )
    assert prompt_path.is_file()
    assert "The Hollow Hours" in prompt_text
    assert "welcome to the debate" not in prompt_text.lower()

    monkeypatch.setenv("STORAGE_DIR", str(tmp_path / "storage"))
    cfg = load_config(base_dir=repo_root, config_path=repo_root / "configs" / "the_hollow_hours.yaml")
    # Point topics_dir to tmp_path so dry_run needs zero network calls
    from dataclasses import replace
    cfg = replace(cfg, podcast=replace(cfg.podcast, topics_dir=topics_dir))

    res = asyncio.run(run_daily_pipeline(cfg, target_date=date(2026, 12, 18), dry_run=True))
    assert res.status == "dry_run_complete"
    assert Path(res.dossier_pdf_path).is_file()
    assert Path(res.prompt_path).is_file()


def test_run_days_tuesday_friday_schedule(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo_root = Path(__file__).resolve().parent.parent
    monkeypatch.setenv("STORAGE_DIR", str(tmp_path / "storage"))
    cfg = load_config(base_dir=repo_root, config_path=repo_root / "configs" / "the_hollow_hours.yaml")
    assert cfg.schedule.run_days == ("tuesday", "friday")

    # 2026-12-16 is a Wednesday -> should skip as off-day
    off_res = asyncio.run(run_daily_pipeline(cfg, target_date=date(2026, 12, 16), dry_run=True))
    assert off_res.status == "skipped_off_day"
