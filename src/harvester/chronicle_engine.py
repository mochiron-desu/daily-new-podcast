"""Chronicle topic engine for long-format narrative podcasts (folklore, cold cases, historical mysteries)."""

from __future__ import annotations

import html
import json
import logging
import random
import re
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Sequence

import yaml

from ..memory.db import StateDB
from ..utils import ensure_dir, slugify

logger = logging.getLogger(__name__)

CHRONICLE_ROTATION: tuple[str, ...] = (
    "folklore",
    "cold_cases",
    "historical_mysteries",
)

CATEGORY_DISPLAY_NAMES: dict[str, str] = {
    "folklore": "Historical Horror, Folklore & Paranormal Accounts",
    "cold_cases": "Cold Cases, Missing Persons & Unidentified Remains",
    "historical_mysteries": "Historical Mysteries, Strange Events & Documented Incidents",
}

WIKIPEDIA_CATEGORIES: dict[str, tuple[str, ...]] = {
    "folklore": (
        "Category:Folklore",
        "Category:Reportedly_haunted_locations",
        "Category:Witch_trials",
        "Category:Urban_legends",
        "Category:Cryptids",
        "Category:Ghost_lore",
    ),
    "cold_cases": (
        "Category:Unsolved_murders",
        "Category:Unsolved_murders_in_the_United_States",
        "Category:Missing_person_cases",
        "Category:People_who_disappeared_mysteriously",
        "Category:Unidentified_decedents",
    ),
    "historical_mysteries": (
        "Category:Historical_mysteries",
        "Category:Unexplained_disappearances",
        "Category:Mass_hysteria",
        "Category:Maritime_mysteries",
        "Category:Hoaxes",
        "Category:Out-of-place_artifacts",
    ),
}

RSS_SOURCES: dict[str, tuple[tuple[str, str], ...]] = {
    "folklore": (
        ("The Public Domain Review", "https://publicdomainreview.org/feed/"),
        ("Atlas Obscura", "https://www.atlasobscura.com/feeds/latest"),
    ),
    "cold_cases": (
        ("The Charley Project", "https://charleyproject.org/feed"),
    ),
    "historical_mysteries": (
        ("Damn Interesting", "https://www.damninteresting.com/feed/"),
        ("Smithsonian Magazine - History", "https://www.smithsonianmag.com/rss/history/"),
    ),
}

WP_JSON_SOURCES: dict[str, tuple[tuple[str, str], ...]] = {
    "historical_mysteries": (
        ("Damn Interesting", "https://www.damninteresting.com/wp-json/wp/v2/posts"),
    ),
}

_USER_AGENT = "TheHollowHoursBot/1.0 (+https://github.com/mochiron-desu/daily-new-podcast)"


@dataclass(frozen=True)
class ChronicleTopic:
    id: str
    title: str
    category: str
    summary: str
    body: str
    source_name: str
    source_urls: tuple[str, ...] = ()
    tags: tuple[str, ...] = ()

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "title": self.title,
            "category": self.category,
            "source_name": self.source_name,
            "tags": list(self.tags),
            "source_urls": list(self.source_urls),
            "summary": self.summary,
            "body": self.body,
        }


def _clean_html(raw_html: str) -> str:
    """Strip HTML tags, scripts, styles, and normalize whitespace."""
    text = re.sub(r"<style.*?</style>", "", raw_html, flags=re.DOTALL | re.IGNORECASE)
    text = re.sub(r"<script.*?</script>", "", text, flags=re.DOTALL | re.IGNORECASE)
    text = re.sub(r"<br\s*/?>", "\n", text, flags=re.IGNORECASE)
    text = re.sub(r"</p>", "\n\n", text, flags=re.IGNORECASE)
    text = re.sub(r"<[^>]+>", "", text)
    text = html.unescape(text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def _http_get_bytes(url: str, timeout: float = 15.0) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": _USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def load_chronicle_topic_from_file(path: Path) -> ChronicleTopic:
    """Load a ChronicleTopic from a YAML file."""
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    title = str(data.get("title") or path.stem.replace("-", " ").title())
    topic_id = str(data.get("id") or slugify(title))
    category = str(data.get("category") or path.parent.name or "historical_mysteries")
    return ChronicleTopic(
        id=topic_id,
        title=title,
        category=category,
        summary=str(data.get("summary") or ""),
        body=str(data.get("body") or ""),
        source_name=str(data.get("source_name") or "Curated Archive"),
        source_urls=tuple(str(u) for u in (data.get("source_urls") or [])),
        tags=tuple(str(t) for t in (data.get("tags") or [])),
    )


def load_chronicle_topics(topics_dir: Path) -> list[ChronicleTopic]:
    """Recursively load all YAML chronicle topics from topics_dir."""
    if not topics_dir.is_dir():
        return []
    topics: list[ChronicleTopic] = []
    for ext in ("*.yaml", "*.yml"):
        for path in sorted(topics_dir.rglob(ext)):
            if path.name.startswith((".", "_")):
                continue
            try:
                topics.append(load_chronicle_topic_from_file(path))
            except Exception as exc:
                logger.warning("Failed to load chronicle topic from %s: %s", path, exc)
    return topics


def save_chronicle_topic_to_yaml(topic: ChronicleTopic, output_dir: Path) -> Path:
    """Persist a ChronicleTopic as YAML under output_dir/<category>/<id>.yaml."""
    cat_dir = output_dir / topic.category
    ensure_dir(cat_dir)
    file_path = cat_dir / f"{topic.id}.yaml"
    with open(file_path, "w", encoding="utf-8") as f:
        yaml.dump(topic.to_dict(), f, sort_keys=False, allow_unicode=True)
    return file_path


def fetch_wikipedia_category_topics(
    category: str,
    *,
    limit: int = 10,
    min_words: int = 350,
    max_chars: int = 14000,
    timeout: float = 15.0,
) -> list[ChronicleTopic]:
    """Fetch full-text Wikipedia articles from category pools for the given chronicle category."""
    wiki_cats = list(WIKIPEDIA_CATEGORIES.get(category, ()))
    if not wiki_cats:
        return []

    random.shuffle(wiki_cats)
    candidate_titles: list[str] = []

    for wiki_cat in wiki_cats[:3]:
        params = urllib.parse.urlencode(
            {
                "action": "query",
                "list": "categorymembers",
                "cmtitle": wiki_cat,
                "cmtype": "page",
                "cmlimit": "40",
                "format": "json",
            }
        )
        url = f"https://en.wikipedia.org/w/api.php?{params}"
        try:
            payload = json.loads(_http_get_bytes(url, timeout=timeout).decode("utf-8"))
        except Exception as exc:
            logger.warning("Wikipedia category fetch failed (%s): %s", wiki_cat, exc)
            continue

        members = payload.get("query", {}).get("categorymembers", [])
        for m in members:
            title = str(m.get("title", "")).strip()
            if not title or title.lower().startswith(("list of ", "index of ", "outline of ")):
                continue
            if title not in candidate_titles:
                candidate_titles.append(title)

    if not candidate_titles:
        return []

    random.shuffle(candidate_titles)
    topics: list[ChronicleTopic] = []

    # Query extracts in batches of 10 titles
    for idx in range(0, min(len(candidate_titles), limit * 3), 10):
        batch = candidate_titles[idx : idx + 10]
        params = urllib.parse.urlencode(
            {
                "action": "query",
                "prop": "extracts|info",
                "explaintext": "1",
                "inprop": "url",
                "titles": "|".join(batch),
                "format": "json",
            }
        )
        url = f"https://en.wikipedia.org/w/api.php?{params}"
        try:
            payload = json.loads(_http_get_bytes(url, timeout=timeout).decode("utf-8"))
        except Exception as exc:
            logger.warning("Wikipedia extract fetch failed: %s", exc)
            continue

        pages = payload.get("query", {}).get("pages", {})
        for page in pages.values():
            if "missing" in page:
                continue
            title = str(page.get("title", "")).strip()
            extract = str(page.get("extract", "")).strip()
            full_url = str(page.get("fullurl", "")).strip()
            if not title or len(extract.split()) < min_words:
                continue

            body = extract[:max_chars].strip()
            paragraphs = [p.strip() for p in body.split("\n\n") if p.strip()]
            summary = paragraphs[0] if paragraphs else body[:400]

            topics.append(
                ChronicleTopic(
                    id=slugify(title),
                    title=title,
                    category=category,
                    summary=summary,
                    body=body,
                    source_name="Wikipedia",
                    source_urls=(full_url,) if full_url else (),
                    tags=(category, "wikipedia"),
                )
            )
            if len(topics) >= limit:
                return topics

    return topics


def fetch_rss_chronicle_topics(
    category: str,
    *,
    limit_per_feed: int = 10,
    min_words: int = 250,
    max_chars: int = 14000,
    timeout: float = 15.0,
) -> list[ChronicleTopic]:
    """Fetch full-text articles from RSS feeds configured for the given category."""
    feeds = RSS_SOURCES.get(category, ())
    topics: list[ChronicleTopic] = []

    for source_name, feed_url in feeds:
        try:
            raw_xml = _http_get_bytes(feed_url, timeout=timeout)
            root = ET.fromstring(raw_xml)
        except Exception as exc:
            logger.warning("Failed to fetch/parse RSS %s (%s): %s", source_name, feed_url, exc)
            continue

        for item in root.findall(".//item")[:limit_per_feed]:
            title_el = item.find("title")
            link_el = item.find("link")
            content_el = item.find("{http://purl.org/rss/1.0/modules/content/}encoded")
            desc_el = item.find("description")

            if title_el is None or link_el is None:
                continue

            title = html.unescape((title_el.text or "").strip())
            link = (link_el.text or "").strip()
            raw_body = (
                content_el.text
                if content_el is not None and content_el.text
                else (desc_el.text if desc_el is not None and desc_el.text else "")
            )
            clean_body = _clean_html(raw_body)
            if not title or len(clean_body.split()) < min_words:
                continue

            body = clean_body[:max_chars].strip()
            paragraphs = [p.strip() for p in body.split("\n\n") if p.strip()]
            summary = paragraphs[0] if paragraphs else body[:400]
            tags = tuple(
                cat.text.strip()
                for cat in item.findall("category")
                if cat.text and not cat.text.strip().startswith("http")
            )[:5]

            topics.append(
                ChronicleTopic(
                    id=slugify(title),
                    title=title,
                    category=category,
                    summary=summary,
                    body=body,
                    source_name=source_name,
                    source_urls=(link,) if link else (),
                    tags=tags or (category,),
                )
            )

    return topics


def fetch_wp_json_chronicle_topics(
    category: str,
    *,
    page: int = 1,
    per_page: int = 10,
    min_words: int = 300,
    max_chars: int = 14000,
    timeout: float = 15.0,
) -> list[ChronicleTopic]:
    """Fetch paginated WordPress REST API posts for deep archive harvesting."""
    sources = WP_JSON_SOURCES.get(category, ())
    topics: list[ChronicleTopic] = []

    for source_name, base_url in sources:
        url = f"{base_url}?per_page={per_page}&page={page}"
        try:
            posts = json.loads(_http_get_bytes(url, timeout=timeout).decode("utf-8"))
        except Exception as exc:
            logger.warning("WP-JSON fetch failed (%s page=%d): %s", source_name, page, exc)
            continue

        if not isinstance(posts, list):
            continue

        for post in posts:
            title = _clean_html(str(post.get("title", {}).get("rendered", ""))).strip()
            link = str(post.get("link", "")).strip()
            content_html = str(post.get("content", {}).get("rendered", ""))
            clean_body = _clean_html(content_html)
            if not title or len(clean_body.split()) < min_words:
                continue

            body = clean_body[:max_chars].strip()
            paragraphs = [p.strip() for p in body.split("\n\n") if p.strip()]
            summary = paragraphs[0] if paragraphs else body[:400]

            topics.append(
                ChronicleTopic(
                    id=slugify(title),
                    title=title,
                    category=category,
                    summary=summary,
                    body=body,
                    source_name=source_name,
                    source_urls=(link,) if link else (),
                    tags=(category,),
                )
            )

    return topics


def harvest_category_topics(category: str, *, limit: int = 8) -> list[ChronicleTopic]:
    """Harvest fresh topics for a single chronicle category from RSS, WP-JSON, and Wikipedia."""
    collected: list[ChronicleTopic] = []
    collected.extend(fetch_rss_chronicle_topics(category, limit_per_feed=limit))
    if len(collected) < limit:
        collected.extend(fetch_wp_json_chronicle_topics(category, page=1, per_page=limit))
    if len(collected) < limit:
        collected.extend(fetch_wikipedia_category_topics(category, limit=limit))
    return collected


def ensure_chronicle_bank_fresh(
    topics_dir: Path,
    db: StateDB,
    *,
    min_unplayed_per_category: int = 4,
) -> int:
    """Auto-replenish any chronicle category whose unplayed topic count falls below threshold."""
    local_topics = load_chronicle_topics(topics_dir)
    aired_ids = db.get_all_aired_topic_ids()
    existing_ids = {t.id for t in local_topics} | aired_ids
    existing_titles = {t.title.strip().lower() for t in local_topics}
    added = 0

    for category in CHRONICLE_ROTATION:
        unplayed_in_cat = [
            t for t in local_topics
            if t.category == category and t.id not in aired_ids
        ]
        if len(unplayed_in_cat) >= min_unplayed_per_category:
            continue

        logger.info(
            "Category '%s' has %d unplayed topic(s) (< %d). Fetching fresh topics...",
            category,
            len(unplayed_in_cat),
            min_unplayed_per_category,
        )
        candidates = harvest_category_topics(category, limit=min_unplayed_per_category * 2)
        for topic in candidates:
            norm_title = topic.title.strip().lower()
            if topic.id in existing_ids or norm_title in existing_titles:
                continue
            save_chronicle_topic_to_yaml(topic, topics_dir)
            existing_ids.add(topic.id)
            existing_titles.add(norm_title)
            added += 1
            logger.info("Saved chronicle topic [%s]: '%s' (%s)", category, topic.title, topic.id)

    return added


def next_chronicle_category(db: StateDB, target_date: date) -> str:
    """Return the next category in the strict 3-day rotation: folklore -> cold_cases -> historical_mysteries."""
    last_cat = db.get_last_aired_topic_category()
    if last_cat in CHRONICLE_ROTATION:
        idx = CHRONICLE_ROTATION.index(last_cat)
        return CHRONICLE_ROTATION[(idx + 1) % len(CHRONICLE_ROTATION)]
    return CHRONICLE_ROTATION[target_date.toordinal() % len(CHRONICLE_ROTATION)]


def select_today_chronicle_topic(
    topics: Sequence[ChronicleTopic],
    db: StateDB,
    target_date: date,
    *,
    topics_dir: Path | None = None,
) -> ChronicleTopic:
    """Select an unplayed chronicle topic for today's rotated category. Strictly NEVER repeats aired topics."""
    aired_ids = db.get_all_aired_topic_ids()
    unplayed = [t for t in topics if t.id not in aired_ids]
    target_cat = next_chronicle_category(db, target_date)

    matching = [t for t in unplayed if t.category == target_cat]
    if not matching:
        logger.warning("No unplayed topics left for category '%s'; harvesting on the fly...", target_cat)
        fetched = harvest_category_topics(target_cat, limit=8)
        for topic in fetched:
            if topic.id not in aired_ids:
                if topics_dir is not None:
                    save_chronicle_topic_to_yaml(topic, topics_dir)
                matching.append(topic)
                unplayed.append(topic)

    if matching:
        return matching[0]

    if unplayed:
        return unplayed[0]

    raise RuntimeError(
        "Zero unplayed chronicle topics remain and no new topics could be harvested. "
        "Episodes are strictly never repeated."
    )
