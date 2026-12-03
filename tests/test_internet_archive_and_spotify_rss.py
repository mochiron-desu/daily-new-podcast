"""Tests for Internet Archive publisher, show registry, Spotify RSS, and migration."""

from __future__ import annotations

from datetime import date, datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from src.config import InternetArchiveConfig
from src.publisher.base import PublisherError
from src.publisher.feed_validator import validate_rss_feed_xml
from src.publisher.internet_archive import (
    InternetArchivePublisher,
    ThrottlingError,
    build_ia_direct_url,
    get_ia_upload_delay_seconds,
)
from src.publisher.spotify_rss import RssEpisodeInput, build_spotify_rss_xml
from src.shows import ShowDefinition, load_shows_registry, resolve_show_paths


def test_build_ia_direct_url():
    assert (
        build_ia_direct_url("daily-morning-brief", "2026-12-01.mp3")
        == "https://archive.org/download/daily-morning-brief/2026-12-01.mp3"
    )


@pytest.mark.asyncio
async def test_ia_publisher_missing_credentials(tmp_path: Path):
    mp3 = tmp_path / "ep.mp3"
    mp3.write_bytes(b"fake-mp3")
    pub = InternetArchivePublisher(InternetArchiveConfig(identifier="test-item"))
    with pytest.raises(PublisherError, match="credentials missing"):
        await pub.publish(
            audio_path=mp3,
            title="Test",
            description="Desc",
            episode_date=date(2026, 12, 1),
        )


@pytest.mark.asyncio
async def test_ia_publisher_reuses_existing_upload_idempotently(tmp_path: Path, monkeypatch):
    mp3 = tmp_path / "2026-12-01.mp3"
    mp3.write_bytes(b"id3-audio-bytes")
    import hashlib

    md5 = hashlib.md5(b"id3-audio-bytes").hexdigest()

    fake_item = MagicMock()
    fake_item.exists = True
    fake_item.files = [{"name": "2026-12-01.mp3", "md5": md5, "size": len(b"id3-audio-bytes")}]

    pub = InternetArchivePublisher(
        InternetArchiveConfig(
            access_key_id="key",
            secret_access_key="secret",
            identifier="test-show",
        ),
        base_backoff_seconds=0.01,
    )
    monkeypatch.setattr(pub, "_get_item", lambda: fake_item)

    res = await pub.publish(
        audio_path=mp3,
        title="Episode 1",
        description="Summary",
        episode_date=date(2026, 12, 1),
    )
    assert res.media_url == "https://archive.org/download/test-show/2026-12-01.mp3"
    fake_item.upload.assert_not_called()


def test_show_registry_and_paths(tmp_path: Path):
    repo_root = Path(__file__).resolve().parent.parent
    _, shows = load_shows_registry(repo_root)
    assert "morning-briefing" in shows
    assert "against-the-grain" in shows

    paths = resolve_show_paths(tmp_path, "morning-briefing", create=True)
    assert paths.episodes_dir.is_dir()
    assert paths.artwork_dir.is_dir()
    assert paths.metadata_dir.is_dir()
    assert paths.shared_logs_dir.is_dir()


def test_spotify_rss_build_and_validate():
    show = ShowDefinition(
        id="morning-briefing",
        name="Daily Morning Brief",
        archive_identifier="daily-morning-brief-podcast",
        feed_filename="morning-briefing.xml",
        title="Daily Morning Brief",
        description="Daily news briefing.",
        language="en",
        author="Suraj",
        owner_email="suraj@podcaster.org",
        category="News",
        explicit=False,
        itunes_type="episodic",
    )
    ep = RssEpisodeInput(
        guid="podbean-guid-123",
        title="Episode 1",
        description="First episode",
        pub_date=datetime(2026, 12, 1, 6, 0, tzinfo=timezone.utc),
        media_url="https://archive.org/download/daily-morning-brief-podcast/2026-12-01.mp3",
        size_bytes=1024000,
        duration_seconds=320,
    )
    xml_bytes = build_spotify_rss_xml(
        show,
        [ep],
        feed_base_url="https://suraj.github.io/daily-news-podcast",
    )
    res = validate_rss_feed_xml(
        xml_bytes,
        feed_url="https://suraj.github.io/daily-news-podcast/podcasts/morning-briefing.xml",
    )
    assert res.ok, f"Unexpected validation errors: {res.errors}"


def test_spotify_rss_validator_rejects_placeholder_email():
    show = ShowDefinition(
        id="test",
        name="Test",
        archive_identifier="test",
        feed_filename="test.xml",
        title="Test",
        description="Desc",
        owner_email="user@example.com",
    )
    ep = RssEpisodeInput(
        guid="g1",
        title="Ep 1",
        description="Desc",
        pub_date=datetime(2026, 12, 1, 6, 0, tzinfo=timezone.utc),
        media_url="https://archive.org/download/test/ep1.mp3",
        size_bytes=1000,
    )
    xml_bytes = build_spotify_rss_xml(show, [ep], feed_base_url="https://example.github.io/repo")
    res = validate_rss_feed_xml(xml_bytes)
    assert not res.ok
    assert any("email" in e.lower() for e in res.errors)


def test_ia_upload_delay_env(monkeypatch):
    monkeypatch.delenv("IA_UPLOAD_DELAY_SECONDS", raising=False)
    assert get_ia_upload_delay_seconds() == 60.0
    monkeypatch.setenv("IA_UPLOAD_DELAY_SECONDS", "15")
    assert get_ia_upload_delay_seconds() == 15.0


@pytest.mark.asyncio
async def test_ia_publisher_raises_throttling_error_on_repeated_503(monkeypatch):
    pub = InternetArchivePublisher(
        InternetArchiveConfig(
            access_key_id="key",
            secret_access_key="secret",
            identifier="test-show",
        ),
        max_retries=2,
        base_backoff_seconds=0.01,
    )

    class Fake503(Exception):
        def __init__(self):
            super().__init__("503 SlowDown")
            self.response = MagicMock(status_code=503, headers={"Retry-After": "0.01"})

    def _fail():
        raise Fake503()

    with pytest.raises(ThrottlingError, match="throttled repeatedly"):
        await pub._run_with_retries("upload", _fail)


def test_merge_and_publish_resolves_daily_news_alias(tmp_path: Path, monkeypatch):
    import json
    from datetime import datetime, timezone
    from src.publisher.github_pages import merge_and_publish_show_rss

    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("GH_TOKEN", raising=False)
    monkeypatch.setenv("GITHUB_PAGES_AUTO_PUSH", "false")

    (tmp_path / "shows.json").write_text(
        json.dumps(
            {
                "github_pages_base_url": "https://example.github.io/pod",
                "shows": [
                    {
                        "id": "morning-briefing",
                        "name": "Daily Morning Brief",
                        "archive_identifier": "daily-morning-brief-podcast",
                        "feed_filename": "morning-briefing.xml",
                        "title": "Daily News Bites",
                        "description": "Daily briefing",
                        "language": "en",
                        "author": "Mochiron Desu",
                        "owner_email": "test@example.com",
                        "category": "News",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    mp3 = tmp_path / "2026-12-02.mp3"
    mp3.write_bytes(b"fake-mp3")

    staged = merge_and_publish_show_rss(
        base_dir=tmp_path,
        show_id_hint="daily_news",
        episode_guid="daily-news-2026-12-02",
        title="Daily Brief — 2026-12-02",
        description="Daily Morning Brief for 2026-12-02",
        pub_date=datetime(2026, 12, 2, 0, 45, tzinfo=timezone.utc),
        media_url="https://archive.org/download/daily-morning-brief-podcast/2026-12-02.mp3",
        audio_path=mp3,
    )
    assert staged is not None
    assert staged.name == "morning-briefing.xml"
    assert "Daily Brief — 2026-12-02" in staged.read_text(encoding="utf-8")


def test_push_github_pages_uses_contents_api(tmp_path: Path, monkeypatch):
    import base64
    from src.publisher.github_pages import push_github_pages
    from src.shows import ShowDefinition

    monkeypatch.setenv("GITHUB_PAGES_AUTO_PUSH", "true")
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_testtoken")
    monkeypatch.setenv("GITHUB_PAGES_REPO", "owner/repo")
    monkeypatch.setenv("GITHUB_PAGES_BRANCH", "master")

    docs_dir = tmp_path / "docs" / "podcasts"
    docs_dir.mkdir(parents=True)
    feed = docs_dir / "against-the-grain.xml"
    feed.write_bytes(b"<rss>new</rss>")

    show = ShowDefinition(
        id="against-the-grain",
        name="Against the Grain",
        archive_identifier="against-the-grain-podcast",
        feed_filename="against-the-grain.xml",
        title="Against The Grain",
        description="Debate",
        language="en",
        author="Mochiron Desu",
        owner_email="test@example.com",
        category="Education",
    )

    get_resp = MagicMock(
        status_code=200,
        json=lambda: {
            "content": base64.b64encode(b"<rss>old</rss>").decode("ascii"),
            "sha": "oldsha123",
        },
    )
    put_resp = MagicMock(status_code=200)
    monkeypatch.setattr("src.publisher.github_pages.httpx.get", MagicMock(return_value=get_resp))
    put_mock = MagicMock(return_value=put_resp)
    monkeypatch.setattr("src.publisher.github_pages.httpx.put", put_mock)

    assert push_github_pages(tmp_path, show) is True
    put_mock.assert_called_once()
    assert put_mock.call_args.kwargs["json"]["sha"] == "oldsha123"
    assert put_mock.call_args.kwargs["json"]["branch"] == "master"


def test_publish_dossier_to_github_pages(tmp_path: Path, monkeypatch):
    import json
    from src.publisher.github_pages import publish_dossier_to_github_pages

    monkeypatch.setenv("GITHUB_PAGES_AUTO_PUSH", "false")
    shows_json = Path(__file__).resolve().parent.parent / "shows.json"
    (tmp_path / "shows.json").write_text(shows_json.read_text(encoding="utf-8"), encoding="utf-8")

    src_md = tmp_path / "dossier_2026-12-02.md"
    src_md.write_text("# Daily Brief\n\n## Headlines\n- Item 1\n", encoding="utf-8")

    staged = publish_dossier_to_github_pages(
        base_dir=tmp_path,
        show_id_hint="morning-briefing",
        episode_date="2026-12-02",
        episode_guid="morning-briefing-2026-12-02",
        title="Daily Brief — 2026-12-02",
        dossier_md_path=src_md,
    )
    assert staged is not None
    assert staged.is_file()
    manifest_path = tmp_path / "docs" / "dossiers" / "morning-briefing" / "manifest.json"
    assert manifest_path.is_file()
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert len(data["episodes"]) == 1
    assert data["episodes"][0]["date"] == "2026-12-02"
    assert data["episodes"][0]["file"] == "dossier_2026-12-02.md"


def test_push_staged_github_pages_bundle_single_commit(tmp_path: Path, monkeypatch):
    from src.publisher.github_pages import push_staged_github_pages_bundle

    monkeypatch.setenv("GITHUB_PAGES_AUTO_PUSH", "true")
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_testtoken")
    monkeypatch.setenv("GITHUB_PAGES_REPO", "owner/repo")
    monkeypatch.setenv("GITHUB_PAGES_BRANCH", "master")

    feed = tmp_path / "docs" / "podcasts" / "morning-briefing.xml"
    feed.parent.mkdir(parents=True)
    feed.write_bytes(b"<rss>updated</rss>")

    dossier = tmp_path / "docs" / "dossiers" / "morning-briefing" / "dossier_2026-12-03.md"
    dossier.parent.mkdir(parents=True)
    dossier.write_text("# Brief", encoding="utf-8")

    manifest = dossier.parent / "manifest.json"
    manifest.write_text('{"episodes": []}', encoding="utf-8")

    get_responses = [
        MagicMock(status_code=200, json=lambda: {"object": {"sha": "headsha1"}}),
        MagicMock(status_code=200, json=lambda: {"tree": {"sha": "basetree1"}}),
    ]
    post_responses = [
        MagicMock(status_code=201, json=lambda: {"sha": "blob1"}),
        MagicMock(status_code=201, json=lambda: {"sha": "blob2"}),
        MagicMock(status_code=201, json=lambda: {"sha": "blob3"}),
        MagicMock(status_code=201, json=lambda: {"sha": "newtree1"}),
        MagicMock(status_code=201, json=lambda: {"sha": "newcommit1"}),
    ]
    patch_mock = MagicMock(return_value=MagicMock(status_code=200))

    monkeypatch.setattr("src.publisher.github_pages.httpx.get", MagicMock(side_effect=get_responses))
    post_mock = MagicMock(side_effect=post_responses)
    monkeypatch.setattr("src.publisher.github_pages.httpx.post", post_mock)
    monkeypatch.setattr("src.publisher.github_pages.httpx.patch", patch_mock)

    ok = push_staged_github_pages_bundle(
        tmp_path,
        [feed, dossier, manifest],
        commit_message="chore(publish): morning-briefing 2026-12-03 feed and dossier",
    )
    assert ok is True
    assert post_mock.call_count == 5  # 3 blobs + 1 tree + 1 commit
    patch_mock.assert_called_once()
    assert patch_mock.call_args.kwargs["json"]["sha"] == "newcommit1"
