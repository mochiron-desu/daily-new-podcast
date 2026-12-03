"""GitHub Pages RSS feed & artwork publisher (never commits MP3 audio files)."""

from __future__ import annotations

import base64
import json
import logging
import os
import shutil
import subprocess
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

import feedparser
import httpx

from ..shows import ShowDefinition, load_shows_registry, resolve_show_paths
from ..utils import atomic_write_bytes, atomic_write_text, ensure_dir
from .feed_validator import validate_rss_feed_xml
from .spotify_rss import RssEpisodeInput, build_spotify_rss_xml, get_mp3_duration_seconds

logger = logging.getLogger(__name__)


def stage_show_for_github_pages(
    base_dir: Path,
    show: ShowDefinition,
    feed_xml_bytes: bytes,
    *,
    docs_dir_name: str = "docs",
) -> Path:
    """Write show RSS feed and artwork into docs/podcasts/ for GitHub Pages."""
    docs_podcasts = base_dir / docs_dir_name / "podcasts"
    ensure_dir(docs_podcasts)

    target_feed = docs_podcasts / show.feed_filename
    atomic_write_bytes(target_feed, feed_xml_bytes)

    # Also keep show-wise local copy in podcasts/<show_id>/feed.xml
    show_paths = resolve_show_paths(base_dir, show.id, create=True)
    atomic_write_bytes(show_paths.feed_xml_path, feed_xml_bytes)

    if show.artwork_path:
        src_art = base_dir / show.artwork_path
        if src_art.is_file():
            art_dir = docs_podcasts / show.id / "artwork"
            ensure_dir(art_dir)
            shutil.copy2(src_art, art_dir / src_art.name)
            shutil.copy2(src_art, show_paths.artwork_dir / src_art.name)

    return target_feed


def _github_api_config() -> tuple[str, str, str] | None:
    """Return (token, repo, branch) for GitHub Contents API if a token is configured."""
    token = (os.getenv("GITHUB_TOKEN") or os.getenv("GH_TOKEN") or "").strip()
    if not token:
        return None
    repo = os.getenv("GITHUB_PAGES_REPO", "mochiron-desu/daily-new-podcast").strip()
    branch = os.getenv("GITHUB_PAGES_BRANCH", "master").strip()
    return token, repo, branch


def _fetch_remote_feed_bytes(repo: str, branch: str, repo_path: str, token: str) -> tuple[bytes | None, str | None]:
    """Fetch current file bytes and blob SHA from GitHub Contents API."""
    url = f"https://api.github.com/repos/{repo}/contents/{repo_path}"
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    resp = httpx.get(url, headers=headers, params={"ref": branch}, timeout=20.0)
    if resp.status_code == 404:
        return None, None
    resp.raise_for_status()
    data = resp.json()
    content_b64 = data.get("content", "")
    raw = base64.b64decode(content_b64) if content_b64 else None
    return raw, data.get("sha")


def _push_file_via_github_api(
    *,
    repo: str,
    branch: str,
    repo_path: str,
    content_bytes: bytes,
    commit_message: str,
    token: str,
) -> bool:
    """Create or update a file on GitHub via the Contents API (no local .git required)."""
    existing_bytes, sha = _fetch_remote_feed_bytes(repo, branch, repo_path, token)
    if existing_bytes == content_bytes:
        logger.info("No remote RSS changes to push for %s.", repo_path)
        return False

    url = f"https://api.github.com/repos/{repo}/contents/{repo_path}"
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    payload: dict[str, str] = {
        "message": commit_message,
        "content": base64.b64encode(content_bytes).decode("ascii"),
        "branch": branch,
    }
    if sha:
        payload["sha"] = sha

    resp = httpx.put(url, headers=headers, json=payload, timeout=30.0)
    resp.raise_for_status()
    logger.info("Pushed %s to GitHub (%s@%s) via Contents API.", repo_path, repo, branch)
    return True


def _push_files_via_github_api_commit(
    *,
    repo: str,
    branch: str,
    files: dict[str, bytes],
    commit_message: str,
    token: str,
) -> bool:
    """Create a single atomic commit updating multiple files via the GitHub Git Data API."""
    if not files:
        return False

    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    base_url = f"https://api.github.com/repos/{repo}"

    ref_resp = httpx.get(f"{base_url}/git/ref/heads/{branch}", headers=headers, timeout=20.0)
    ref_resp.raise_for_status()
    head_sha = ref_resp.json()["object"]["sha"]

    commit_resp = httpx.get(f"{base_url}/git/commits/{head_sha}", headers=headers, timeout=20.0)
    commit_resp.raise_for_status()
    base_tree_sha = commit_resp.json()["tree"]["sha"]

    tree_entries: list[dict[str, str]] = []
    for repo_path, content_bytes in files.items():
        blob_resp = httpx.post(
            f"{base_url}/git/blobs",
            headers=headers,
            json={
                "content": base64.b64encode(content_bytes).decode("ascii"),
                "encoding": "base64",
            },
            timeout=30.0,
        )
        blob_resp.raise_for_status()
        tree_entries.append(
            {
                "path": repo_path,
                "mode": "100644",
                "type": "blob",
                "sha": blob_resp.json()["sha"],
            }
        )

    tree_resp = httpx.post(
        f"{base_url}/git/trees",
        headers=headers,
        json={"base_tree": base_tree_sha, "tree": tree_entries},
        timeout=20.0,
    )
    tree_resp.raise_for_status()
    new_tree_sha = tree_resp.json()["sha"]

    if new_tree_sha == base_tree_sha:
        logger.info("No remote changes to commit for %s@%s.", repo, branch)
        return False

    new_commit_resp = httpx.post(
        f"{base_url}/git/commits",
        headers=headers,
        json={
            "message": commit_message,
            "tree": new_tree_sha,
            "parents": [head_sha],
        },
        timeout=20.0,
    )
    new_commit_resp.raise_for_status()
    new_commit_sha = new_commit_resp.json()["sha"]

    patch_resp = httpx.patch(
        f"{base_url}/git/refs/heads/{branch}",
        headers=headers,
        json={"sha": new_commit_sha},
        timeout=20.0,
    )
    patch_resp.raise_for_status()
    logger.info(
        "Pushed %d files in a single commit (%s) to %s@%s via Git Data API.",
        len(files),
        new_commit_sha[:7],
        repo,
        branch,
    )
    return True


def push_staged_github_pages_bundle(
    base_dir: Path,
    file_paths: list[Path],
    *,
    commit_message: str,
) -> bool:
    """Commit and push multiple staged docs/ files in a single commit."""
    if os.getenv("GITHUB_PAGES_AUTO_PUSH", "false").lower() not in {"1", "true", "yes"}:
        logger.info("GITHUB_PAGES_AUTO_PUSH is disabled; skipping push for %d staged files.", len(file_paths))
        return False

    existing = [p for p in file_paths if p and p.is_file()]
    if not existing:
        return False

    gh_cfg = _github_api_config()
    if gh_cfg is not None:
        token, repo, branch = gh_cfg
        files_map: dict[str, bytes] = {}
        for path in existing:
            rel_path = path.resolve().relative_to(base_dir.resolve()).as_posix()
            files_map[rel_path] = path.read_bytes()
        return _push_files_via_github_api_commit(
            repo=repo,
            branch=branch,
            files=files_map,
            commit_message=commit_message,
            token=token,
        )

    if not (base_dir / ".git").exists():
        logger.warning("No .git directory and no GITHUB_TOKEN configured; cannot auto-push bundle.")
        return False

    rel_paths = [p.resolve().relative_to(base_dir.resolve()).as_posix() for p in existing]
    subprocess.run(["git", "add", *rel_paths], cwd=str(base_dir), check=True)
    diff = subprocess.run(["git", "diff", "--cached", "--quiet"], cwd=str(base_dir))
    if diff.returncode == 0:
        logger.info("No staged GitHub Pages changes to commit.")
        return False

    subprocess.run(["git", "commit", "-m", commit_message], cwd=str(base_dir), check=True)
    subprocess.run(["git", "push"], cwd=str(base_dir), check=True)
    logger.info("Pushed %d staged GitHub Pages files in a single commit.", len(rel_paths))
    return True


def push_github_pages(
    base_dir: Path,
    show: ShowDefinition,
    *,
    docs_dir_name: str = "docs",
    commit_message: str | None = None,
) -> bool:
    """Commit and push only RSS feeds and artwork in docs/podcasts/ when enabled."""
    if os.getenv("GITHUB_PAGES_AUTO_PUSH", "false").lower() not in {"1", "true", "yes"}:
        logger.info("GITHUB_PAGES_AUTO_PUSH is disabled; staged feed at %s/podcasts/%s", docs_dir_name, show.feed_filename)
        return False

    docs_podcasts = f"{docs_dir_name}/podcasts"
    msg = commit_message or f"chore(rss): update {show.id} podcast feed"

    gh_cfg = _github_api_config()
    if gh_cfg is not None:
        token, repo, branch = gh_cfg
        target_feed = base_dir / docs_podcasts / show.feed_filename
        if not target_feed.is_file():
            logger.warning("Staged feed missing at %s; cannot push.", target_feed)
            return False
        return _push_file_via_github_api(
            repo=repo,
            branch=branch,
            repo_path=f"{docs_podcasts}/{show.feed_filename}",
            content_bytes=target_feed.read_bytes(),
            commit_message=msg,
            token=token,
        )

    if not (base_dir / ".git").exists():
        logger.warning("No .git directory and no GITHUB_TOKEN configured; cannot auto-push %s.", show.id)
        return False

    subprocess.run(["git", "add", docs_podcasts], cwd=str(base_dir), check=True)
    diff = subprocess.run(["git", "diff", "--cached", "--quiet"], cwd=str(base_dir))
    if diff.returncode == 0:
        logger.info("No RSS changes to push for %s.", show.id)
        return False

    subprocess.run(["git", "commit", "-m", msg], cwd=str(base_dir), check=True)
    subprocess.run(["git", "push"], cwd=str(base_dir), check=True)
    logger.info("Pushed updated RSS feed for %s to GitHub Pages.", show.id)
    return True


def _parse_existing_rss_episodes(feed_path: Path) -> list[RssEpisodeInput]:
    if not feed_path.is_file():
        return []
    transcript_by_guid: dict[str, str] = {}
    try:
        root = ET.fromstring(feed_path.read_bytes())
        for item_el in root.findall("./channel/item"):
            guid_el = item_el.find("guid")
            tr_el = item_el.find("{https://podcastindex.org/namespace/1.0}transcript")
            if guid_el is not None and guid_el.text and tr_el is not None:
                t_url = tr_el.attrib.get("url", "").strip()
                if t_url:
                    transcript_by_guid[guid_el.text.strip()] = t_url
    except Exception:
        pass

    parsed = feedparser.parse(str(feed_path))
    items: list[RssEpisodeInput] = []
    for entry in parsed.entries:
        media_url = ""
        size_bytes = 0
        for link in entry.get("links", []):
            if link.get("rel") == "enclosure" or str(link.get("type", "")).startswith("audio/"):
                media_url = str(link.get("href", ""))
                try:
                    size_bytes = int(link.get("length", 0) or 0)
                except ValueError:
                    size_bytes = 0
                break
        if not media_url:
            continue
        pub_raw = entry.get("published", "")
        try:
            pub_dt = parsedate_to_datetime(pub_raw) if pub_raw else datetime.now(timezone.utc)
        except Exception:
            pub_dt = datetime.now(timezone.utc)
        dur_raw = str(entry.get("itunes_duration", "0"))
        dur_secs = 0
        if ":" in dur_raw:
            parts = [int(p) for p in dur_raw.split(":") if p.isdigit()]
            if len(parts) == 2:
                dur_secs = parts[0] * 60 + parts[1]
            elif len(parts) == 3:
                dur_secs = parts[0] * 3600 + parts[1] * 60 + parts[2]
        elif dur_raw.isdigit():
            dur_secs = int(dur_raw)

        guid_str = str(entry.get("id") or entry.get("guid") or media_url)
        items.append(
            RssEpisodeInput(
                guid=guid_str,
                title=str(entry.get("title", "Untitled")),
                description=str(entry.get("summary", "") or entry.get("title", "")),
                pub_date=pub_dt,
                media_url=media_url,
                size_bytes=size_bytes,
                duration_seconds=dur_secs,
                transcript_url=transcript_by_guid.get(guid_str, ""),
            )
        )
    return items


def _resolve_show_from_registry(base_dir: Path, show_id_hint: str) -> tuple[str, ShowDefinition] | None:
    registry_path = base_dir / "shows.json"
    if not registry_path.is_file():
        return None
    pages_base, shows = load_shows_registry(base_dir, registry_path)
    normalized = show_id_hint.replace("_", "-").strip()
    show = shows.get(show_id_hint) or shows.get(normalized)
    if show is None and normalized in {"daily-news", "daily-news-podcast", "default"}:
        show = shows.get("morning-briefing")
    if show is None:
        return None
    return pages_base, show


def stage_transcript_for_github_pages(
    *,
    base_dir: Path,
    show_id_hint: str,
    episode_date: str,
    vtt_path: Path,
    docs_dir_name: str = "docs",
) -> tuple[Path, str] | None:
    """Copy a WebVTT transcript into docs/transcripts/<show_id>/<date>.vtt and return (staged_path, public_url)."""
    if not vtt_path.is_file():
        return None
    resolved = _resolve_show_from_registry(base_dir, show_id_hint)
    if resolved is None:
        return None
    pages_base, show = resolved

    target_dir = base_dir / docs_dir_name / "transcripts" / show.id
    ensure_dir(target_dir)
    filename = f"{episode_date}.vtt"
    target_vtt = target_dir / filename
    atomic_write_bytes(target_vtt, vtt_path.read_bytes())

    public_url = (
        f"{pages_base.rstrip('/')}/transcripts/{show.id}/{filename}" if pages_base else ""
    )
    return target_vtt, public_url


def merge_and_publish_show_rss(
    *,
    base_dir: Path,
    show_id_hint: str,
    episode_guid: str,
    title: str,
    description: str,
    pub_date: datetime,
    media_url: str,
    audio_path: Path,
    transcript_url: str = "",
    auto_push: bool = True,
) -> Path | None:
    """Merge a newly published episode into the show's RSS feed, validate, stage, and push."""
    resolved = _resolve_show_from_registry(base_dir, show_id_hint)
    if resolved is None:
        logger.warning("Show '%s' not found in shows.json; skipping RSS feed update.", show_id_hint)
        return None
    pages_base, show = resolved

    docs_feed = base_dir / "docs" / "podcasts" / show.feed_filename
    gh_cfg = _github_api_config()
    if gh_cfg is not None:
        try:
            token, repo, branch = gh_cfg
            remote_bytes, _ = _fetch_remote_feed_bytes(
                repo, branch, f"docs/podcasts/{show.feed_filename}", token
            )
            if remote_bytes:
                ensure_dir(docs_feed.parent)
                atomic_write_bytes(docs_feed, remote_bytes)
        except Exception as exc:
            logger.warning("Could not fetch remote RSS feed before merge (%s); using local copy.", exc)

    existing = _parse_existing_rss_episodes(docs_feed)
    by_guid = {ep.guid: ep for ep in existing}

    size_bytes = audio_path.stat().st_size if audio_path.is_file() else 0
    duration_seconds = get_mp3_duration_seconds(audio_path) if audio_path.is_file() else 0
    prior = by_guid.get(episode_guid)
    new_ep = RssEpisodeInput(
        guid=episode_guid,
        title=title,
        description=description,
        pub_date=pub_date,
        media_url=media_url,
        size_bytes=size_bytes,
        duration_seconds=duration_seconds,
        transcript_url=transcript_url or (prior.transcript_url if prior else ""),
    )
    by_guid[new_ep.guid] = new_ep

    xml_bytes = build_spotify_rss_xml(
        show,
        list(by_guid.values()),
        feed_base_url=pages_base,
    )
    validation = validate_rss_feed_xml(xml_bytes)
    if not validation.ok:
        logger.warning("RSS feed validation warnings/errors for %s: %s", show.id, validation.errors)

    staged = stage_show_for_github_pages(base_dir, show, xml_bytes)
    if auto_push:
        push_github_pages(base_dir, show)
    return staged


def publish_dossier_to_github_pages(
    *,
    base_dir: Path,
    show_id_hint: str,
    episode_date: str,
    episode_guid: str,
    title: str,
    dossier_md_path: Path,
    category: str = "",
    transcript_url: str = "",
    docs_dir_name: str = "docs",
    auto_push: bool = True,
) -> Path | None:
    """Stage a show's Markdown dossier and manifest into docs/dossiers/<show_id>/ and push if enabled."""
    if not dossier_md_path.is_file():
        logger.warning("Dossier markdown not found at %s; skipping GitHub Pages blog update.", dossier_md_path)
        return None

    resolved = _resolve_show_from_registry(base_dir, show_id_hint)
    if resolved is None:
        logger.warning("Show '%s' not found in shows.json; skipping dossier publish.", show_id_hint)
        return None
    _, show = resolved

    dossiers_dir = base_dir / docs_dir_name / "dossiers" / show.id
    ensure_dir(dossiers_dir)

    target_md = dossiers_dir / dossier_md_path.name
    md_bytes = dossier_md_path.read_bytes()
    atomic_write_bytes(target_md, md_bytes)

    manifest_path = dossiers_dir / "manifest.json"
    gh_cfg = _github_api_config()
    if gh_cfg is not None:
        try:
            token, repo, branch = gh_cfg
            remote_manifest, _ = _fetch_remote_feed_bytes(
                repo, branch, f"{docs_dir_name}/dossiers/{show.id}/manifest.json", token
            )
            if remote_manifest:
                atomic_write_bytes(manifest_path, remote_manifest)
        except Exception as exc:
            logger.warning("Could not fetch remote dossier manifest (%s); using local copy.", exc)

    entries: list[dict[str, str]] = []
    if manifest_path.is_file():
        try:
            raw = json.loads(manifest_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict) and isinstance(raw.get("episodes"), list):
                entries = [e for e in raw["episodes"] if isinstance(e, dict)]
        except Exception as exc:
            logger.warning("Could not parse existing manifest %s (%s); rebuilding.", manifest_path, exc)

    new_entry: dict[str, str] = {
        "date": episode_date,
        "guid": episode_guid,
        "title": title,
        "file": dossier_md_path.name,
    }
    if category:
        new_entry["category"] = category
    if transcript_url:
        new_entry["transcript_url"] = transcript_url

    by_key = {(str(e.get("date", "")), str(e.get("file", ""))): e for e in entries}
    by_key[(episode_date, dossier_md_path.name)] = new_entry
    sorted_entries = sorted(
        by_key.values(),
        key=lambda e: (str(e.get("date", "")), str(e.get("file", ""))),
        reverse=True,
    )
    manifest_text = json.dumps({"episodes": sorted_entries}, indent=2, ensure_ascii=False) + "\n"
    atomic_write_text(manifest_path, manifest_text)

    if not auto_push or os.getenv("GITHUB_PAGES_AUTO_PUSH", "false").lower() not in {"1", "true", "yes"}:
        logger.info("GITHUB_PAGES_AUTO_PUSH is disabled or deferred; staged dossier at %s", target_md)
        return target_md

    msg = f"docs(dossier): publish {show.id} {episode_date}"
    if gh_cfg is not None:
        token, repo, branch = gh_cfg
        _push_file_via_github_api(
            repo=repo,
            branch=branch,
            repo_path=f"{docs_dir_name}/dossiers/{show.id}/{dossier_md_path.name}",
            content_bytes=md_bytes,
            commit_message=msg,
            token=token,
        )
        _push_file_via_github_api(
            repo=repo,
            branch=branch,
            repo_path=f"{docs_dir_name}/dossiers/{show.id}/manifest.json",
            content_bytes=manifest_text.encode("utf-8"),
            commit_message=msg,
            token=token,
        )
        return target_md

    if (base_dir / ".git").exists():
        rel_dir = f"{docs_dir_name}/dossiers/{show.id}"
        subprocess.run(["git", "add", rel_dir], cwd=str(base_dir), check=True)
        diff = subprocess.run(["git", "diff", "--cached", "--quiet"], cwd=str(base_dir))
        if diff.returncode != 0:
            subprocess.run(["git", "commit", "-m", msg], cwd=str(base_dir), check=True)
            subprocess.run(["git", "push"], cwd=str(base_dir), check=True)
            logger.info("Pushed dossier %s for %s to GitHub Pages.", dossier_md_path.name, show.id)

    return target_md
