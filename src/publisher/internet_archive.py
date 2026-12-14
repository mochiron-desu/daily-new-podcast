"""Internet Archive (archive.org) S3-compatible podcast audio publisher."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import random
import urllib.parse
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

import httpx
import internetarchive as ia

from ..config import InternetArchiveConfig
from .base import PublishedEpisode, PublisherBackend, PublisherError

logger = logging.getLogger(__name__)


class ThrottlingError(PublisherError):
    """Raised when Internet Archive repeatedly throttles requests (503 SlowDown / 429)."""


def _extract_retry_after(exc: Exception) -> float | None:
    resp = getattr(exc, "response", None)
    headers = getattr(resp, "headers", None)
    if not headers:
        return None
    raw = headers.get("Retry-After") or headers.get("retry-after")
    if not raw:
        return None
    try:
        return max(0.0, float(raw))
    except ValueError:
        return None


def _is_throttling_error(exc: Exception) -> bool:
    resp = getattr(exc, "response", None)
    status = getattr(resp, "status_code", None)
    if status in {429, 503}:
        return True
    msg = str(exc).lower()
    return "503" in msg or "slowdown" in msg or "429" in msg or "too many requests" in msg


def get_ia_upload_delay_seconds() -> float:
    """Return configured delay between IA uploads (default 60s)."""
    raw = os.getenv("IA_UPLOAD_DELAY_SECONDS", "60").strip()
    try:
        return max(0.0, float(raw))
    except ValueError:
        return 60.0


@dataclass(frozen=True)
class IAVerifiedAsset:
    """Verified uploaded asset on Internet Archive."""

    identifier: str
    filename: str
    direct_url: str
    size_bytes: int
    md5: str = ""


def _compute_md5(path: Path) -> str:
    h = hashlib.md5()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def build_ia_direct_url(identifier: str, filename: str) -> str:
    """Return the direct HTTPS download URL for an Archive.org file."""
    safe_id = urllib.parse.quote(identifier, safe="")
    safe_name = urllib.parse.quote(filename, safe="")
    return f"https://archive.org/download/{safe_id}/{safe_name}"


class InternetArchivePublisher(PublisherBackend):
    """Idempotent Internet Archive uploader using IA-S3 credentials."""

    def __init__(
        self,
        cfg: InternetArchiveConfig,
        *,
        show_title: str = "",
        author: str = "",
        timeout_seconds: float = 60.0,
        max_retries: int = 4,
        base_backoff_seconds: float = 2.0,
    ) -> None:
        self.cfg = cfg
        self.show_title = show_title
        self.author = author
        self.timeout_seconds = timeout_seconds
        self.max_retries = max_retries
        self.base_backoff_seconds = base_backoff_seconds

    def _require_credentials(self) -> tuple[str, str]:
        if not self.cfg.access_key_id or not self.cfg.secret_access_key:
            raise PublisherError(
                "Internet Archive credentials missing. Set IA_ACCESS_KEY_ID and IA_SECRET_ACCESS_KEY."
            )
        if not self.cfg.identifier:
            raise PublisherError(
                "Internet Archive item identifier is missing for this show."
            )
        return self.cfg.access_key_id, self.cfg.secret_access_key

    def _get_session(self) -> Any:
        access_key, secret_key = self._require_credentials()
        return ia.get_session(
            config={
                "s3": {
                    "access": access_key,
                    "secret": secret_key,
                }
            }
        )

    def _get_item(self) -> Any:
        session = self._get_session()
        return session.get_item(self.cfg.identifier)

    async def _run_with_retries(self, label: str, fn: Any, *args: Any, **kwargs: Any) -> Any:
        last_exc: Exception | None = None
        throttle_hits = 0
        for attempt in range(1, self.max_retries + 1):
            try:
                return await asyncio.to_thread(fn, *args, **kwargs)
            except Exception as exc:
                last_exc = exc
                throttled = _is_throttling_error(exc)
                if throttled:
                    throttle_hits += 1
                if attempt >= self.max_retries:
                    break
                backoff = self.base_backoff_seconds * (2 ** (attempt - 1))
                jitter = random.uniform(0.0, backoff * 0.5)
                delay = backoff + jitter
                retry_after = _extract_retry_after(exc)
                if retry_after is not None:
                    delay = max(delay, retry_after)
                logger.warning(
                    "IA %s failed (attempt %d/%d, throttled=%s): %s. Retrying in %.1fs...",
                    label,
                    attempt,
                    self.max_retries,
                    throttled,
                    exc,
                    delay,
                )
                await asyncio.sleep(delay)
        if throttle_hits > 0:
            raise ThrottlingError(
                f"Internet Archive {label} throttled repeatedly ({throttle_hits}x): {last_exc}"
            )
        raise PublisherError(f"Internet Archive {label} failed after {self.max_retries} attempts: {last_exc}")

    async def check_credentials(self) -> tuple[bool, str]:
        try:
            self._require_credentials()
        except PublisherError as exc:
            return False, str(exc)

        try:
            item = await self._run_with_retries("item_lookup", self._get_item)
            exists = bool(getattr(item, "exists", False))
            state = "existing item" if exists else "new item (will be created on first upload)"
            return True, f"Internet Archive ready (identifier={self.cfg.identifier}, {state})"
        except Exception as exc:
            return False, f"Internet Archive check failed: {exc}"

    def _find_existing_file(self, item: Any, expected_filename: str, episode_date: date | None = None) -> dict[str, Any] | None:
        files = getattr(item, "files", None) or []
        date_token = episode_date.isoformat() if episode_date else ""
        for f in files:
            name = str(f.get("name", ""))
            if name == expected_filename:
                return f
            if date_token and name.endswith(".mp3") and date_token in name:
                return f
        return None

    async def has_episode_for_date(
        self,
        episode_date: date,
        expected_title: str,
    ) -> PublishedEpisode | None:
        self._require_credentials()
        item = await self._run_with_retries("item_lookup", self._get_item)
        if not getattr(item, "exists", False):
            return None

        expected_filename = f"{episode_date.isoformat()}.mp3"
        match = self._find_existing_file(item, expected_filename, episode_date)
        if not match:
            return None

        filename = str(match["name"])
        direct_url = build_ia_direct_url(self.cfg.identifier, filename)
        return PublishedEpisode(
            remote_id=f"{self.cfg.identifier}/{filename}",
            title=expected_title,
            media_url=direct_url,
            permalink_url=f"https://archive.org/details/{self.cfg.identifier}",
        )

    async def verify_direct_url(
        self,
        url: str,
        expected_size: int | None = None,
        initial_delay_seconds: float | None = None,
    ) -> bool:
        """Verify that the direct IA download URL resolves without auth."""
        delay_before_first = (
            min(5.0, self.base_backoff_seconds * 2.5)
            if initial_delay_seconds is None
            else max(0.0, initial_delay_seconds)
        )
        if delay_before_first > 0:
            await asyncio.sleep(delay_before_first)

        last_reason = "unknown"
        async with httpx.AsyncClient(
            timeout=self.timeout_seconds,
            follow_redirects=True,
        ) as client:
            for attempt in range(1, self.max_retries + 1):
                try:
                    resp = await client.head(url)
                    if resp.status_code == 200:
                        if expected_size is not None:
                            cl = resp.headers.get("content-length")
                            if cl and cl.isdigit() and int(cl) != expected_size:
                                logger.warning(
                                    "IA URL %s content-length=%s != expected=%s",
                                    url,
                                    cl,
                                    expected_size,
                                )
                        return True
                    last_reason = f"HTTP {resp.status_code}"
                    if resp.status_code in {404, 429, 500, 502, 503, 504} and attempt < self.max_retries:
                        await asyncio.sleep(self.base_backoff_seconds * (2 ** (attempt - 1)))
                        continue
                    logger.info("IA HEAD verification for %s ended with %s", url, last_reason)
                    return False
                except httpx.HTTPError as exc:
                    last_reason = f"{type(exc).__name__}: {exc}"
                    if attempt >= self.max_retries:
                        logger.info("IA HEAD verification for %s failed: %s", url, last_reason)
                        return False
                    await asyncio.sleep(self.base_backoff_seconds * (2 ** (attempt - 1)))
        logger.info("IA HEAD verification for %s exhausted retries (%s)", url, last_reason)
        return False

    async def publish(
        self,
        *,
        audio_path: Path,
        title: str,
        description: str,
        episode_date: date,
        remote_filename: str | None = None,
    ) -> PublishedEpisode:
        if not audio_path.is_file():
            raise PublisherError(f"Audio file missing: {audio_path}")

        self._require_credentials()
        target_name = remote_filename or audio_path.name
        local_size = audio_path.stat().st_size
        local_md5 = await asyncio.to_thread(_compute_md5, audio_path)

        item = await self._run_with_retries("item_lookup", self._get_item)
        existing = self._find_existing_file(item, target_name, episode_date)
        if existing:
            existing_size = int(existing.get("size") or 0)
            existing_md5 = str(existing.get("md5") or "")
            if (existing_md5 and existing_md5 == local_md5) or (
                not existing_md5 and existing_size == local_size
            ):
                direct_url = build_ia_direct_url(self.cfg.identifier, str(existing["name"]))
                logger.info(
                    "Reusing existing Internet Archive upload %s (size=%d)",
                    direct_url,
                    local_size,
                )
                return PublishedEpisode(
                    remote_id=f"{self.cfg.identifier}/{existing['name']}",
                    title=title,
                    media_url=direct_url,
                    permalink_url=f"https://archive.org/details/{self.cfg.identifier}",
                )

        metadata = {
            "mediatype": self.cfg.mediatype,
            "collection": self.cfg.collection,
            "title": self.show_title or self.cfg.identifier,
            "creator": self.author or "Podcast",
            "description": description[:2000] if description else title,
            "date": episode_date.isoformat(),
            "subject": ["podcast", self.cfg.identifier],
        }

        def _do_upload() -> Any:
            return item.upload(
                {target_name: str(audio_path)},
                metadata=metadata,
                retries=3,
                retries_sleep=5,
                verify=True,
                checksum=True,
                queue_derive=False,
            )

        await self._run_with_retries("upload", _do_upload)

        direct_url = build_ia_direct_url(self.cfg.identifier, target_name)
        verified = await self.verify_direct_url(direct_url, expected_size=local_size)
        if not verified:
            logger.warning(
                "IA upload succeeded for %s, but HEAD verification did not return 200 yet (IA propagation delay is possible).",
                direct_url,
            )

        return PublishedEpisode(
            remote_id=f"{self.cfg.identifier}/{target_name}",
            title=title,
            media_url=direct_url,
            permalink_url=f"https://archive.org/details/{self.cfg.identifier}",
        )
