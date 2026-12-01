"""Podcast publisher factory and backends."""

from __future__ import annotations

from ..config import AppConfig
from ..memory.db import StateDB
from .base import PublishedEpisode, PublisherBackend, PublisherError
from .internet_archive import InternetArchivePublisher, build_ia_direct_url
from .podbean_client import PodbeanPublisher
from .rss_builder import LocalRssPublisher, build_rss_feed_xml


def build_publisher(cfg: AppConfig, db: StateDB) -> PublisherBackend:
    """Instantiate configured publisher backend ('internet_archive', 'podbean', or 'local_rss')."""
    if cfg.publisher_backend == "local_rss":
        return LocalRssPublisher(cfg, db)
    if cfg.publisher_backend == "podbean":
        return PodbeanPublisher(cfg.podbean)
    return InternetArchivePublisher(
        cfg.internet_archive,
        show_title=cfg.podcast.show_title,
        author=cfg.podcast.author,
    )


__all__ = [
    "InternetArchivePublisher",
    "LocalRssPublisher",
    "PodbeanPublisher",
    "PublishedEpisode",
    "PublisherBackend",
    "PublisherError",
    "build_ia_direct_url",
    "build_publisher",
    "build_rss_feed_xml",
]

