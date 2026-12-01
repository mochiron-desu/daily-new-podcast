"""Resumable, idempotent migration utility: Podbean -> Internet Archive + GitHub Pages RSS."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import sys
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any

import feedparser
import httpx
from dotenv import load_dotenv

from src.config import InternetArchiveConfig
from src.publisher.github_pages import stage_show_for_github_pages
from src.publisher.internet_archive import (
    InternetArchivePublisher,
    ThrottlingError,
    get_ia_upload_delay_seconds,
)
from src.publisher.spotify_rss import (
    RssEpisodeInput,
    build_spotify_rss_xml,
    get_mp3_duration_seconds,
)
from src.shows import load_shows_registry, resolve_show_paths
from src.utils import atomic_write_text, configure_logging


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _load_migration_state(state_path: Path) -> dict[str, Any]:
    if state_path.is_file():
        return json.loads(state_path.read_text(encoding="utf-8"))
    return {"episodes": {}}


def _save_migration_state(state_path: Path, state: dict[str, Any]) -> None:
    atomic_write_text(state_path, json.dumps(state, indent=2, sort_keys=True))


def _discover_from_rss(rss_source: str) -> list[dict[str, Any]]:
    parsed = feedparser.parse(rss_source)
    episodes: list[dict[str, Any]] = []
    for entry in parsed.entries:
        enclosure_url = ""
        enclosure_len = 0
        for link in entry.get("links", []):
            if link.get("rel") == "enclosure" or str(link.get("type", "")).startswith("audio/"):
                enclosure_url = str(link.get("href", ""))
                try:
                    enclosure_len = int(link.get("length", 0) or 0)
                except ValueError:
                    enclosure_len = 0
                break
        if not enclosure_url:
            continue

        pub_raw = entry.get("published", "")
        try:
            pub_dt = parsedate_to_datetime(pub_raw) if pub_raw else datetime.now(timezone.utc)
        except Exception:
            pub_dt = datetime.now(timezone.utc)

        guid = str(entry.get("id") or entry.get("guid") or enclosure_url)
        episodes.append(
            {
                "guid": guid,
                "title": str(entry.get("title", "Untitled Episode")),
                "description": str(entry.get("summary", "") or entry.get("title", "")),
                "pub_date": pub_dt.isoformat(),
                "source_url": enclosure_url,
                "expected_size": enclosure_len,
            }
        )
    return episodes


async def _download_file(url: str, dest: Path) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    async with httpx.AsyncClient(timeout=120.0, follow_redirects=True) as client:
        async with client.stream("GET", url) as resp:
            resp.raise_for_status()
            with tmp.open("wb") as f:
                async for chunk in resp.aiter_bytes(1024 * 64):
                    f.write(chunk)
    tmp.replace(dest)
    return dest


async def migrate_show(
    *,
    show_id: str,
    rss_source: str,
    base_dir: Path,
    dry_run: bool = False,
) -> int:
    pages_base, shows = load_shows_registry(base_dir)
    if show_id not in shows:
        print(f"Unknown show '{show_id}'. Available: {', '.join(shows.keys())}")
        return 1

    show = shows[show_id]
    paths = resolve_show_paths(base_dir, show.id, create=True)
    state_path = paths.metadata_dir / "migration_state.json"
    state = _load_migration_state(state_path)

    episodes = _discover_from_rss(rss_source)
    print(f"Discovered {len(episodes)} episodes for '{show.id}' from {rss_source}")
    if dry_run:
        for idx, ep in enumerate(episodes, start=1):
            done = ep["guid"] in state["episodes"] and state["episodes"][ep["guid"]].get("status") == "migrated"
            print(f"  [{idx}/{len(episodes)}] {'SKIP (migrated)' if done else 'MIGRATE'}: {ep['title']} ({ep['pub_date'][:10]})")
        return 0

    ia_cfg = InternetArchiveConfig(
        access_key_id=os.getenv("IA_ACCESS_KEY_ID", ""),
        secret_access_key=os.getenv("IA_SECRET_ACCESS_KEY", ""),
        identifier=show.archive_identifier,
    )
    publisher = InternetArchivePublisher(ia_cfg, show_title=show.title, author=show.author)

    upload_delay = get_ia_upload_delay_seconds()
    rss_inputs: list[RssEpisodeInput] = []
    for idx, ep in enumerate(episodes, start=1):
        guid = ep["guid"]
        existing = state["episodes"].get(guid, {})
        pub_dt = datetime.fromisoformat(ep["pub_date"])

        if existing.get("status") == "migrated" and existing.get("ia_url"):
            print(f"[{idx}/{len(episodes)}] Already migrated: {ep['title']}")
            rss_inputs.append(
                RssEpisodeInput(
                    guid=guid,
                    title=ep["title"],
                    description=ep["description"],
                    pub_date=pub_dt,
                    media_url=existing["ia_url"],
                    size_bytes=int(existing.get("size_bytes", 0)),
                    duration_seconds=int(existing.get("duration_seconds", 0)),
                )
            )
            continue

        safe_date = pub_dt.date().isoformat()
        local_mp3 = paths.episodes_dir / f"{safe_date}_{idx:03d}.mp3"
        if not local_mp3.is_file():
            print(f"[{idx}/{len(episodes)}] Downloading: {ep['source_url']}")
            await _download_file(ep["source_url"], local_mp3)

        size_bytes = local_mp3.stat().st_size
        checksum = _sha256(local_mp3)
        duration = get_mp3_duration_seconds(local_mp3)

        try:
            published = await publisher.publish(
                audio_path=local_mp3,
                title=ep["title"],
                description=ep["description"],
                episode_date=pub_dt.date(),
                remote_filename=local_mp3.name,
            )
        except ThrottlingError as exc:
            print(f"[STOP] Repeated Internet Archive throttling: {exc}")
            print("Progress up to the previous episode is saved. Re-run later to resume.")
            return 2

        state["episodes"][guid] = {
            "status": "migrated",
            "title": ep["title"],
            "pub_date": ep["pub_date"],
            "ia_url": published.media_url,
            "size_bytes": size_bytes,
            "sha256": checksum,
            "duration_seconds": duration,
        }
        _save_migration_state(state_path, state)

        rss_inputs.append(
            RssEpisodeInput(
                guid=guid,
                title=ep["title"],
                description=ep["description"],
                pub_date=pub_dt,
                media_url=published.media_url,
                size_bytes=size_bytes,
                duration_seconds=duration,
            )
        )

        if idx < len(episodes) and upload_delay > 0:
            print(f"Waiting {upload_delay:.0f}s before next upload (IA_UPLOAD_DELAY_SECONDS)...")
            await asyncio.sleep(upload_delay)

    feed_xml = build_spotify_rss_xml(show, rss_inputs, feed_base_url=pages_base)
    staged = stage_show_for_github_pages(base_dir, show, feed_xml)
    print(f"Updated RSS feed written to {staged}")
    return 0


def main() -> int:
    configure_logging()
    parser = argparse.ArgumentParser(description="Migrate Podbean episodes to Internet Archive + GitHub Pages RSS.")
    parser.add_argument("--show", required=True, help="Show ID from shows.json")
    parser.add_argument("--rss-source", required=True, help="Podbean RSS feed URL or local XML file path")
    parser.add_argument("--dry-run", action="store_true", help="Preview migration without downloading or uploading")
    parser.add_argument("--base-dir", default=".", help="Repository root directory")
    args = parser.parse_args()
    base_dir = Path(args.base_dir).resolve()
    load_dotenv(base_dir / ".env")

    return asyncio.run(
        migrate_show(
            show_id=args.show,
            rss_source=args.rss_source,
            base_dir=base_dir,
            dry_run=args.dry_run,
        )
    )


if __name__ == "__main__":
    sys.exit(main())
