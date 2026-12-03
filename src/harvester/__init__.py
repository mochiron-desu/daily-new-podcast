"""News harvesting, deduplication, clustering, and dossier generation."""

from .dossier_builder import DossierArtifacts, build_dossier, build_weekly_dossier
from .rss_fetcher import (
    NewsArticle,
    StoryCluster,
    cluster_articles,
    enrich_clusters_with_articles,
    extract_article_text,
    harvest_feeds,
)

__all__ = [
    "DossierArtifacts",
    "NewsArticle",
    "StoryCluster",
    "build_dossier",
    "build_weekly_dossier",
    "cluster_articles",
    "enrich_clusters_with_articles",
    "extract_article_text",
    "harvest_feeds",
]

