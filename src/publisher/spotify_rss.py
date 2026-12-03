"""Spotify-compliant RSS 2.0 + iTunes XML feed builder & validation."""

from __future__ import annotations

import logging
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import format_datetime
from pathlib import Path

from mutagen.mp3 import MP3

from ..shows import ShowDefinition

logger = logging.getLogger(__name__)

_ITUNES_NS = "http://www.itunes.com/dtds/podcast-1.0.dtd"
_PODCAST_NS = "https://podcastindex.org/namespace/1.0"
ET.register_namespace("itunes", _ITUNES_NS)
ET.register_namespace("podcast", _PODCAST_NS)


@dataclass(frozen=True)
class RssEpisodeInput:
    """Normalized episode data for RSS feed generation."""

    guid: str
    title: str
    description: str
    pub_date: datetime
    media_url: str
    size_bytes: int
    duration_seconds: int = 0
    explicit: bool = False
    episode_type: str = "full"
    transcript_url: str = ""


def get_mp3_duration_seconds(path: Path) -> int:
    """Return MP3 duration in whole seconds using mutagen, or 0 on error."""
    try:
        audio = MP3(str(path))
        return max(0, int(round(audio.info.length)))
    except Exception:
        return 0


def format_itunes_duration(seconds: int) -> str:
    """Format duration in seconds as HH:MM:SS or MM:SS."""
    if seconds <= 0:
        return "00:00"
    hrs, rem = divmod(seconds, 3600)
    mins, secs = divmod(rem, 60)
    if hrs > 0:
        return f"{hrs:02d}:{mins:02d}:{secs:02d}"
    return f"{mins:02d}:{secs:02d}"


def build_spotify_rss_xml(
    show: ShowDefinition,
    episodes: list[RssEpisodeInput],
    *,
    feed_base_url: str,
    artwork_url: str = "",
) -> bytes:
    """Build a Spotify-compliant RSS 2.0 + iTunes podcast feed."""
    rss = ET.Element("rss", {"version": "2.0"})
    channel = ET.SubElement(rss, "channel")

    base = feed_base_url.rstrip("/")
    channel_link = base or f"https://archive.org/details/{show.archive_identifier}"
    art_filename = Path(show.artwork_path).name if show.artwork_path else "cover.jpg"
    art = artwork_url or (f"{base}/podcasts/{show.id}/artwork/{art_filename}" if base else "")

    ET.SubElement(channel, "title").text = show.title
    ET.SubElement(channel, "link").text = channel_link
    ET.SubElement(channel, "description").text = show.description or show.title
    ET.SubElement(channel, "language").text = show.language or "en"
    ET.SubElement(channel, f"{{{_ITUNES_NS}}}author").text = show.author

    owner = ET.SubElement(channel, f"{{{_ITUNES_NS}}}owner")
    ET.SubElement(owner, f"{{{_ITUNES_NS}}}name").text = show.author
    ET.SubElement(owner, f"{{{_ITUNES_NS}}}email").text = show.owner_email or ""

    if art:
        ET.SubElement(channel, f"{{{_ITUNES_NS}}}image", {"href": art})

    ET.SubElement(channel, f"{{{_ITUNES_NS}}}category", {"text": show.category or "News"})
    ET.SubElement(channel, f"{{{_ITUNES_NS}}}explicit").text = "true" if show.explicit else "false"
    ET.SubElement(channel, f"{{{_ITUNES_NS}}}type").text = show.itunes_type or "episodic"

    sorted_eps = sorted(episodes, key=lambda e: e.pub_date, reverse=True)
    for ep in sorted_eps:
        item = ET.SubElement(channel, "item")
        ET.SubElement(item, "title").text = ep.title
        ET.SubElement(item, "description").text = ep.description or ep.title
        dt = ep.pub_date if ep.pub_date.tzinfo else ep.pub_date.replace(tzinfo=timezone.utc)
        ET.SubElement(item, "pubDate").text = format_datetime(dt)
        ET.SubElement(item, "guid", {"isPermaLink": "false"}).text = ep.guid
        ET.SubElement(
            item,
            "enclosure",
            {
                "url": ep.media_url,
                "length": str(max(0, ep.size_bytes)),
                "type": "audio/mpeg",
            },
        )
        ET.SubElement(item, f"{{{_ITUNES_NS}}}duration").text = format_itunes_duration(ep.duration_seconds)
        ET.SubElement(item, f"{{{_ITUNES_NS}}}explicit").text = "true" if ep.explicit else "false"
        ET.SubElement(item, f"{{{_ITUNES_NS}}}episodeType").text = ep.episode_type or "full"
        if ep.transcript_url:
            ET.SubElement(
                item,
                f"{{{_PODCAST_NS}}}transcript",
                {
                    "url": ep.transcript_url,
                    "type": "text/vtt",
                    "language": show.language or "en",
                },
            )

    return ET.tostring(rss, encoding="utf-8", xml_declaration=True)
