"""Centralized show registry and show-wise directory layout."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .utils import ensure_dir


@dataclass(frozen=True)
class ShowDefinition:
    """Configuration for a single podcast show."""

    id: str
    name: str
    archive_identifier: str
    feed_filename: str
    title: str
    description: str
    language: str = "en"
    author: str = "Podcast Host"
    owner_email: str = ""
    owner_email_env: str = "PODCAST_OWNER_EMAIL"
    category: str = "News"
    explicit: bool = False
    itunes_type: str = "episodic"
    artwork_path: str = "assets/cover.jpg"
    config_path: str = "config.yaml"


@dataclass(frozen=True)
class ShowPaths:
    """Isolated local directory structure for a single show."""

    root: Path
    episodes_dir: Path
    artwork_dir: Path
    metadata_dir: Path
    feed_xml_path: Path
    shared_logs_dir: Path
    shared_config_dir: Path


def load_shows_registry(base_dir: Path, registry_path: Path | None = None) -> tuple[str, dict[str, ShowDefinition]]:
    """Load shows.json and return (github_pages_base_url, {show_id: ShowDefinition})."""
    target = registry_path or (base_dir / "shows.json")
    if not target.is_file():
        raise FileNotFoundError(f"Show registry not found: {target}")

    raw: dict[str, Any] = json.loads(target.read_text(encoding="utf-8"))
    pages_base = os.getenv("GITHUB_PAGES_BASE_URL", "").strip() or str(raw.get("github_pages_base_url", "")).strip()
    shows: dict[str, ShowDefinition] = {}

    for item in raw.get("shows", []):
        sid = str(item["id"]).strip()
        email_env = str(item.get("owner_email_env", "")).strip()
        explicit_email = str(item.get("owner_email", "")).strip()
        owner_email = (
            (os.getenv(email_env, "").strip() if email_env else "")
            or explicit_email
            or os.getenv("PODCAST_OWNER_EMAIL", "").strip()
        )
        shows[sid] = ShowDefinition(
            id=sid,
            name=str(item.get("name", sid)),
            archive_identifier=str(item.get("archive_identifier", sid)),
            feed_filename=str(item.get("feed_filename", f"{sid}.xml")),
            title=str(item.get("title", item.get("name", sid))),
            description=str(item.get("description", "")),
            language=str(item.get("language", "en")),
            author=str(item.get("author", "Podcast Host")),
            owner_email=owner_email,
            owner_email_env=email_env,
            category=str(item.get("category", "News")),
            explicit=bool(item.get("explicit", False)),
            itunes_type=str(item.get("itunes_type", "episodic")),
            artwork_path=str(item.get("artwork_path", "assets/cover.jpg")),
            config_path=str(item.get("config_path", "config.yaml")),
        )
    return pages_base, shows


def resolve_show_paths(base_dir: Path, show_id: str, create: bool = True) -> ShowPaths:
    """Return isolated show-wise directory paths under podcasts/<show_id>/."""
    podcasts_root = base_dir / "podcasts"
    show_root = podcasts_root / show_id
    paths = ShowPaths(
        root=show_root,
        episodes_dir=show_root / "episodes",
        artwork_dir=show_root / "artwork",
        metadata_dir=show_root / "metadata",
        feed_xml_path=show_root / "feed.xml",
        shared_logs_dir=podcasts_root / "shared" / "logs",
        shared_config_dir=podcasts_root / "shared" / "configuration",
    )
    if create:
        for d in (
            paths.root,
            paths.episodes_dir,
            paths.artwork_dir,
            paths.metadata_dir,
            paths.shared_logs_dir,
            paths.shared_config_dir,
        ):
            ensure_dir(d)
    return paths
