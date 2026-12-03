# Railway Free Tier & Cost Optimization Rules

1. **Stay Strictly Within Railway Free Tier Limits**
   - This project (`epicBotCoders`: `daily-news-podcast` and `against-the-grain`) runs on Railway's **Free Plan** (`$1.00/mo` included credit, **512 MB RAM** pod cap, 500 MB volume cap per service).
   - Every new feature, dependency, or background job added to this repository MUST be cost-optimized for the Railway Free Tier.

2. **Compute, Memory & Docker Image Discipline**
   - Keep services as `sleepApplication: true` cron jobs (`restartPolicyType: NEVER`). Never add always-on background daemons or extra Railway services unless explicitly requested.
   - Avoid heavy ML/NLP/scraping libraries (`faster-whisper`, `torch`, `playwright` browsers, `trafilatura`/`lxml` if stdlib suffices) that bloat Docker image builds or risk 512 MB RAM OOM kills (`exit 137`).
   - Prefer Python stdlib (`html.parser`, `json`, `sqlite3`, `xml.etree.ElementTree`) and already-installed packages (`httpx`, `ffmpeg`, `fpdf2`, `mutagen`) over adding new dependencies.
   - Offload heavy compute (audio generation, speech-to-text transcription) to free-tier external APIs (e.g., NotebookLM, Groq Whisper `whisper-large-v3-turbo` via `GROQ_API_KEY`) and keep upload payloads small (downsample large MP3s >18 MB to 16 kHz mono 48k before upload).

3. **Storage & Bandwidth Discipline**
   - Keep `STORAGE_CLEANUP_AFTER_PUBLISH=true` so ephemeral `.m4a`, `.mp3`, `.pdf`, `.md`, `.txt`, and `.vtt` artifacts are pruned from `/app/storage` after publishing.
   - Never commit MP3/M4A audio files to Git; host audio on Internet Archive and static RSS/dossiers/VTTs on GitHub Pages (`docs/`).

4. **Shared Environment Variables**
   - Project-wide credentials and settings (`GROQ_API_KEY`, `IA_ACCESS_KEY_ID`, `IA_SECRET_ACCESS_KEY`, `PUBLISHER_BACKEND`, `GITHUB_PAGES_BASE_URL`, `PODCAST_OWNER_EMAIL`) belong in **Railway Shared Variables** (`production` environment) and are referenced by each service as `${{shared.<VAR_NAME>}}` rather than duplicated per service.
