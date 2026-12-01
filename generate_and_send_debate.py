import asyncio
import logging
import os
import sys
import uuid
import yaml
import urllib.request
from datetime import date
from pathlib import Path

# Add project root to sys.path
BASE_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE_DIR))

from src.config import load_config
from src.harvester.debate_dossier import build_debate_dossier
from src.harvester.topic_engine import load_topic_from_dict
from src.memory.debate_prompt import build_debate_prompt
from src.processor import master_episode_audio
from src.producer import generate_ephemeral_audio

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
logger = logging.getLogger("debate_generator")

async def main():
    logger.info("Initializing debate generation without publishing...")
    
    # 1. Load config for against_the_grain
    cfg = load_config(base_dir=BASE_DIR, show="against_the_grain")
    
    # 2. Load the specific topic
    topic_yaml = BASE_DIR / "topics" / "feminism" / "reparative-chivalry-vs-symmetric-egalitarianism.yaml"
    if not topic_yaml.exists():
        logger.error(f"Topic file not found: {topic_yaml}")
        sys.exit(1)
        
    with open(topic_yaml, "r", encoding="utf-8") as f:
        data = yaml.safe_load(f)
    topic = load_topic_from_dict(data)
    logger.info(f"Loaded topic: '{topic.title}' (ID: {topic.id})")
    
    today = date.today()
    date_str = today.isoformat()
    episode_title = f"{cfg.podcast.show_title}: {topic.title} ({today.strftime('%b %d, %Y')})"
    
    # 3. Build dossier (PDF + MD)
    logger.info("Building debate dossier...")
    dossier = build_debate_dossier(
        topic=topic,
        episode_date=today,
        show_title=cfg.podcast.show_title,
        dossiers_dir=cfg.storage.dossiers_dir,
    )
    logger.info(f"Dossier PDF created at: {dossier.pdf_path}")
    
    # 4. Build prompt
    logger.info("Building debate prompt instructions...")
    prompt_text, prompt_path = build_debate_prompt(
        episode_date=today,
        show_title=cfg.podcast.show_title,
        topic=topic,
        prompts_dir=cfg.storage.prompts_dir,
        audio_format=cfg.podcast.audio_format,
        audio_length=cfg.podcast.audio_length,
    )
    logger.info(f"Prompt instructions persisted at: {prompt_path}")
    
    # 5. Generate audio via ephemeral NotebookLM
    raw_m4a = cfg.storage.episodes_dir / f"{date_str}_{topic.id}_raw.m4a"
    final_mp3 = cfg.storage.episodes_dir / f"{date_str}_{topic.id}_mastered.mp3"
    
    logger.info(f"Triggering NotebookLM audio synthesis (format: {cfg.podcast.audio_format}, length: {cfg.podcast.audio_length})...")
    await generate_ephemeral_audio(
        episode_date=today,
        dossier_path=dossier.pdf_path,
        prompt_text=prompt_text,
        output_audio_path=raw_m4a,
        notebooklm_cfg=cfg.notebooklm,
        podcast_cfg=cfg.podcast,
        storage_root=cfg.storage.root,
        prefer_writable_seed=(cfg.failover.node_role == "primary"),
    )
    
    if not raw_m4a.exists():
        logger.error("Raw audio file was not produced by NotebookLM.")
        sys.exit(1)
        
    raw_kb = raw_m4a.stat().st_size // 1024
    logger.info(f"Raw NotebookLM audio downloaded successfully ({raw_kb} KB).")
    
    # 6. Master audio via FFmpeg
    logger.info("Mastering broadcast audio (EBU R128 loudness normalization and intro/outro jingles)...")
    mastered = master_episode_audio(
        raw_audio_path=raw_m4a,
        output_mp3_path=final_mp3,
        episode_title=episode_title,
        episode_date=today,
        podcast_cfg=cfg.podcast,
        ffmpeg_bin=cfg.ffmpeg_bin,
    )
    raw_m4a.unlink(missing_ok=True)
    mp3_kb = mastered.stat().st_size // 1024
    logger.info(f"Mastered MP3 produced successfully ({mp3_kb} KB) at: {mastered}")
    
    # 7. Send audio file to Telegram
    logger.info("Sending mastered MP3 to Telegram...")
    tg_env = Path("/home/surajwork/Coding/misc/telegram-antigravity-connector/.env")
    token = None
    chat_id = None
    if tg_env.exists():
        with open(tg_env) as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    if k.strip() == "TELEGRAM_BOT_TOKEN":
                        token = v.strip().strip("'\"")
                    elif k.strip() == "TELEGRAM_CHAT_ID":
                        chat_id = v.strip().strip("'\"")
                        
    if not token or not chat_id:
        logger.error("Telegram credentials could not be loaded from connector .env")
        sys.exit(1)
        
    boundary = uuid.uuid4().hex
    headers = {"Content-Type": f"multipart/form-data; boundary={boundary}"}
    
    with open(mastered, "rb") as f:
        audio_bytes = f.read()
        
    caption = f"🎙️ Against the Grain Debate: {topic.title}\n\nQ: {topic.question}"
    
    body = bytearray()
    # chat_id
    body.extend(f"--{boundary}\r\n".encode("utf-8"))
    body.extend(f'Content-Disposition: form-data; name="chat_id"\r\n\r\n{chat_id}\r\n'.encode("utf-8"))
    # caption
    body.extend(f"--{boundary}\r\n".encode("utf-8"))
    body.extend(f'Content-Disposition: form-data; name="caption"\r\n\r\n{caption}\r\n'.encode("utf-8"))
    # title
    body.extend(f"--{boundary}\r\n".encode("utf-8"))
    body.extend(f'Content-Disposition: form-data; name="title"\r\n\r\n{topic.title}\r\n'.encode("utf-8"))
    # performer
    body.extend(f"--{boundary}\r\n".encode("utf-8"))
    body.extend(f'Content-Disposition: form-data; name="performer"\r\n\r\nAgainst the Grain\r\n'.encode("utf-8"))
    # audio file
    body.extend(f"--{boundary}\r\n".encode("utf-8"))
    body.extend(f'Content-Disposition: form-data; name="audio"; filename="{mastered.name}"\r\n'.encode("utf-8"))
    body.extend(b"Content-Type: audio/mpeg\r\n\r\n")
    body.extend(audio_bytes)
    body.extend(b"\r\n")
    body.extend(f"--{boundary}--\r\n".encode("utf-8"))
    
    req = urllib.request.Request(f"https://api.telegram.org/bot{token}/sendAudio", data=body, headers=headers)
    with urllib.request.urlopen(req, timeout=60) as resp:
        res = resp.read().decode("utf-8")
        logger.info(f"Telegram sendAudio response: {res[:100]}")
        
    logger.info("Process completed successfully! Audio delivered to Telegram without external publishing.")

if __name__ == "__main__":
    asyncio.run(main())
