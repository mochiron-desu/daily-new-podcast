"""Spotify podcast RSS feed and artwork validator."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from email.utils import parsedate_to_datetime
from pathlib import Path

import httpx
from PIL import Image

_ITUNES_NS = "http://www.itunes.com/dtds/podcast-1.0.dtd"
_PLACEHOLDER_EMAILS = {"", "user@example.com", "test@example.com", "changeme@example.com"}


@dataclass
class FeedValidationResult:
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return len(self.errors) == 0


def validate_artwork_file(path: Path) -> tuple[list[str], list[str]]:
    """Validate square 1:1 JPEG/PNG podcast artwork."""
    errors: list[str] = []
    warnings: list[str] = []
    if not path.is_file():
        errors.append(f"Artwork file not found: {path}")
        return errors, warnings

    try:
        with Image.open(path) as img:
            fmt = (img.format or "").upper()
            if fmt not in {"JPEG", "PNG"}:
                errors.append(f"Artwork format must be JPEG or PNG, got '{fmt}'")
            w, h = img.size
            if w != h:
                errors.append(f"Artwork must be 1:1 square, got {w}x{h}")
            if w < 1400 or h < 1400:
                warnings.append(f"Artwork is {w}x{h}; Spotify recommends at least 1400x1400")
    except Exception as exc:
        errors.append(f"Failed to read artwork {path}: {exc}")
    return errors, warnings


def validate_rss_feed_xml(
    xml_bytes: bytes,
    *,
    feed_url: str = "",
    artwork_path: Path | None = None,
    check_urls: bool = False,
    timeout_seconds: float = 10.0,
) -> FeedValidationResult:
    """Run all Spotify podcast RSS ingestion checks."""
    res = FeedValidationResult()

    if feed_url and not feed_url.startswith("https://"):
        res.errors.append(f"Feed URL must use HTTPS: {feed_url}")

    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError as exc:
        res.errors.append(f"XML is not well-formed: {exc}")
        return res

    if root.tag != "rss" or root.attrib.get("version") != "2.0":
        res.errors.append("Root element must be <rss version=\"2.0\">")

    channel = root.find("channel")
    if channel is None:
        res.errors.append("Missing <channel> element")
        return res

    for tag in ("title", "link", "description", "language"):
        el = channel.find(tag)
        if el is None or not (el.text or "").strip():
            res.errors.append(f"Missing required channel <{tag}>")

    author = channel.find(f"{{{_ITUNES_NS}}}author")
    if author is None or not (author.text or "").strip():
        res.errors.append("Missing <itunes:author>")

    owner_email = channel.find(f"{{{_ITUNES_NS}}}owner/{{{_ITUNES_NS}}}email")
    email_val = (owner_email.text or "").strip() if owner_email is not None else ""
    if email_val.lower() in _PLACEHOLDER_EMAILS or "@" not in email_val:
        res.errors.append("Missing or placeholder <itunes:owner><itunes:email> (required by Spotify)")

    image_el = channel.find(f"{{{_ITUNES_NS}}}image")
    art_href = image_el.attrib.get("href", "").strip() if image_el is not None else ""
    if not art_href.startswith("https://"):
        res.errors.append(f"<itunes:image href=\"...\"> must be a public HTTPS URL, got '{art_href}'")

    block_el = channel.find(f"{{{_ITUNES_NS}}}block")
    if block_el is not None and (block_el.text or "").strip().lower() == "yes":
        res.errors.append("<itunes:block>yes</itunes:block> blocks Spotify distribution")

    if artwork_path is not None:
        a_err, a_warn = validate_artwork_file(artwork_path)
        res.errors.extend(a_err)
        res.warnings.extend(a_warn)

    items = channel.findall("item")
    if not items:
        res.errors.append("Feed must contain at least one <item> episode")
        return res

    seen_guids: set[str] = set()
    seen_urls: set[str] = set()
    for idx, item in enumerate(items, start=1):
        title = (item.findtext("title") or "").strip()
        if not title:
            res.errors.append(f"Episode #{idx} missing <title>")

        guid = (item.findtext("guid") or "").strip()
        if not guid:
            res.errors.append(f"Episode #{idx} missing <guid>")
        elif guid in seen_guids:
            res.errors.append(f"Duplicate episode GUID: {guid}")
        seen_guids.add(guid)

        pub_raw = (item.findtext("pubDate") or "").strip()
        if not pub_raw:
            res.errors.append(f"Episode #{idx} missing <pubDate>")
        else:
            try:
                parsedate_to_datetime(pub_raw)
            except Exception:
                res.errors.append(f"Episode #{idx} has invalid RFC 2822 <pubDate>: {pub_raw}")

        enc = item.find("enclosure")
        if enc is None:
            res.errors.append(f"Episode #{idx} missing <enclosure>")
            continue
        url = enc.attrib.get("url", "").strip()
        length = enc.attrib.get("length", "").strip()
        mime = enc.attrib.get("type", "").strip()
        if not url.startswith("https://"):
            res.errors.append(f"Episode #{idx} enclosure URL must be HTTPS: {url}")
        if url in seen_urls:
            res.errors.append(f"Duplicate episode enclosure URL: {url}")
        seen_urls.add(url)
        if not length.isdigit() or int(length) <= 0:
            res.errors.append(f"Episode #{idx} enclosure length must be > 0 bytes, got '{length}'")
        if mime != "audio/mpeg":
            res.errors.append(f"Episode #{idx} enclosure type must be 'audio/mpeg', got '{mime}'")

        if check_urls and url.startswith("https://"):
            try:
                resp = httpx.head(url, follow_redirects=True, timeout=timeout_seconds)
                if resp.status_code != 200:
                    res.errors.append(f"Episode #{idx} audio URL returned HTTP {resp.status_code}: {url}")
            except httpx.HTTPError as exc:
                res.errors.append(f"Episode #{idx} audio URL unreachable ({exc}): {url}")

    return res
