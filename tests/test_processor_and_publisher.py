"""Tests for ffmpeg audio mastering, Podbean API workflow, and Local RSS feed builder."""

from __future__ import annotations

import shutil
import subprocess
from datetime import date
from pathlib import Path

import httpx
import pytest

from src.config import PodcastConfig, PodbeanConfig, load_config
from src.memory import StateDB
from src.processor import master_episode_audio
from src.publisher import LocalRssPublisher, PodbeanPublisher


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg binary not installed")
def test_ffmpeg_master_real_audio(tmp_path: Path) -> None:
    raw_wav = tmp_path / "tone.wav"
    out_mp3 = tmp_path / "episodes" / "2026-11-10.mp3"
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=0.5",
            str(raw_wav),
        ],
        check=True,
        capture_output=True,
    )

    mastered = master_episode_audio(
        raw_audio_path=raw_wav,
        output_mp3_path=out_mp3,
        episode_title="Daily Brief — 2026-11-10",
        episode_date=date(2026, 11, 10),
        podcast_cfg=PodcastConfig(),
    )
    assert mastered.is_file()
    assert mastered.stat().st_size > 1000


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg binary not installed")
def test_ffmpeg_master_with_intro_and_outro(tmp_path: Path) -> None:
    intro_wav = tmp_path / "intro.wav"
    raw_wav = tmp_path / "raw.wav"
    outro_wav = tmp_path / "outro.wav"
    out_mp3 = tmp_path / "episodes" / "2026-11-10_jingles.mp3"

    for p, freq in [(intro_wav, 523.25), (raw_wav, 440.0), (outro_wav, 349.23)]:
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-f",
                "lavfi",
                "-i",
                f"sine=frequency={freq}:duration=0.5",
                str(p),
            ],
            check=True,
            capture_output=True,
        )

    # Test intro + raw + outro
    cfg = PodcastConfig(intro_audio_path=intro_wav, outro_audio_path=outro_wav)
    mastered = master_episode_audio(
        raw_audio_path=raw_wav,
        output_mp3_path=out_mp3,
        episode_title="Daily Brief with Jingles",
        episode_date=date(2026, 11, 10),
        podcast_cfg=cfg,
    )
    assert mastered.is_file()
    assert mastered.stat().st_size > 1000

    # Test outro alone
    out_outro_mp3 = tmp_path / "episodes" / "2026-11-10_outro_only.mp3"
    cfg_outro = PodcastConfig(outro_audio_path=outro_wav)
    mastered_outro = master_episode_audio(
        raw_audio_path=raw_wav,
        output_mp3_path=out_outro_mp3,
        episode_title="Daily Brief Outro Only",
        episode_date=date(2026, 11, 10),
        podcast_cfg=cfg_outro,
    )
    assert mastered_outro.is_file()
    assert mastered_outro.stat().st_size > 1000


async def test_podbean_publisher_workflow(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    audio_file = tmp_path / "2026-11-10.mp3"
    audio_file.write_bytes(b"ID3" + b"\x00" * 512)

    calls: list[tuple[str, str]] = []
    posted_contents: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, str(request.url)))
        if request.url.path.endswith("/oauth/token"):
            return httpx.Response(200, json={"access_token": "tok-123"})
        if request.url.path.endswith("/episodes") and request.method == "GET":
            return httpx.Response(
                200,
                json={"episodes": [{"id": "ep-old", "title": "Daily Brief — 2026-11-09"}]},
            )
        if request.url.path.endswith("/files/uploadAuthorize"):
            return httpx.Response(
                200,
                json={
                    "presigned_url": "https://s3.podbean.test/upload/abc",
                    "file_key": "media-key-999",
                },
            )
        if "s3.podbean.test" in str(request.url) and request.method == "PUT":
            return httpx.Response(200)
        if request.url.path.endswith("/episodes") and request.method == "POST":
            from urllib.parse import parse_qs

            form = parse_qs(request.content.decode("utf-8"))
            posted_contents.append((form.get("content") or [""])[0])
            return httpx.Response(
                200,
                json={
                    "episode": {
                        "id": "ep-2026-11-10",
                        "title": "Daily Brief — 2026-11-10",
                        "media_url": "https://cdn.podbean.test/2026-11-10.mp3",
                        "permalink_url": "https://podbean.test/ep-2026-11-10",
                    }
                },
            )
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    orig_async_client = httpx.AsyncClient
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda *args, **kwargs: orig_async_client(transport=transport, *args, **kwargs),
    )

    pub = PodbeanPublisher(PodbeanConfig(client_id="cid", client_secret="csec"))
    existing = await pub.has_episode_for_date(date(2026, 11, 10), "Daily Brief — 2026-11-10")
    assert existing is None

    published = await pub.publish(
        audio_path=audio_file,
        title="Daily Brief — 2026-11-10",
        description="Long show notes " * 60,
        episode_date=date(2026, 11, 10),
    )
    assert published.remote_id == "ep-2026-11-10"
    assert published.media_url == "https://cdn.podbean.test/2026-11-10.mp3"
    assert any(method == "PUT" for method, _ in calls)
    assert len(posted_contents) == 1
    assert len(posted_contents[0]) <= 500


async def test_local_rss_publisher_creates_feed_xml(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("STORAGE_DIR", str(tmp_path / "storage"))
    monkeypatch.setenv("PUBLISHER_BACKEND", "local_rss")
    cfg = load_config(base_dir=Path(__file__).resolve().parent.parent)
    db = StateDB(cfg.storage.db_path)

    src_mp3 = tmp_path / "src.mp3"
    src_mp3.write_bytes(b"ID3testbytes")

    pub = LocalRssPublisher(cfg, db)
    res = await pub.publish(
        audio_path=src_mp3,
        title="Daily Brief — 2026-11-10",
        description="Summary",
        episode_date=date(2026, 11, 10),
    )
    assert res.media_url.endswith("/episodes/2026-11-10.mp3")
    assert cfg.storage.feed_xml_path.is_file()
    xml_text = cfg.storage.feed_xml_path.read_text(encoding="utf-8")
    assert "<enclosure" in xml_text
    assert "Daily Brief — 2026-11-10" in xml_text


async def test_groq_whisper_vtt_transcription_and_rss_roundtrip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from datetime import datetime, timezone
    from src.config import TranscriptionConfig
    from src.processor import transcribe_audio_to_vtt
    from src.publisher.github_pages import _parse_existing_rss_episodes
    from src.publisher.spotify_rss import RssEpisodeInput, build_spotify_rss_xml
    from src.shows import ShowDefinition

    mp3_file = tmp_path / "ep.mp3"
    mp3_file.write_bytes(b"ID3" + b"\x00" * 1024)
    vtt_out = tmp_path / "transcripts" / "2026-12-03.vtt"

    # Disabled when api_key is empty
    assert (
        await transcribe_audio_to_vtt(
            audio_path=mp3_file, output_vtt_path=vtt_out, cfg=TranscriptionConfig(api_key="")
        )
        is None
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/audio/transcriptions"):
            assert request.headers.get("Authorization") == "Bearer groq-test-key"
            return httpx.Response(
                200,
                json={
                    "text": "Good morning India. Let us unpack today's briefing.",
                    "segments": [
                        {"start": 0.0, "end": 2.45, "text": "Good morning India."},
                        {"start": 2.45, "end": 5.8, "text": "Let us unpack today's briefing."},
                    ],
                },
            )
        return httpx.Response(500)

    orig_client = httpx.AsyncClient
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda *args, **kwargs: orig_client(transport=httpx.MockTransport(handler), *args, **kwargs),
    )

    result_vtt = await transcribe_audio_to_vtt(
        audio_path=mp3_file,
        output_vtt_path=vtt_out,
        cfg=TranscriptionConfig(api_key="groq-test-key"),
    )
    assert result_vtt == vtt_out
    vtt_body = vtt_out.read_text(encoding="utf-8")
    assert vtt_body.startswith("WEBVTT\n")
    assert "00:00:00.000 --> 00:00:02.450" in vtt_body
    assert "Good morning India." in vtt_body

    # Verify Podcasting 2.0 <podcast:transcript> RSS emission and round-trip preservation
    show = ShowDefinition(
        id="morning-briefing",
        name="Daily Morning Brief",
        archive_identifier="daily-morning-brief-podcast",
        feed_filename="morning-briefing.xml",
        title="Daily News Bites",
        description="Daily briefing.",
        language="en",
        author="Mochiron Desu",
        owner_email="suraj@podcaster.org",
        category="News",
        explicit=False,
        itunes_type="episodic",
    )
    tr_url = "https://mochiron-desu.github.io/daily-new-podcast/transcripts/morning-briefing/2026-12-03.vtt"
    xml_bytes = build_spotify_rss_xml(
        show,
        [
            RssEpisodeInput(
                guid="morning-briefing-2026-12-03",
                title="Daily Brief - 2026-12-03",
                description="Show notes",
                pub_date=datetime(2026, 12, 3, 6, 0, tzinfo=timezone.utc),
                media_url="https://archive.org/download/daily-morning-brief-podcast/2026-12-03.mp3",
                size_bytes=2048,
                duration_seconds=600,
                transcript_url=tr_url,
            )
        ],
        feed_base_url="https://mochiron-desu.github.io/daily-new-podcast",
    )
    xml_str = xml_bytes.decode("utf-8")
    assert 'podcast:transcript' in xml_str
    assert tr_url in xml_str

    feed_file = tmp_path / "feed.xml"
    feed_file.write_bytes(xml_bytes)
    parsed_eps = _parse_existing_rss_episodes(feed_file)
    assert len(parsed_eps) == 1
    assert parsed_eps[0].transcript_url == tr_url


