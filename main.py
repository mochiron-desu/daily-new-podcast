"""Multi-show podcast pipeline entrypoint: python main.py --show <show_id>."""

from __future__ import annotations

import argparse
import asyncio
import sys
from datetime import date
from pathlib import Path

from src.config import load_config
from src.pipeline import run_daily_pipeline
from src.shows import load_shows_registry
from src.utils import configure_logging


def main() -> int:
    parser = argparse.ArgumentParser(description="Run podcast pipeline for a configured show.")
    parser.add_argument("--show", required=True, help="Show ID from shows.json (e.g. morning-briefing)")
    parser.add_argument("--date", default=None, help="Target date YYYY-MM-DD (default: today)")
    parser.add_argument("--dry-run", action="store_true", help="Run without publishing")
    parser.add_argument("--force", action="store_true", help="Force regeneration even if already published")
    parser.add_argument("--base-dir", default=".", help="Repository root directory")
    args = parser.parse_args()

    configure_logging()
    base_dir = Path(args.base_dir).resolve()
    _, shows = load_shows_registry(base_dir)
    if args.show not in shows:
        print(f"Unknown show '{args.show}'. Available: {', '.join(shows.keys())}")
        return 1

    show = shows[args.show]
    config_file = base_dir / show.config_path
    cfg = load_config(config_path=config_file, base_dir=base_dir)
    target_date = date.fromisoformat(args.date) if args.date else None

    result = asyncio.run(
        run_daily_pipeline(
            cfg,
            target_date=target_date,
            dry_run=args.dry_run,
            force=args.force,
        )
    )
    print(f"[{result.status}] {result.title} ({result.episode_date}) -> {result.remote_media_url or 'local'}")
    return 0 if result.status != "failed" else 1


if __name__ == "__main__":
    sys.exit(main())
