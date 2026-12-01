"""Validate a show's generated RSS feed against Spotify's podcast specification."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from dotenv import load_dotenv

from src.publisher.feed_validator import validate_rss_feed_xml
from src.shows import load_shows_registry, resolve_show_paths


def main() -> int:
    parser = argparse.ArgumentParser(description="Validate a show's RSS feed for Spotify ingestion.")
    parser.add_argument("--show", required=True, help="Show ID from shows.json (e.g. morning-briefing)")
    parser.add_argument("--check-urls", action="store_true", help="Perform live HTTP HEAD checks on audio URLs")
    parser.add_argument("--base-dir", default=".", help="Repository root directory")
    args = parser.parse_args()

    base_dir = Path(args.base_dir).resolve()
    load_dotenv(base_dir / ".env")
    pages_base, shows = load_shows_registry(base_dir)
    if args.show not in shows:
        print(f"Unknown show '{args.show}'. Available: {', '.join(shows.keys())}")
        return 1

    show = shows[args.show]
    paths = resolve_show_paths(base_dir, show.id, create=False)
    feed_path = paths.feed_xml_path
    if not feed_path.is_file():
        print(f"[FAIL] Feed file not found: {feed_path}")
        return 1

    feed_url = f"{pages_base.rstrip('/')}/podcasts/{show.feed_filename}" if pages_base else ""
    artwork_path = (base_dir / show.artwork_path) if show.artwork_path else None
    result = validate_rss_feed_xml(
        feed_path.read_bytes(),
        feed_url=feed_url,
        artwork_path=artwork_path,
        check_urls=args.check_urls,
    )

    for w in result.warnings:
        print(f"[WARN] {w}")
    for e in result.errors:
        print(f"[FAIL] {e}")

    if result.ok:
        print(f"[OK] Feed '{show.id}' passed Spotify RSS validation ({feed_path})")
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
