<div align="center">

<img src="assets/cover.jpg" alt="Daily News Podcast Cover" width="160" style="border-radius: 12px; margin-bottom: 12px;" />

# Autonomous Daily News Podcast Pipeline

**An autonomous, multi-show podcast pipeline powered by Google NotebookLM, FFmpeg, Groq Whisper, Internet Archive, and GitHub Pages.**  
Engineered for **Railway Free Tier execution** (`sleepApplication` cron services) with **automatic local machine failover** (Linux & Windows) and zero external database costs.

[![Python](https://img.shields.io/badge/Python-3.11+-3776AB?style=flat-square&logo=python&logoColor=white)](https://python.org)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.115+-009688?style=flat-square&logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com)
[![Deployed on Railway](https://img.shields.io/badge/Deploy-Railway-0B0D0E?style=flat-square&logo=railway&logoColor=white)](https://railway.com)
[![Engine: NotebookLM](https://img.shields.io/badge/Engine-Google%20NotebookLM-4285F4?style=flat-square&logo=google&logoColor=white)](https://notebooklm.google.com)
[![Audio: FFmpeg](https://img.shields.io/badge/Audio-FFmpeg%20Mastering-007808?style=flat-square&logo=ffmpeg&logoColor=white)](https://ffmpeg.org)
[![Syndication: Podbean](https://img.shields.io/badge/Syndication-Podbean%20API-8BC34A?style=flat-square)](https://www.podbean.com)
[![License: MIT](https://img.shields.io/badge/License-MIT-gray?style=flat-square)](https://opensource.org/licenses/MIT)

</div>

---

## Overview

The **Autonomous Podcast Pipeline** generates, masters, transcribes, and syndicates two daily shows without manual intervention:
1. **Daily News Bites (`morning-briefing`)**: A two-host morning briefing covering Indian National, Regional, International, Sports, and Tech news, plus a Sunday **"Week in Review"** synthesis edition.
2. **Against The Grain (`against-the-grain`)**: A daily philosophical & policy debate show drawn from curated YAML topics and 1000-Word Philosophy.

Unlike typical RSS scrapers or repetitive summaries, the news pipeline maintains **contextual continuity** across episodes, tracking developing story arcs over 7-day windows and enriching top clusters with full-article prose before generating the research dossier.

### Key Highlights

- **Multi-Show Registry**: Configured via [`shows.json`](shows.json), [`config.yaml`](config.yaml), and [`configs/against_the_grain.yaml`](configs/against_the_grain.yaml).
- **Full-Article Extraction**: Concurrently extracts full article prose (JSON-LD `articleBody` and `<article>`/`<p>` parsing using Python stdlib) for top clustered stories before building the PDF dossier.
- **Contextual Memory & Weekly Synthesis**: Uses local SQLite to maintain 7-day developing story arcs and auto-generates a Sunday **"Week in Review"** synthesis episode (`weekly_synthesis_day: "sunday"` or `--weekly`).
- **Ephemeral NotebookLM Workspaces**: Spawns clean, isolated Google NotebookLM workspaces to generate Audio Overviews, downloads the output, and deletes the notebook immediately.
- **Zero-CPU WebVTT Transcripts**: Best-effort Groq Whisper (`whisper-large-v3-turbo`) transcription with automatic `16 kHz` mono downsampling for files over `18 MB`, published as `.vtt` files with Podcasting 2.0 `<podcast:transcript>` RSS tags.
- **Broadcast-Grade Audio Mastering**: Normalizes loudness to `-16 LUFS`, stitches custom intro/outro jingles, and tags ID3 metadata automatically with FFmpeg.
- **Internet Archive + GitHub Pages Syndication**: Uploads mastered MP3s to Internet Archive and publishes Spotify-compliant RSS feeds, Markdown dossiers, and WebVTT transcripts to `docs/` in a single atomic GitHub commit (Podbean and local RSS are also supported).
- **Proactive Auth & Telegram Alerts**: Night-before (`22:00` IST) cookie TTL & live RPC auth check (`auth-check`) warns on Telegram before morning runs fail, alongside stage notifications and optional MP3/PDF delivery.
- **Hybrid Cloud + Edge Failover**: Runs on Railway Free Tier cron jobs (`06:00` & `13:00` IST) with automatic standby local failover (Linux `systemd` or Windows Task Scheduler) and SQLite state sync (`/api/state/*`).

---

## System Architecture

```mermaid
flowchart TD
    subgraph Ingestion["1. Ingestion & Context"]
        Cron["Scheduled Trigger (06:00 / 13:00 IST)"] --> Harvester["News Harvester + Full-Article Extractor / Topic Engine"]
        Harvester --> SQLite["Local SQLite Store (Story Arcs & History)"]
        SQLite --> Context["Context Engine (Daily or Weekly Dossier PDF + Prompt)"]
    end

    subgraph Generation["2. Ephemeral Audio Generation"]
        Context --> NLMCreate["Create Ephemeral NotebookLM Workspace"]
        NLMCreate --> NLMUpload["Ingest PDF Research Dossier"]
        NLMUpload --> NLMGen["Synthesize Conversational Audio Overview"]
        NLMGen --> NLMDownload["Download Audio (.m4a)"]
        NLMDownload --> NLMClean["Delete Notebook (Zero Clutter)"]
    end

    subgraph Mastering["3. Audio Mastering & Transcription"]
        NLMDownload --> FFmpeg["FFmpeg Loudness Normalization (-16 LUFS) + Jingles"]
        FFmpeg --> Groq["Optional Groq Whisper VTT Transcript"]
        FFmpeg --> StateUpdate["Update Story Arcs / Topic History in SQLite"]
    end

    subgraph Syndication["4. Distribution & Delivery"]
        FFmpeg --> IA["Upload MP3 to Internet Archive"]
        IA --> GHPages["Push RSS + Dossier + VTT to GitHub Pages (docs/)"]
        GHPages --> Spotify["Spotify / Apple Podcasts Ingestion"]
        FFmpeg --> Telegram["Telegram Notifications & Artifacts"]
    end
```

---

## High-Availability Failover Topology

The pipeline uses a primary-standby failover architecture across Railway and local nodes:

```mermaid
flowchart LR
    subgraph Cloud["Primary Node (Railway)"]
        R_Cron["Cron: 06:00 IST"] --> R_Run["Run Pipeline"]
        R_Run --> R_Publish["Publish to Podbean"]
        R_Run --> R_State["Export State Snapshot (/api/state/export)"]
    end

    subgraph Local["Standby Node (Linux / Windows)"]
        L_Timer["Timer: 06:20 IST (+20m grace)"] --> L_Check["failover-check"]
        L_Check --> Probe{"Railway healthy & episode live?"}
        Probe -- "Yes" --> L_Sync["Pull & merge state snapshot"]
        Probe -- "No / Expired" --> L_Lock["Acquire run lock"]
        L_Lock --> L_Run["Execute pipeline locally"]
        L_Run --> L_Push["Sync state back when Railway restores"]
    end
```

1. **Railway Primary**: Runs the scheduled run (`06:00` by default). Podbean hosts the actual MP3 files and RSS feed, ensuring subscribers receive episodes even during server downtime.
2. **Local Standby**: Wakes at the cutoff window (e.g., `+20` minutes). If Railway is unreachable, missed today's run, or encountered an auth failure, the standby node acquires the run lock, verifies Podbean to prevent duplicates, generates the episode locally, and pushes updated state back to Railway when restored.

---

## Getting Started

### 1. Local Environment Setup

Using [`uv`](https://github.com/astral-sh/uv) (recommended) or standard `venv`:

```bash
# Clone the repository
git clone git@github.com:mochiron-desu/daily-new-podcast.git
cd daily-new-podcast

# Setup virtual environment and dependencies
uv venv
source .venv/bin/activate          # On Windows: .venv\Scripts\activate
uv pip install -r requirements.txt

# Optional: Interactive browser login on local machine
uv pip install "notebooklm-py[browser]"
playwright install chromium
notebooklm login
```

Configure your local environment:

```bash
cp .env.example .env
```

Verify your setup, ffmpeg installation, and credentials:

```bash
python -m src.cli doctor
```

Test the news harvesting, story clustering, dossier generation, and prompt building in dry-run mode (does not call NotebookLM or Podbean):

```bash
python -m src.cli run-once --dry-run
```

---

## Deployment

### 2. Deploying Primary to Railway

Railway runs the primary cron schedule and hosts the health/state API.

1. **Create Project**: Link this repository in [Railway](https://railway.com). The repository includes [`Dockerfile`](Dockerfile) and [`railway.toml`](railway.toml).
2. **Persistent Storage (Recommended)**: Attach a Railway Volume mounted at `/app/storage` so SQLite state and rotated session cookies persist across deployments.
3. **Export Local NotebookLM Session**:
   ```bash
   base64 -w 0 ~/.notebooklm/profiles/default/storage_state.json
   ```
4. **Set Railway Service & Shared Variables**:

Common credentials (`GROQ_API_KEY`, `NOTEBOOKLM_AUTH_B64`, `IA_ACCESS_KEY_ID`, `IA_SECRET_ACCESS_KEY`, `GITHUB_TOKEN`, `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, `API_TOKEN`, etc.) are stored in **Railway Shared Variables** (`production` environment) and referenced as `${{shared.<VAR_NAME>}}` by both services:

| Variable | Scope | Description | Example / Recommended |
|---|---|---|---|
| `NODE_ROLE` | Shared | Primary coordinator | `primary` |
| `NODE_ID` | Per-Service | Unique node identifier | `railway-primary` / `railway-against-the-grain` |
| `PRIMARY_RUN_TIME` | Per-Service | Daily episode generation time | `06:00` / `13:00` |
| `IA_IDENTIFIER` | Per-Service | Internet Archive item ID | `daily-morning-brief-podcast` |
| `TIMEZONE` | Shared | Schedule timezone | `Asia/Kolkata` |
| `STORAGE_DIR` | Shared | Mounted volume storage path | `/app/storage` |
| `NOTEBOOKLM_AUTH_B64` | Shared | Base64-encoded session state | `<base64-string>` |
| `NOTEBOOKLM_STORAGE_PATH` | Shared | Path to save refreshed cookies | `/app/storage/notebooklm_storage_state.json` |
| `PUBLISHER_BACKEND` | Shared | Podcast syndication backend | `internet_archive` |
| `GITHUB_TOKEN` | Shared | Token for atomic `docs/` commits | `<github-pat>` |
| `GITHUB_PAGES_AUTO_PUSH` | Shared | Push RSS/dossier/VTT to GitHub Pages | `true` |
| `GROQ_API_KEY` | Shared | Optional free-tier Whisper VTT key | `gsk_...` |

Railway monitors service health via the `GET /health` endpoint configured in `railway.toml`.

---

### 3. Setting Up Standby Failover (Linux & Windows)

Configure `.env` on your fallback machine:

```env
NODE_ROLE=fallback
NODE_ID=my-desktop             # Unique identifier per node
NODE_PRIORITY=10               # Lower number = higher priority
API_TOKEN=<same-secret-as-railway>
PRIMARY_URL=https://<your-railway-app>.up.railway.app
PODBEAN_CLIENT_ID=<your-podbean-client-id>
PODBEAN_CLIENT_SECRET=<your-podbean-client-secret>
```

#### Linux (`systemd` user timer)

```bash
chmod +x scripts/install_linux_systemd.sh
./scripts/install_linux_systemd.sh

# Optional: include --with-standby to run the local HTTP peer server for Tailscale peer election
./scripts/install_linux_systemd.sh --with-standby
```

#### Windows (Task Scheduler)

Run in PowerShell from the repository root:

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\install_windows_task.ps1

# Optional: include -WithStandbyDaemon to run the local HTTP peer server at user logon
powershell -ExecutionPolicy Bypass -File .\scripts\install_windows_task.ps1 -WithStandbyDaemon
```

---

## CLI Reference

| Command | Purpose |
|---|---|
| `python -m src.cli doctor [--live]` | Validates `ffmpeg`, NotebookLM auth & cookie TTL, publisher, Telegram, Groq transcription, and node connectivity. |
| `python -m src.cli auth-check [--notify-ok] [--offline]` | Proactively checks NotebookLM cookie TTL & live RPC, alerting Telegram if expiring or invalid. |
| `python -m src.cli run-once [--show <id>] [--weekly\|--no-weekly] [--dry-run]` | Executes the podcast pipeline for today immediately (supports Sunday Weekly Synthesis override). |
| `python -m src.cli failover-check [--force]` | Queries Railway / peer nodes and executes locally if the primary missed its window. |
| `python -m src.cli sync-state` | Fetches and merges `story_arcs` and `episodes` from primary or peer nodes. |
| `python -m src.cli status` | Displays JSON status of today's run, storage usage, and active story arcs. |
| `python -m src.cli serve` | Runs the FastAPI server with scheduled runner, `22:00` auth checks, and peer sync endpoints. |
| `python -m src.cli topic-bank <fetch\|list\|simulate>` | Fetches, inspects, or simulates zero-reuse rotation for *Against The Grain* debate topics. |
| `python -m src.cli queue-custom --show against_the_grain --topic "..." --material-file notes.md` | Queues a freeform information dump as the next *Against The Grain* episode. |

### Queueing a custom Against the Grain episode

The debate show supports a persistent custom-episode queue. The queued material is stored in the show's SQLite state database, so it survives Railway cron restarts and is included in the existing Railway/fallback state synchronization. The next successful *Against the Grain* run consumes the oldest queued item instead of selecting a topic from the normal topic bank. If NotebookLM or publishing fails, the item remains queued for retry.

Queue material locally:

```bash
python -m src.cli queue-custom \
  --show against_the_grain \
  --topic "Your episode topic" \
  --material-file /path/to/information-dump.md
```

Or paste it through stdin:

```bash
cat /path/to/information-dump.md | python -m src.cli queue-custom \
  --show against_the_grain \
  --topic "Your episode topic" \
  --material-stdin
```

To place it directly on the Railway primary node, use the authenticated API endpoint:

```bash
python -m src.cli queue-custom \
  --show against_the_grain \
  --remote-url https://YOUR-RAILWAY-HOST \
  --topic "Your episode topic" \
  --material-file /path/to/information-dump.md \
  --api-token "$API_TOKEN"
```

Set `PODCAST_SHOW=against_the_grain` on the Railway Against the Grain service if its start command remains the generic `python -m src.cli run-once`. The queued item will then be used by the next scheduled run. Do not use the custom queue endpoint without `API_TOKEN` on a public Railway service.

---

## Configuration (`config.yaml`)

Customizable settings in [`config.yaml`](config.yaml):

- **Feeds & Weights**: Curated RSS sources categorized by National, Regional, International, Sports, and Tech with individual priority weightings.
- **Full-Article Extraction**: `enrich_top_clusters` (`12`) and `article_max_chars` (`1800`) enrich top stories with full article prose.
- **Weekly Synthesis**: `weekly_synthesis_day: "sunday"` builds a 7-day "Week in Review" synthesis episode using `weekly_audio_length: "long"`.
- **Story Arcs & Clustering**: Adjustable similarity thresholds (`cluster_similarity_threshold: 0.22`) and stale arc retention limits (`stale_arc_days: 7`).
- **Proactive Auth Check**: `auth_check_time: "22:00"` and `auth_warn_hours: 48` control evening cookie expiration warnings.
- **Audio Styling**: Selectable formats (`deep-dive`, `brief`, `critique`, `debate`), target LUFS (`-16.0`), and intro/outro jingle paths.

---

## License

This project is licensed under the [MIT License](https://opensource.org/licenses/MIT).
