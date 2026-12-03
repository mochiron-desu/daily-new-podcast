"""Async RSS harvester with HTML sanitization and cross-outlet story clustering."""

from __future__ import annotations

import asyncio
import html
import json
import logging
import re
from calendar import timegm
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from typing import Any, Iterable

import feedparser
import httpx

from ..config import FeedConfig, HarvesterConfig
from ..utils import jaccard_similarity, slugify, tokenize_keywords

logger = logging.getLogger(__name__)

_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")


@dataclass(frozen=True)
class NewsArticle:
    title: str
    summary: str
    url: str
    source_name: str
    category: str
    published_at: datetime | None
    weight: float = 1.0
    keywords: frozenset[str] = field(default_factory=frozenset)
    title_keywords: frozenset[str] = field(default_factory=frozenset)


@dataclass
class StoryCluster:
    cluster_id: str
    headline: str
    category: str
    sources: list[str]
    urls: list[str]
    summaries: list[str]
    keywords: set[str]
    score: float
    latest_published: datetime | None
    title_keywords: set[str] = field(default_factory=set)
    full_text: str = ""

    @property
    def merged_summary(self) -> str:
        seen: list[str] = []
        for item in self.summaries:
            cleaned = item.strip()
            if cleaned and cleaned not in seen:
                seen.append(cleaned)
            if len(seen) >= 3:
                break
        return " ".join(seen)


def clean_html_text(raw: str | None, max_chars: int = 600) -> str:
    """Strip HTML markup, unescape entities, and collapse whitespace."""
    if not raw:
        return ""
    unescaped = html.unescape(raw)
    stripped = _TAG_RE.sub(" ", unescaped)
    collapsed = _WS_RE.sub(" ", stripped).strip()
    if len(collapsed) > max_chars:
        return collapsed[: max_chars - 3].rstrip() + "..."
    return collapsed


def sanitize_headline(raw_title: str | None) -> str:
    """Clean editorial suffixes, brand marks, and date watermarks from feed titles."""
    t = clean_html_text(raw_title, max_chars=240)
    if not t:
        return ""
    # Strip pipes and common editorial section tags
    t = re.sub(
        r"\|\s*(?:Above the Fold|Explained|Analysis|Highlights|Live Updates|Live|Opinion|Editorial|Premium|Video|Watch|Podcast).*$",
        "",
        t,
        flags=re.IGNORECASE,
    )
    # Strip trailing news outlet brand names
    t = re.sub(
        r"\s*[-–—]\s*(?:The Hindu|Hindustan Times|Indian Express|NDTV|Times of India|Livemint|Economic Times|ET Tech|Sportstar|Inc42).*$",
        "",
        t,
        flags=re.IGNORECASE,
    )
    # Strip dates like "Nov 11, 2026" or "11 November 2026"
    t = re.sub(r"\b(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+\d{1,2}(?:,\s*\d{4})?\b", "", t, flags=re.IGNORECASE)
    t = re.sub(r"\b\d{1,2}\s+(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*(?:,\s*\d{4})?\b", "", t, flags=re.IGNORECASE)
    # Clean dangling punctuation and spaces
    t = re.sub(r"\s*[|:–—,-]\s*$", "", t).strip()
    return t or clean_html_text(raw_title, max_chars=240)


def _parse_entry_datetime(entry: dict) -> datetime | None:
    for key in ("published_parsed", "updated_parsed"):
        parsed = entry.get(key)
        if parsed is not None:
            try:
                ts = timegm(parsed)
                return datetime.fromtimestamp(ts, tz=timezone.utc)
            except (TypeError, ValueError, OverflowError):
                continue
    return None


def parse_feed_xml(
    xml_bytes: bytes,
    feed: FeedConfig,
    max_items: int,
) -> list[NewsArticle]:
    """Parse raw RSS/Atom bytes into normalized NewsArticle objects."""
    parsed = feedparser.parse(xml_bytes)
    articles: list[NewsArticle] = []
    for entry in parsed.entries[:max_items]:
        title = sanitize_headline(entry.get("title"))
        if not title:
            continue
        raw_summary = entry.get("summary") or entry.get("description") or ""
        summary = clean_html_text(raw_summary, max_chars=550)
        url = str(entry.get("link") or "").strip()
        published_at = _parse_entry_datetime(entry)
        title_keywords = frozenset(tokenize_keywords(title))
        keywords = frozenset(tokenize_keywords(f"{title} {summary[:200]}"))
        articles.append(
            NewsArticle(
                title=title,
                summary=summary,
                url=url,
                source_name=feed.name,
                category=feed.category,
                published_at=published_at,
                weight=feed.weight,
                keywords=keywords,
                title_keywords=title_keywords,
            )
        )
    return articles


async def _fetch_single_feed(
    client: httpx.AsyncClient,
    feed: FeedConfig,
    max_items: int,
) -> list[NewsArticle]:
    try:
        response = await client.get(feed.url, follow_redirects=True)
        response.raise_for_status()
        articles = parse_feed_xml(response.content, feed, max_items=max_items)
        logger.info("Fetched %d item(s) from %s", len(articles), feed.name)
        return articles
    except Exception as exc:
        logger.warning(
            "Failed to fetch feed '%s' (%s): %s: %s",
            feed.name,
            feed.url,
            type(exc).__name__,
            exc,
        )
        return []


def _recency_bonus(published_at: datetime | None, reference_now: datetime) -> float:
    if published_at is None:
        return 0.4
    age_hours = max(0.0, (reference_now - published_at).total_seconds() / 3600.0)
    if age_hours <= 6:
        return 1.5
    if age_hours <= 16:
        return 1.1
    if age_hours <= 24:
        return 0.8
    return 0.4


def _select_balanced_clusters(
    clusters: list[StoryCluster],
    max_clusters: int,
) -> list[StoryCluster]:
    """Pick up to max_clusters prioritizing National/Regional coverage, then sort by score."""
    if max_clusters <= 0 or len(clusters) <= max_clusters:
        return clusters[:max_clusters]

    buckets: dict[str, list[StoryCluster]] = {}
    for cluster in clusters:
        buckets.setdefault(cluster.category, []).append(cluster)

    # High priority for National and Regional news so morning listeners get strong domestic coverage
    cycle_order = ["National", "Regional", "National", "Regional", "International", "Sports", "Tech"]
    for cat in buckets:
        if cat not in cycle_order:
            cycle_order.append(cat)

    selected: list[StoryCluster] = []
    bucket_indices: dict[str, int] = {c: 0 for c in buckets}

    while len(selected) < max_clusters:
        added_this_round = False
        for cat in cycle_order:
            if cat in buckets:
                idx = bucket_indices[cat]
                if idx < len(buckets[cat]):
                    selected.append(buckets[cat][idx])
                    bucket_indices[cat] += 1
                    added_this_round = True
                    if len(selected) >= max_clusters:
                        break
        if not added_this_round:
            break

    selected.sort(key=lambda c: (c.score, bool(c.merged_summary)), reverse=True)
    return selected


def cluster_articles(
    articles: Iterable[NewsArticle],
    cfg: HarvesterConfig,
    reference_now: datetime | None = None,
) -> list[StoryCluster]:
    """Filter recent articles, deduplicate/cluster similar stories, and rank clusters."""
    now = reference_now or datetime.now(timezone.utc)
    cutoff = now - timedelta(hours=cfg.lookback_hours)

    all_articles = list(articles)
    recent = [a for a in all_articles if a.published_at is None or a.published_at >= cutoff]
    if len(recent) < cfg.min_articles_fallback:
        # Keep recent first, then fill from newest remaining items so sparse days still work.
        sorted_all = sorted(
            all_articles,
            key=lambda a: a.published_at or datetime.min.replace(tzinfo=timezone.utc),
            reverse=True,
        )
        recent = sorted_all[: max(cfg.min_articles_fallback, len(recent))]

    # Deduplicate identical URLs or near-identical titles before clustering.
    seen_urls: set[str] = set()
    unique_articles: list[NewsArticle] = []
    for art in recent:
        if art.url and art.url in seen_urls:
            continue
        if art.url:
            seen_urls.add(art.url)
        unique_articles.append(art)

    clusters: list[StoryCluster] = []
    for art in unique_articles:
        art_tokens = set(art.keywords) or tokenize_keywords(art.title)
        art_title_tokens = set(art.title_keywords) or tokenize_keywords(art.title)
        best_cluster: StoryCluster | None = None
        best_sim = 0.0
        for cluster in clusters:
            title_sim = (
                jaccard_similarity(art_title_tokens, cluster.title_keywords)
                if art_title_tokens and cluster.title_keywords
                else 0.0
            )
            content_sim = jaccard_similarity(art_tokens, cluster.keywords)
            # Blended metric: shared title keywords indicate same event, content confirms details
            sim = (0.5 * title_sim + 0.5 * content_sim) if title_sim > 0.0 else content_sim
            if sim >= cfg.cluster_similarity_threshold and sim > best_sim:
                best_sim = sim
                best_cluster = cluster

        bonus = _recency_bonus(art.published_at, now)
        if best_cluster is not None:
            if art.source_name not in best_cluster.sources:
                best_cluster.sources.append(art.source_name)
                best_cluster.score += 1.0 * art.weight
            if art.url and art.url not in best_cluster.urls:
                best_cluster.urls.append(art.url)
            if art.summary:
                best_cluster.summaries.append(art.summary)
            best_cluster.keywords |= art_tokens
            best_cluster.title_keywords |= art_title_tokens
            if art.published_at and (
                best_cluster.latest_published is None
                or art.published_at > best_cluster.latest_published
            ):
                best_cluster.latest_published = art.published_at
            best_cluster.score += 0.25 * bonus
        else:
            clusters.append(
                StoryCluster(
                    cluster_id=slugify(art.title),
                    headline=art.title,
                    category=art.category,
                    sources=[art.source_name],
                    urls=[art.url] if art.url else [],
                    summaries=[art.summary] if art.summary else [],
                    keywords=set(art_tokens),
                    title_keywords=set(art_title_tokens),
                    score=(1.0 * art.weight) + bonus,
                    latest_published=art.published_at,
                )
            )

    clusters.sort(key=lambda c: (c.score, bool(c.merged_summary)), reverse=True)
    return _select_balanced_clusters(clusters, cfg.max_clusters)


_JSON_LD_RE = re.compile(
    r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>',
    re.IGNORECASE | re.DOTALL,
)
_BOILERPLATE_MARKERS = (
    "all rights reserved",
    "cookie policy",
    "privacy policy",
    "subscribe to our",
    "sign in to continue",
    "download the app",
    "follow us on",
)


def _find_jsonld_article_body(node: Any) -> str:
    if isinstance(node, dict):
        body = node.get("articleBody")
        if isinstance(body, str) and len(body.strip()) >= 160:
            return body
        for val in node.values():
            found = _find_jsonld_article_body(val)
            if found:
                return found
    elif isinstance(node, list):
        for item in node:
            found = _find_jsonld_article_body(item)
            if found:
                return found
    return ""


class _ArticleHTMLParser(HTMLParser):
    _SKIP_TAGS = frozenset(
        {"script", "style", "noscript", "nav", "header", "footer", "aside", "form", "svg", "button"}
    )
    _MAIN_TAGS = frozenset({"article", "main"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._skip_depth = 0
        self._main_depth = 0
        self._in_p = False
        self._buf: list[str] = []
        self.main_paras: list[str] = []
        self.all_paras: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t in self._SKIP_TAGS:
            self._skip_depth += 1
        elif t in self._MAIN_TAGS:
            self._main_depth += 1
        elif t == "p" and self._skip_depth == 0:
            self._in_p = True
            self._buf = []

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in self._SKIP_TAGS and self._skip_depth > 0:
            self._skip_depth -= 1
        elif t in self._MAIN_TAGS and self._main_depth > 0:
            self._main_depth -= 1
        elif t == "p" and self._in_p:
            self._in_p = False
            text = _WS_RE.sub(" ", "".join(self._buf)).strip()
            if len(text) >= 45 and not any(m in text.lower() for m in _BOILERPLATE_MARKERS):
                self.all_paras.append(text)
                if self._main_depth > 0:
                    self.main_paras.append(text)
            self._buf = []

    def handle_data(self, data: str) -> None:
        if self._in_p and self._skip_depth == 0:
            self._buf.append(data)


def extract_article_text(raw_html: str, max_chars: int = 1800) -> str:
    """Extract clean article body text from HTML via JSON-LD articleBody or stdlib paragraph parsing."""
    if not raw_html or max_chars <= 0:
        return ""

    for match in _JSON_LD_RE.finditer(raw_html):
        snippet = match.group(1).strip()
        if not snippet:
            continue
        try:
            data = json.loads(snippet, strict=False)
        except Exception:
            continue
        body = _find_jsonld_article_body(data)
        if body:
            cleaned = clean_html_text(body, max_chars=max_chars)
            if len(cleaned) >= 160:
                return cleaned

    parser = _ArticleHTMLParser()
    try:
        parser.feed(raw_html)
        parser.close()
    except Exception:
        return ""

    paras = parser.main_paras if sum(len(p) for p in parser.main_paras) >= 200 else parser.all_paras
    if not paras:
        return ""
    joined = " ".join(paras)
    if len(joined) < 160:
        return ""
    if len(joined) > max_chars:
        return joined[: max_chars - 3].rstrip() + "..."
    return joined


async def enrich_clusters_with_articles(
    clusters: list[StoryCluster],
    cfg: HarvesterConfig,
    client: httpx.AsyncClient | None = None,
) -> int:
    """Fetch full article prose for top clusters concurrently. Returns enriched cluster count."""
    if cfg.enrich_top_clusters <= 0 or not clusters:
        return 0

    targets = clusters[: cfg.enrich_top_clusters]
    sem = asyncio.Semaphore(6)

    async def _enrich_one(http: httpx.AsyncClient, cluster: StoryCluster) -> bool:
        for url in cluster.urls[:2]:
            if not url:
                continue
            try:
                async with sem:
                    resp = await http.get(url, follow_redirects=True)
                if resp.status_code != 200:
                    continue
                ctype = resp.headers.get("content-type", "").lower()
                if ctype and "html" not in ctype and "xml" not in ctype:
                    continue
                extracted = extract_article_text(resp.text, max_chars=cfg.article_max_chars)
                if extracted and len(extracted) > len(cluster.merged_summary) + 60:
                    cluster.full_text = extracted
                    return True
            except Exception as exc:
                logger.debug("Article extraction skipped for '%s': %s", url, exc)
        return False

    if client is not None:
        results = await asyncio.gather(*[_enrich_one(client, c) for c in targets])
    else:
        headers = {
            "User-Agent": (
                "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
            )
        }
        timeout = httpx.Timeout(min(cfg.request_timeout_seconds, 10.0))
        async with httpx.AsyncClient(headers=headers, timeout=timeout) as owned_client:
            results = await asyncio.gather(*[_enrich_one(owned_client, c) for c in targets])

    enriched_count = sum(1 for ok in results if ok)
    logger.info(
        "Enriched %d/%d top story cluster(s) with full-article text",
        enriched_count,
        len(targets),
    )
    return enriched_count


async def harvest_feeds(
    feeds: Iterable[FeedConfig],
    cfg: HarvesterConfig,
    reference_now: datetime | None = None,
) -> list[StoryCluster]:
    """Fetch all configured RSS feeds concurrently, cluster, and enrich top stories."""
    feed_list = list(feeds)
    if not feed_list:
        raise RuntimeError("No RSS feeds configured in config.yaml")

    headers = {
        "User-Agent": (
            "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
        )
    }
    timeout = httpx.Timeout(cfg.request_timeout_seconds)
    async with httpx.AsyncClient(headers=headers, timeout=timeout) as client:
        batches = await asyncio.gather(
            *[
                _fetch_single_feed(client, feed, max_items=cfg.max_items_per_feed)
                for feed in feed_list
            ]
        )
        articles = [art for batch in batches for art in batch]
        if not articles:
            raise RuntimeError("All configured RSS feeds failed or returned zero articles.")

        clusters = cluster_articles(articles, cfg, reference_now=reference_now)
        if cfg.enrich_top_clusters > 0:
            await enrich_clusters_with_articles(clusters, cfg, client=client)

    logger.info(
        "Harvested %d article(s) -> %d deduplicated story cluster(s)",
        len(articles),
        len(clusters),
    )
    return clusters

