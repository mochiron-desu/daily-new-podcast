"""Typed configuration loader combining config.yaml and environment variables."""

from __future__ import annotations

import json
import os
import socket
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml
from dotenv import load_dotenv


@dataclass(frozen=True)
class FeedConfig:
    name: str
    category: str
    url: str
    weight: float = 1.0


@dataclass(frozen=True)
class PodcastConfig:
    show_title: str = "Daily Morning Brief"
    show_description: str = (
        "Autonomous two-host daily briefing covering global news, technology, and developing story arcs."
    )
    author: str = "Suraj & AI Hosts"
    language: str = "en"
    episode_title_template: str = "Daily Brief — {date}"
    audio_format: str = "deep-dive"
    audio_length: str = "default"
    mp3_bitrate: str = "192k"
    sample_rate: int = 44100
    target_lufs: float = -16.0
    intro_audio_path: Path | None = None
    outro_audio_path: Path | None = None
    cover_art_path: Path | None = None
    notebook_generation_timeout_seconds: int = 1800
    source_ready_timeout_seconds: int = 180
    delete_notebook_on_error: bool = True
    show_id: str = "daily_news"
    show_type: str = "news"  # "news" | "debate"
    podbean_client_id_env: str = ""
    podbean_client_secret_env: str = ""
    topics_dir: Path | None = None
    weekly_synthesis_day: str = ""  # e.g. "sunday" to auto-run Week in Review
    weekly_title_template: str = "Week in Review - {date}"
    weekly_audio_length: str = "long"


@dataclass(frozen=True)
class ScheduleConfig:
    timezone: str = "Asia/Kolkata"
    primary_run_time: str = "06:00"
    auth_check_time: str = "22:00"
    auth_warn_hours: int = 48
    failover_cutoff_minutes: int = 20
    lock_ttl_seconds: int = 2400
    http_timeout_seconds: float = 10.0
    run_days: tuple[str, ...] = ()

    @property
    def primary_hour_minute(self) -> tuple[int, int]:
        return self._parse_hhmm(self.primary_run_time, "PRIMARY_RUN_TIME")

    @property
    def auth_check_hour_minute(self) -> tuple[int, int] | None:
        if not self.auth_check_time.strip():
            return None
        return self._parse_hhmm(self.auth_check_time, "AUTH_CHECK_TIME")

    @staticmethod
    def _parse_hhmm(raw: str, label: str) -> tuple[int, int]:
        parts = raw.strip().split(":")
        if len(parts) != 2:
            raise ValueError(f"Invalid {label} '{raw}', expected HH:MM")
        hour, minute = int(parts[0]), int(parts[1])
        if not (0 <= hour <= 23 and 0 <= minute <= 59):
            raise ValueError(f"Out-of-range {label} '{raw}'")
        return hour, minute


@dataclass(frozen=True)
class HarvesterConfig:
    lookback_hours: int = 36
    min_articles_fallback: int = 12
    max_items_per_feed: int = 12
    max_clusters: int = 18
    top_headlines_count: int = 3
    developing_stories_count: int = 6
    cluster_similarity_threshold: float = 0.28
    arc_match_threshold: float = 0.22
    stale_arc_days: int = 7
    request_timeout_seconds: float = 15.0
    enrich_top_clusters: int = 12
    article_max_chars: int = 1800


@dataclass(frozen=True)
class FailoverConfig:
    node_role: str = "fallback"  # "primary" | "fallback"
    node_id: str = "local-node"
    node_priority: int = 10
    api_token: str = ""
    host: str = "0.0.0.0"
    port: int = 8787
    public_base_url: str = "http://localhost:8787"
    primary_url: str = ""
    peer_urls: tuple[str, ...] = ()


@dataclass(frozen=True)
class NotebookLMConfig:
    profile: str = "default"
    storage_path: Path | None = None
    auth_json: str = ""
    auth_b64: str = ""
    master_token_json: str = ""
    master_token_b64: str = ""


@dataclass(frozen=True)
class PodbeanConfig:
    client_id: str = ""
    client_secret: str = ""
    publish_status: str = "publish"
    episode_type: str = "public"
    api_base_url: str = "https://api.podbean.com/v1"


@dataclass(frozen=True)
class InternetArchiveConfig:
    access_key_id: str = ""
    secret_access_key: str = ""
    identifier: str = ""
    collection: str = "opensource_audio"
    mediatype: str = "audio"


@dataclass(frozen=True)
class TelegramConfig:
    bot_token: str = ""
    chat_id: str = ""
    source: str = "unconfigured"
    send_artifacts: bool = True
    send_pdf: bool = False
    notify_stages: bool = False

    @property
    def enabled(self) -> bool:
        return bool(self.bot_token and self.chat_id)


@dataclass(frozen=True)
class TranscriptionConfig:
    api_key: str = ""
    model: str = "whisper-large-v3-turbo"
    api_base_url: str = "https://api.groq.com/openai/v1"
    timeout_seconds: float = 120.0

    @property
    def enabled(self) -> bool:
        return bool(self.api_key)


@dataclass(frozen=True)
class StorageConfig:
    root: Path
    db_path: Path
    dossiers_dir: Path
    prompts_dir: Path
    episodes_dir: Path
    feed_xml_path: Path
    cleanup_after_publish: bool = True
    transcripts_dir: Path | None = None


@dataclass(frozen=True)
class BackblazeConfig:
    key_id: str = ""
    application_key: str = ""
    bucket_name: str = ""
    bucket_id: str = ""
    state_sync_enabled: bool = True

    @property
    def enabled(self) -> bool:
        return bool(
            self.state_sync_enabled
            and self.key_id.strip()
            and self.application_key.strip()
            and self.bucket_name.strip()
        )


@dataclass(frozen=True)
class AppConfig:
    base_dir: Path
    storage: StorageConfig
    podcast: PodcastConfig
    schedule: ScheduleConfig
    harvester: HarvesterConfig
    failover: FailoverConfig
    notebooklm: NotebookLMConfig
    podbean: PodbeanConfig
    internet_archive: InternetArchiveConfig
    telegram: TelegramConfig
    publisher_backend: str
    ffmpeg_bin: str
    feeds: tuple[FeedConfig, ...] = field(default_factory=tuple)
    transcription: TranscriptionConfig = field(default_factory=TranscriptionConfig)
    backblaze: BackblazeConfig = field(default_factory=BackblazeConfig)


def _resolve_optional_path(raw: str | None, base_dir: Path) -> Path | None:
    if not raw or not raw.strip():
        return None
    candidate = Path(raw.strip()).expanduser()
    if not candidate.is_absolute():
        candidate = (base_dir / candidate).resolve()
    return candidate


def _env_str(name: str, default: str = "") -> str:
    value = os.environ.get(name)
    return default if value is None else value.strip()


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    return int(raw.strip())


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _parse_url_list(raw: str) -> tuple[str, ...]:
    urls: list[str] = []
    for entry in raw.split(","):
        cleaned = entry.strip().rstrip("/")
        if cleaned:
            urls.append(cleaned)
    return tuple(urls)


def _resolve_telegram_config() -> TelegramConfig:
    """Resolve Telegram credentials from env/.env first, then telegram-notify config files."""
    token = _env_str("TELEGRAM_BOT_TOKEN", "")
    chat_id = _env_str("TELEGRAM_CHAT_ID", "")
    send_artifacts = _env_bool("TELEGRAM_SEND_ARTIFACTS", True)
    send_pdf = _env_bool("TELEGRAM_SEND_PDF", False)
    notify_stages = _env_bool("TELEGRAM_NOTIFY_STAGES", False)
    if token and chat_id:
        return TelegramConfig(
            bot_token=token,
            chat_id=chat_id,
            source="env",
            send_artifacts=send_artifacts,
            send_pdf=send_pdf,
            notify_stages=notify_stages,
        )

    candidates = (
        Path.home() / ".gemini" / "config" / "skills" / "telegram-notify" / "config.json",
        Path.home() / ".config" / "antigravity" / "telegram.json",
    )
    resolved_source = "env" if (token or chat_id) else "unconfigured"
    for cfg_path in candidates:
        if not cfg_path.is_file():
            continue
        try:
            data = json.loads(cfg_path.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not isinstance(data, dict):
            continue
        if not token:
            token = str(data.get("bot_token") or data.get("token") or "").strip()
        if not chat_id:
            chat_id = str(data.get("chat_id") or "").strip()
        if token and chat_id:
            return TelegramConfig(
                bot_token=token,
                chat_id=chat_id,
                source=f"file:{cfg_path}",
                send_artifacts=send_artifacts,
                send_pdf=send_pdf,
                notify_stages=notify_stages,
            )

    return TelegramConfig(
        bot_token=token,
        chat_id=chat_id,
        source=resolved_source,
        send_artifacts=send_artifacts,
        send_pdf=send_pdf,
        notify_stages=notify_stages,
    )


def _load_yaml(config_path: Path) -> dict[str, Any]:
    if not config_path.exists():
        return {}
    loaded = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    if loaded is None:
        return {}
    if not isinstance(loaded, dict):
        raise ValueError(f"Expected mapping in {config_path}")
    return loaded


def load_config(
    base_dir: Path | None = None,
    config_path: Path | None = None,
    env_file: Path | None = None,
    show: str | None = None,
) -> AppConfig:
    """Load application configuration from config.yaml and .env/environment variables."""
    resolved_base = (base_dir or Path(__file__).resolve().parent.parent).resolve()

    dotenv_path = env_file or (resolved_base / ".env")
    if dotenv_path.exists():
        load_dotenv(dotenv_path=dotenv_path, override=False)

    requested_show = show or _env_str("PODCAST_SHOW", "")

    if config_path is not None:
        yaml_path = config_path
    elif requested_show:
        candidates = [
            resolved_base / "configs" / f"{requested_show}.yaml",
            resolved_base / f"config_{requested_show}.yaml",
            resolved_base / f"{requested_show}.yaml",
        ]
        yaml_path = next((c for c in candidates if c.is_file()), resolved_base / "config.yaml")
    else:
        yaml_path = resolved_base / "config.yaml"

    raw_cfg = _load_yaml(yaml_path)

    pod_raw = raw_cfg.get("podcast", {}) or {}
    sched_raw = raw_cfg.get("schedule", {}) or {}
    harv_raw = raw_cfg.get("harvester", {}) or {}
    feeds_raw = raw_cfg.get("feeds", []) or []

    show_id = str(pod_raw.get("show_id", requested_show or "daily_news")).strip()
    show_type = str(pod_raw.get("show_type", "news")).strip()

    raw_storage = _env_str("STORAGE_DIR", "./storage")
    storage_root = Path(raw_storage).expanduser()
    if not storage_root.is_absolute():
        storage_root = (resolved_base / storage_root).resolve()

    if show_id != "daily_news":
        storage_root = storage_root / show_id

    storage = StorageConfig(
        root=storage_root,
        db_path=storage_root / "state.sqlite",
        dossiers_dir=storage_root / "dossiers",
        prompts_dir=storage_root / "prompts",
        episodes_dir=storage_root / "episodes",
        feed_xml_path=storage_root / "feed.xml",
        cleanup_after_publish=_env_bool("STORAGE_CLEANUP_AFTER_PUBLISH", True),
        transcripts_dir=storage_root / "transcripts",
    )

    topics_dir_raw = pod_raw.get("topics_dir")
    topics_dir = (
        _resolve_optional_path(topics_dir_raw, resolved_base)
        if topics_dir_raw
        else (resolved_base / "topics")
    )

    podcast = PodcastConfig(
        show_title=str(pod_raw.get("show_title", PodcastConfig.show_title)),
        show_description=str(pod_raw.get("show_description", PodcastConfig.show_description)),
        author=str(pod_raw.get("author", PodcastConfig.author)),
        language=str(pod_raw.get("language", PodcastConfig.language)),
        episode_title_template=str(
            pod_raw.get("episode_title_template", PodcastConfig.episode_title_template)
        ),
        audio_format=str(pod_raw.get("audio_format", PodcastConfig.audio_format)),
        audio_length=str(pod_raw.get("audio_length", PodcastConfig.audio_length)),
        mp3_bitrate=str(pod_raw.get("mp3_bitrate", PodcastConfig.mp3_bitrate)),
        sample_rate=int(pod_raw.get("sample_rate", PodcastConfig.sample_rate)),
        target_lufs=float(pod_raw.get("target_lufs", PodcastConfig.target_lufs)),
        intro_audio_path=_resolve_optional_path(pod_raw.get("intro_audio_path"), resolved_base),
        outro_audio_path=_resolve_optional_path(pod_raw.get("outro_audio_path"), resolved_base),
        cover_art_path=_resolve_optional_path(pod_raw.get("cover_art_path"), resolved_base),
        notebook_generation_timeout_seconds=int(
            pod_raw.get(
                "notebook_generation_timeout_seconds",
                PodcastConfig.notebook_generation_timeout_seconds,
            )
        ),
        source_ready_timeout_seconds=int(
            pod_raw.get("source_ready_timeout_seconds", PodcastConfig.source_ready_timeout_seconds)
        ),
        delete_notebook_on_error=bool(
            pod_raw.get("delete_notebook_on_error", PodcastConfig.delete_notebook_on_error)
        ),
        show_id=show_id,
        show_type=show_type,
        podbean_client_id_env=str(pod_raw.get("podbean_client_id_env", "")),
        podbean_client_secret_env=str(pod_raw.get("podbean_client_secret_env", "")),
        topics_dir=topics_dir,
        weekly_synthesis_day=_env_str(
            "WEEKLY_SYNTHESIS_DAY",
            str(pod_raw.get("weekly_synthesis_day", PodcastConfig.weekly_synthesis_day)),
        ).lower(),
        weekly_title_template=str(
            pod_raw.get("weekly_title_template", PodcastConfig.weekly_title_template)
        ),
        weekly_audio_length=str(
            pod_raw.get("weekly_audio_length", PodcastConfig.weekly_audio_length)
        ),
    )

    schedule = ScheduleConfig(
        timezone=_env_str("TIMEZONE", str(sched_raw.get("timezone", ScheduleConfig.timezone))),
        primary_run_time=_env_str(
            "PRIMARY_RUN_TIME",
            str(sched_raw.get("primary_run_time", ScheduleConfig.primary_run_time)),
        ),
        auth_check_time=_env_str(
            "AUTH_CHECK_TIME",
            str(sched_raw.get("auth_check_time", ScheduleConfig.auth_check_time)),
        ),
        auth_warn_hours=_env_int(
            "AUTH_WARN_HOURS",
            int(sched_raw.get("auth_warn_hours", ScheduleConfig.auth_warn_hours)),
        ),
        failover_cutoff_minutes=_env_int(
            "FAILOVER_CUTOFF_MINUTES",
            int(sched_raw.get("failover_cutoff_minutes", ScheduleConfig.failover_cutoff_minutes)),
        ),
        lock_ttl_seconds=int(sched_raw.get("lock_ttl_seconds", ScheduleConfig.lock_ttl_seconds)),
        http_timeout_seconds=float(
            sched_raw.get("http_timeout_seconds", ScheduleConfig.http_timeout_seconds)
        ),
        run_days=tuple(
            str(d).strip().lower()
            for d in (sched_raw.get("run_days") or [])
            if str(d).strip()
        ),
    )
    _ = schedule.primary_hour_minute  # Validate HH:MM early
    _ = schedule.auth_check_hour_minute

    harvester = HarvesterConfig(
        lookback_hours=int(harv_raw.get("lookback_hours", HarvesterConfig.lookback_hours)),
        min_articles_fallback=int(
            harv_raw.get("min_articles_fallback", HarvesterConfig.min_articles_fallback)
        ),
        max_items_per_feed=int(
            harv_raw.get("max_items_per_feed", HarvesterConfig.max_items_per_feed)
        ),
        max_clusters=int(harv_raw.get("max_clusters", HarvesterConfig.max_clusters)),
        top_headlines_count=int(
            harv_raw.get("top_headlines_count", HarvesterConfig.top_headlines_count)
        ),
        developing_stories_count=int(
            harv_raw.get("developing_stories_count", HarvesterConfig.developing_stories_count)
        ),
        cluster_similarity_threshold=float(
            harv_raw.get(
                "cluster_similarity_threshold", HarvesterConfig.cluster_similarity_threshold
            )
        ),
        arc_match_threshold=float(
            harv_raw.get("arc_match_threshold", HarvesterConfig.arc_match_threshold)
        ),
        stale_arc_days=int(harv_raw.get("stale_arc_days", HarvesterConfig.stale_arc_days)),
        request_timeout_seconds=float(
            harv_raw.get("request_timeout_seconds", HarvesterConfig.request_timeout_seconds)
        ),
        enrich_top_clusters=int(
            harv_raw.get("enrich_top_clusters", HarvesterConfig.enrich_top_clusters)
        ),
        article_max_chars=int(
            harv_raw.get("article_max_chars", HarvesterConfig.article_max_chars)
        ),
    )

    node_role = _env_str("NODE_ROLE", "fallback").lower()
    if node_role not in {"primary", "fallback"}:
        raise ValueError(f"NODE_ROLE must be 'primary' or 'fallback', got '{node_role}'")

    default_node_id = "railway-primary" if node_role == "primary" else socket.gethostname()
    node_id = _env_str("NODE_ID", default_node_id) or default_node_id

    failover = FailoverConfig(
        node_role=node_role,
        node_id=node_id,
        node_priority=_env_int("NODE_PRIORITY", 0 if node_role == "primary" else 10),
        api_token=_env_str("API_TOKEN", ""),
        host=_env_str("HOST", "0.0.0.0"),
        port=_env_int("PORT", 8787),
        public_base_url=_env_str("PUBLIC_BASE_URL", "http://localhost:8787").rstrip("/"),
        primary_url=_env_str("PRIMARY_URL", "").rstrip("/"),
        peer_urls=_parse_url_list(_env_str("PEER_URLS", "")),
    )

    notebooklm = NotebookLMConfig(
        profile=_env_str("NOTEBOOKLM_PROFILE", "default") or "default",
        storage_path=_resolve_optional_path(_env_str("NOTEBOOKLM_STORAGE_PATH", ""), resolved_base),
        auth_json=_env_str("NOTEBOOKLM_AUTH_JSON", ""),
        auth_b64=_env_str("NOTEBOOKLM_AUTH_B64", ""),
        master_token_json=_env_str("NOTEBOOKLM_MASTER_TOKEN_JSON", ""),
        master_token_b64=_env_str("NOTEBOOKLM_MASTER_TOKEN_B64", ""),
    )

    cid_env = podcast.podbean_client_id_env or f"PODBEAN_CLIENT_ID_{podcast.show_id.upper()}"
    csec_env = podcast.podbean_client_secret_env or f"PODBEAN_CLIENT_SECRET_{podcast.show_id.upper()}"
    podbean_cid = (
        _env_str(cid_env)
        or _env_str("PODBEAN_CLIENT_ID_AGAINST_THE_GRAIN")
        or _env_str("PODBEAN_CLIENT_ID_DIALECTIC")
        or _env_str("PODBEAN_CLIENT_ID", "")
    )
    podbean_csec = (
        _env_str(csec_env)
        or _env_str("PODBEAN_CLIENT_SECRET_AGAINST_THE_GRAIN")
        or _env_str("PODBEAN_CLIENT_SECRET_DIALECTIC")
        or _env_str("PODBEAN_CLIENT_SECRET", "")
    )

    podbean = PodbeanConfig(
        client_id=podbean_cid,
        client_secret=podbean_csec,
        publish_status=_env_str("PODBEAN_PUBLISH_STATUS", "publish") or "publish",
        episode_type=_env_str("PODBEAN_EPISODE_TYPE", "public") or "public",
    )
    ia_identifier = (
        _env_str(f"IA_IDENTIFIER_{podcast.show_id.upper()}")
        or _env_str("IA_IDENTIFIER")
    )
    if not ia_identifier and (resolved_base / "shows.json").is_file():
        try:
            from .shows import load_shows_registry
            _, reg_shows = load_shows_registry(resolved_base)
            norm_id = podcast.show_id.replace("_", "-")
            matched_show = reg_shows.get(podcast.show_id) or reg_shows.get(norm_id)
            if matched_show is None and norm_id in {"daily-news", "daily-news-podcast", "default"}:
                matched_show = reg_shows.get("morning-briefing")
            if matched_show is not None:
                ia_identifier = matched_show.archive_identifier
        except Exception:
            pass
    if not ia_identifier:
        ia_identifier = podcast.show_id.replace("_", "-")
    internet_archive = InternetArchiveConfig(
        access_key_id=_env_str("IA_ACCESS_KEY_ID", ""),
        secret_access_key=_env_str("IA_SECRET_ACCESS_KEY", ""),
        identifier=ia_identifier,
        collection=_env_str("IA_COLLECTION", "opensource_audio") or "opensource_audio",
        mediatype=_env_str("IA_MEDIATYPE", "audio") or "audio",
    )
    telegram = _resolve_telegram_config()

    publisher_backend = _env_str("PUBLISHER_BACKEND", "internet_archive").lower()
    if publisher_backend not in {"internet_archive", "podbean", "local_rss"}:
        raise ValueError(
            f"PUBLISHER_BACKEND must be 'internet_archive', 'podbean', or 'local_rss', got '{publisher_backend}'"
        )

    feeds = tuple(
        FeedConfig(
            name=str(item["name"]),
            category=str(item.get("category", "General")),
            url=str(item["url"]),
            weight=float(item.get("weight", 1.0)),
        )
        for item in feeds_raw
        if isinstance(item, dict) and item.get("url") and item.get("name")
    )

    transcription = TranscriptionConfig(
        api_key=_env_str("GROQ_API_KEY", ""),
        model=_env_str("GROQ_WHISPER_MODEL", TranscriptionConfig.model) or TranscriptionConfig.model,
        api_base_url=_env_str("GROQ_API_BASE_URL", TranscriptionConfig.api_base_url)
        or TranscriptionConfig.api_base_url,
    )

    backblaze = BackblazeConfig(
        key_id=_env_str("B2_KEY_ID", ""),
        application_key=_env_str("B2_APPLICATION_KEY", ""),
        bucket_name=_env_str("B2_BUCKET_NAME", ""),
        bucket_id=_env_str("B2_BUCKET_ID", ""),
        state_sync_enabled=_env_bool("B2_STATE_SYNC_ENABLED", True),
    )

    return AppConfig(
        base_dir=resolved_base,
        storage=storage,
        podcast=podcast,
        schedule=schedule,
        harvester=harvester,
        failover=failover,
        notebooklm=notebooklm,
        podbean=podbean,
        internet_archive=internet_archive,
        telegram=telegram,
        publisher_backend=publisher_backend,
        ffmpeg_bin=_env_str("FFMPEG_BIN", "ffmpeg"),
        feeds=feeds,
        transcription=transcription,
        backblaze=backblaze,
    )

