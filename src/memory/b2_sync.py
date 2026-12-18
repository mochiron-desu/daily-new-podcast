"""Backblaze B2 state.sqlite sync for ephemeral container persistence across all shows."""

from __future__ import annotations

import base64
import hashlib
import logging
import sqlite3
from dataclasses import dataclass
from pathlib import Path

import httpx

from ..config import BackblazeConfig
from ..utils import atomic_write_bytes, ensure_dir

logger = logging.getLogger(__name__)

_B2_AUTH_URL = "https://api.backblazeb2.com/b2api/v3/b2_authorize_account"


@dataclass(frozen=True)
class _B2Session:
    api_url: str
    download_url: str
    auth_token: str
    account_id: str
    bucket_id: str


def _remote_state_key(show_id: str) -> str:
    clean_id = show_id.strip().replace(" ", "_") or "daily_news"
    return f"{clean_id}/state.sqlite"


async def _authorize(client: httpx.AsyncClient, cfg: BackblazeConfig) -> _B2Session:
    creds = base64.b64encode(f"{cfg.key_id}:{cfg.application_key}".encode("utf-8")).decode("ascii")
    resp = await client.get(
        _B2_AUTH_URL,
        headers={"Authorization": f"Basic {creds}"},
    )
    resp.raise_for_status()
    data = resp.json()

    api_info = data.get("apiInfo", {}).get("storageApi", {})
    api_url = str(api_info.get("apiUrl") or data.get("apiUrl") or "").rstrip("/")
    download_url = str(api_info.get("downloadUrl") or data.get("downloadUrl") or "").rstrip("/")
    auth_token = str(data.get("authorizationToken") or "")
    account_id = str(data.get("accountId") or "")

    allowed = api_info.get("allowed") or data.get("allowed") or {}
    bucket_id = cfg.bucket_id.strip() or str(api_info.get("bucketId") or allowed.get("bucketId") or "")
    if not bucket_id and cfg.bucket_name:
        list_resp = await client.post(
            f"{api_url}/b2api/v3/b2_list_buckets",
            headers={"Authorization": auth_token},
            json={"accountId": account_id, "bucketName": cfg.bucket_name},
        )
        list_resp.raise_for_status()
        buckets = list_resp.json().get("buckets", [])
        if buckets:
            bucket_id = str(buckets[0].get("bucketId") or "")

    if not api_url or not download_url or not auth_token or not bucket_id:
        raise RuntimeError("Backblaze B2 authorization succeeded but bucket_id/apiUrl could not be resolved.")

    return _B2Session(
        api_url=api_url,
        download_url=download_url,
        auth_token=auth_token,
        account_id=account_id,
        bucket_id=bucket_id,
    )


async def download_state_db(
    cfg: BackblazeConfig,
    show_id: str,
    local_db_path: Path,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
) -> bool:
    """Download <show_id>/state.sqlite from Backblaze B2 if present. Returns True if downloaded."""
    if not cfg.enabled:
        return False

    remote_key = _remote_state_key(show_id)
    async with httpx.AsyncClient(timeout=30.0, transport=transport) as client:
        session = await _authorize(client, cfg)
        file_url = f"{session.download_url}/file/{cfg.bucket_name}/{remote_key}"
        resp = await client.get(
            file_url,
            headers={"Authorization": session.auth_token},
        )
        if resp.status_code == 404:
            logger.info("No remote B2 state found at %s (starting fresh).", remote_key)
            return False
        resp.raise_for_status()

        ensure_dir(local_db_path.parent)
        atomic_write_bytes(local_db_path, resp.content)
        logger.info("Synced state.sqlite down from B2 (%s, %d bytes).", remote_key, len(resp.content))
        return True


def _checkpoint_sqlite(db_path: Path) -> None:
    if not db_path.is_file():
        return
    conn = sqlite3.connect(str(db_path), timeout=30.0)
    try:
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
        conn.commit()
    finally:
        conn.close()


async def upload_state_db(
    cfg: BackblazeConfig,
    show_id: str,
    local_db_path: Path,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
) -> bool:
    """Checkpoint and upload local_db_path to <show_id>/state.sqlite in Backblaze B2."""
    if not cfg.enabled or not local_db_path.is_file():
        return False

    _checkpoint_sqlite(local_db_path)
    payload = local_db_path.read_bytes()
    sha1_hex = hashlib.sha1(payload).hexdigest()
    remote_key = _remote_state_key(show_id)

    async with httpx.AsyncClient(timeout=60.0, transport=transport) as client:
        session = await _authorize(client, cfg)
        up_resp = await client.post(
            f"{session.api_url}/b2api/v3/b2_get_upload_url",
            headers={"Authorization": session.auth_token},
            json={"bucketId": session.bucket_id},
        )
        up_resp.raise_for_status()
        up_data = up_resp.json()
        upload_url = str(up_data["uploadUrl"])
        upload_token = str(up_data["authorizationToken"])

        put_resp = await client.post(
            upload_url,
            headers={
                "Authorization": upload_token,
                "X-Bz-File-Name": remote_key,
                "Content-Type": "application/x-sqlite3",
                "X-Bz-Content-Sha1": sha1_hex,
            },
            content=payload,
        )
        put_resp.raise_for_status()
        logger.info("Synced state.sqlite up to B2 (%s, %d bytes).", remote_key, len(payload))
        return True
