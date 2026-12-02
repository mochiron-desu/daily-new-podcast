FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app \
    NODE_ROLE=primary \
    STORAGE_DIR=/app/storage

WORKDIR /app

RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg ca-certificates git \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY config.yaml shows.json main.py validate_feed.py ./
COPY configs ./configs
COPY topics ./topics
COPY assets ./assets
COPY docs ./docs
COPY src ./src

RUN mkdir -p /app/storage/dossiers /app/storage/prompts /app/storage/episodes /app/podcasts /app/docs/podcasts

EXPOSE 8787

CMD ["opentelemetry-instrument", "python", "-m", "src.cli", "run-once"]

