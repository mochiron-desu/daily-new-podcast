"""Zero-CPU post-generation WebVTT transcription via Groq Whisper free-tier API."""

from __future__ import annotations

import logging
import subprocess
from pathlib import Path

import httpx

from ..config import TranscriptionConfig
from ..utils import atomic_write_text, ensure_dir, subprocess_silent_kwargs
from .audio_master import resolve_ffmpeg_binary

logger = logging.getLogger(__name__)

# Groq's audio endpoint enforces a 25 MB upload limit; shrink files > 18 MB to 16 kHz mono first.
_SHRINK_THRESHOLD_BYTES = 18 * 1024 * 1024


def format_vtt_timestamp(seconds: float) -> str:
    """Format float seconds as WebVTT HH:MM:SS.mmm."""
    clamped = max(0.0, float(seconds))
    total_ms = int(round(clamped * 1000))
    hrs, rem_ms = divmod(total_ms, 3_600_000)
    mins, rem_ms = divmod(rem_ms, 60_000)
    secs, ms = divmod(rem_ms, 1000)
    return f"{hrs:02d}:{mins:02d}:{secs:02d}.{ms:03d}"


def segments_to_webvtt(segments: list[dict], fallback_text: str = "") -> str:
    """Convert Whisper verbose_json segments into a standard WebVTT document."""
    lines: list[str] = ["WEBVTT", ""]
    valid_count = 0
    for seg in segments:
        if not isinstance(seg, dict):
            continue
        text = str(seg.get("text") or "").strip()
        if not text:
            continue
        start = float(seg.get("start", 0.0) or 0.0)
        end = float(seg.get("end", start + 2.0) or (start + 2.0))
        if end <= start:
            end = start + 0.5
        lines.append(f"{format_vtt_timestamp(start)} --> {format_vtt_timestamp(end)}")
        lines.append(text)
        lines.append("")
        valid_count += 1

    if valid_count == 0 and fallback_text.strip():
        lines.append("00:00:00.000 --> 00:00:10.000")
        lines.append(fallback_text.strip())
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def _shrink_audio_for_upload(audio_path: Path, ffmpeg_bin: str) -> Path | None:
    """Downsample large MP3s (>18 MB) to 16 kHz mono 48k MP3 so uploads stay well under 25 MB."""
    try:
        if audio_path.stat().st_size <= _SHRINK_THRESHOLD_BYTES:
            return None
        ffmpeg_path = resolve_ffmpeg_binary(ffmpeg_bin)
        shrunk_path = audio_path.with_suffix(".speech16k.mp3")
        cmd = [
            ffmpeg_path,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(audio_path),
            "-ac",
            "1",
            "-ar",
            "16000",
            "-b:a",
            "48k",
            str(shrunk_path),
        ]
        subprocess.run(cmd, check=True, timeout=120, **subprocess_silent_kwargs())
        if shrunk_path.is_file() and shrunk_path.stat().st_size > 0:
            return shrunk_path
    except Exception as exc:
        logger.warning("Could not shrink large MP3 prior to transcription (%s); uploading original.", exc)
    return None


async def transcribe_audio_to_vtt(
    *,
    audio_path: Path,
    output_vtt_path: Path,
    cfg: TranscriptionConfig,
    language: str = "en",
    ffmpeg_bin: str = "ffmpeg",
) -> Path | None:
    """Best-effort Groq Whisper transcription writing a WebVTT file, or None if disabled/failed."""
    if not cfg.enabled:
        return None
    if not audio_path.is_file():
        logger.warning("Cannot transcribe missing audio file: %s", audio_path)
        return None

    shrunk: Path | None = None
    try:
        shrunk = _shrink_audio_for_upload(audio_path, ffmpeg_bin=ffmpeg_bin)
        upload_target = shrunk or audio_path

        url = f"{cfg.api_base_url.rstrip('/')}/audio/transcriptions"
        headers = {"Authorization": f"Bearer {cfg.api_key}"}
        data: dict[str, str] = {
            "model": cfg.model,
            "response_format": "verbose_json",
        }
        if language:
            data["language"] = language[:2].lower()

        timeout = httpx.Timeout(cfg.timeout_seconds)
        async with httpx.AsyncClient(timeout=timeout) as client:
            with upload_target.open("rb") as fh:
                files = {"file": (upload_target.name, fh, "audio/mpeg")}
                resp = await client.post(url, headers=headers, data=data, files=files)
                resp.raise_for_status()
                payload = resp.json()

        segments = payload.get("segments") if isinstance(payload, dict) else []
        fallback_text = str(payload.get("text") or "") if isinstance(payload, dict) else ""
        vtt_text = segments_to_webvtt(
            segments if isinstance(segments, list) else [],
            fallback_text=fallback_text,
        )
        if vtt_text.strip() == "WEBVTT":
            logger.warning("Transcription returned empty text for %s", audio_path.name)
            return None

        ensure_dir(output_vtt_path.parent)
        atomic_write_text(output_vtt_path, vtt_text)
        logger.info(
            "Generated WebVTT transcript at %s (%d chars)",
            output_vtt_path,
            len(vtt_text),
        )
        return output_vtt_path
    except Exception as exc:
        logger.warning("Post-generation transcription skipped (%s): %s", type(exc).__name__, exc)
        return None
    finally:
        if shrunk is not None:
            shrunk.unlink(missing_ok=True)
