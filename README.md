# Telegram Video Downloader Bot

Docker-first Telegram bot for downloading videos from YouTube, TikTok, Facebook Reels, Instagram, and X/Twitter through `yt-dlp`, then returning Telegram-compatible MP4 files.

## Features

- Docker Compose deployment
- Environment-only configuration
- Structured modules under `app/`, `services/`, and `utils/`
- Async `yt-dlp` subprocess execution
- In-process bounded download queue
- Per-user rate limiting
- Download progress feedback
- Automatic startup, per-job, and shutdown cleanup
- Healthcheck command for Docker
- H264/AAC MP4 output settings for Telegram compatibility
- Graceful shutdown through `python-telegram-bot`

## Project Structure

```text
.
├── app/
│   ├── __init__.py
│   ├── healthcheck.py
│   ├── main.py
│   └── settings.py
├── services/
│   ├── __init__.py
│   ├── cleanup.py
│   ├── downloader.py
│   └── queue.py
├── utils/
│   ├── __init__.py
│   ├── health.py
│   ├── logging.py
│   ├── rate_limiter.py
│   └── url.py
├── downloads/
│   └── .gitkeep
├── .dockerignore
├── .env.example
├── .gitignore
├── bot.py
├── docker-compose.yml
├── Dockerfile
├── README.md
└── requirements.txt
```

## Configuration

Create a `.env` file from the example:

```bash
cp .env.example .env
```

Set your Telegram token:

```env
TELEGRAM_BOT_TOKEN=123456:your-token
```

Do not commit `.env`. It is intentionally ignored by Git and Docker.

## Run With Docker Compose

```bash
docker compose up -d --build
docker compose logs -f telegram-video-bot
```

Stop the bot:

```bash
docker compose down
```

## Run Locally

Install Python 3.11+, `ffmpeg`, and dependencies:

```bash
pip install -r requirements.txt
python bot.py
```

On Windows, install `ffmpeg` and make sure it is available on `PATH`.

## VPS Deployment

1. Install Docker and Docker Compose.
2. Clone or copy the project to the server.
3. Create `.env` from `.env.example`.
4. Run `docker compose up -d --build`.
5. Check `docker compose ps` and `docker compose logs -f`.

The container uses `restart: unless-stopped`, a mounted `downloads/` directory, and a Docker healthcheck.

## Scaling Notes

The current queue is intentionally in-process for simple VPS deployment. The service boundaries are ready for a future external queue by replacing `services/queue.py` with Redis, Celery, RQ, or another worker backend while keeping the downloader and cleanup services isolated.
