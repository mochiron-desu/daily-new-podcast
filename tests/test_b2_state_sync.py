from __future__ import annotations

import asyncio
import hashlib
from pathlib import Path

import httpx

from src.config import BackblazeConfig
from src.memory.b2_sync import download_state_db, upload_state_db
from src.memory.db import StateDB


def test_b2_config_enabled_flag() -> None:
    assert not BackblazeConfig().enabled
    assert BackblazeConfig(key_id="k", application_key="s", bucket_name="b").enabled
    assert not BackblazeConfig(
        key_id="k", application_key="s", bucket_name="b", state_sync_enabled=False
    ).enabled


def test_b2_upload_and_download_roundtrip(tmp_path: Path) -> None:
    stored_files: dict[str, bytes] = {}
    cfg = BackblazeConfig(
        key_id="key123",
        application_key="appsecret",
        bucket_name="hollow-state-bucket",
        bucket_id="bucket-001",
    )

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.endswith("/b2api/v3/b2_authorize_account"):
            return httpx.Response(
                200,
                json={
                    "accountId": "acc-1",
                    "authorizationToken": "auth-tok",
                    "apiInfo": {
                        "storageApi": {
                            "apiUrl": "https://api005.backblazeb2.com",
                            "downloadUrl": "https://f005.backblazeb2.com",
                            "allowed": {"bucketId": "bucket-001"},
                        }
                    },
                },
            )
        if url.endswith("/b2api/v3/b2_get_upload_url"):
            return httpx.Response(
                200,
                json={
                    "uploadUrl": "https://pod-upload.backblazeb2.com/b2api/v3/b2_upload_file/bucket-001",
                    "authorizationToken": "up-tok",
                },
            )
        if "/b2_upload_file/" in url:
            name = request.headers["X-Bz-File-Name"]
            sha1 = request.headers["X-Bz-Content-Sha1"]
            assert sha1 == hashlib.sha1(request.content).hexdigest()
            stored_files[name] = request.content
            return httpx.Response(200, json={"fileName": name, "contentLength": len(request.content)})
        if "/file/hollow-state-bucket/" in url:
            key = url.split("/file/hollow-state-bucket/", 1)[1]
            if key not in stored_files:
                return httpx.Response(404, json={"code": "not_found"})
            return httpx.Response(200, content=stored_files[key])
        return httpx.Response(400, json={"error": f"unexpected url {url}"})

    transport = httpx.MockTransport(handler)
    src_db_path = tmp_path / "src_state.sqlite"
    db = StateDB(src_db_path)
    from datetime import date
    db.record_topic_aired("dyatlov-pass", "historical_mysteries", "Dyatlov Pass", date(2026, 12, 18), "")

    # 1. Download before upload -> 404 -> returns False
    dst_db_path = tmp_path / "dst_state.sqlite"
    found = asyncio.run(download_state_db(cfg, "the_hollow_hours", dst_db_path, transport=transport))
    assert not found

    # 2. Upload -> stores in B2 with valid SHA1
    uploaded = asyncio.run(upload_state_db(cfg, "the_hollow_hours", src_db_path, transport=transport))
    assert uploaded
    assert "the_hollow_hours/state.sqlite" in stored_files

    # 3. Download after upload -> restores SQLite with aired topic intact
    restored = asyncio.run(download_state_db(cfg, "the_hollow_hours", dst_db_path, transport=transport))
    assert restored
    restored_db = StateDB(dst_db_path)
    assert "dyatlov-pass" in restored_db.get_all_aired_topic_ids()
    assert restored_db.get_last_aired_topic_category() == "historical_mysteries"
