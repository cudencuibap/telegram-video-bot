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
- Private clean download mode with optional local ffmpeg delogo cleanup
- Graceful shutdown through `python-telegram-bot`

## Prerequisites

The Docker path is recommended — the image already bundles `ffmpeg`, `yt-dlp`, and Node.js, so you only need:

- **Docker Desktop** (or Docker Engine + Docker Compose v2) — Windows, macOS, or Linux.
- **Git** — to clone the repository.
- A **Telegram bot token** (see [Get a Telegram Bot Token](#get-a-telegram-bot-token)).

To run **without Docker** (local/native), you additionally need:

- **Python 3.11+**
- **ffmpeg** (must be on your `PATH`)
- **Node.js** (required for YouTube JavaScript challenge solving)

## Project Structure

```text
.
├── app/
│   ├── __init__.py
│   ├── healthcheck.py        # Docker healthcheck entrypoint
│   ├── main.py               # Bot wiring, command handlers
│   └── settings.py           # Environment-driven configuration
├── services/
│   ├── __init__.py
│   ├── cleanup.py            # Download artifact cleanup
│   ├── downloader.py         # yt-dlp orchestration + post-processing
│   ├── ffmpeg_utils.py       # ffmpeg/ffprobe wrappers (trim, crop, delogo)
│   ├── queue.py              # In-process bounded download queue
│   └── watermark.py          # OpenCV watermark/overlay detection
├── utils/
│   ├── __init__.py
│   ├── health.py
│   ├── logging.py
│   ├── rate_limiter.py
│   └── url.py
├── scripts/
│   ├── test_clean.sh         # Manual clean-download pipeline test
│   └── test_delogo.sh        # Manual delogo pipeline test
├── cookies/                  # Not tracked; you create this (see Cookies)
│   ├── facebook.txt
│   └── youtube_cookies.txt
├── downloads/
│   └── .gitkeep
├── .dockerignore
├── .env.example
├── .gitignore
├── bot.py
├── CLAUDE.md
├── docker-compose.yml
├── Dockerfile
├── LICENSE
├── README.md
└── requirements.txt
```

## Get a Telegram Bot Token

The bot needs a token issued by Telegram's official [@BotFather](https://t.me/BotFather):

1. Open Telegram and start a chat with **@BotFather**.
2. Send `/newbot`.
3. Choose a **display name** (e.g. `My Video Downloader`).
4. Choose a **username** ending in `bot` (e.g. `my_video_dl_bot`).
5. BotFather replies with a token like `123456789:AAExxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx`.
6. Copy that token — it goes into `TELEGRAM_BOT_TOKEN` in your `.env` (next section).

Keep the token secret. If it leaks, send `/revoke` to @BotFather to invalidate it and get a new one.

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

### Clean Download Mode

This bot is intended for private local use, not public SaaS operation. Clean mode first tries to obtain original clean source streams with `yt-dlp`; watermark cleanup is only attempted in `cleanforce` after the downloaded source already contains detected social UI or a static corner mark.

Commands:

```text
/dl URL
/dl clean URL
/dl cleanforce URL
/dl short URL START END
/dl short15 URL
/dl clip URL START END cleanforce
```

`/dl clean URL` disables subtitle downloads and embedding, disables embedded metadata and thumbnails, strips chapters, outputs MP4 only, and prefers H264/AVC video with M4A/AAC audio. The final local render is Android/iPhone compatible MP4 with H264, AAC, `yuv420p`, and fast-start metadata.

`/dl cleanforce URL` does the same clean download, then scans the top-left, top-right, bottom-left, and bottom-right corners with OpenCV. If a static watermark is detected and `ENABLE_DELOGO=true`, it runs ffmpeg `delogo` while preserving audio. If delogo fails and `ENABLE_CROP_FALLBACK=true`, it crops from the closest edge. It never upscales and never burns subtitles.

Set `SOCIAL_CLEAN_MODE=true` to make `cleanforce` return only the pure video content using minimal crop-first cleanup. In this profile the bot detects top reply/comment banners first, then corner logos/watermarks, crops 5-12% from the top only when a top overlay is found, and crops 2-5% from side edges for static corner marks. It preserves the center frame, avoids full-frame blur/delogo, and keeps the pixels undistorted.

Short clip commands trim before upload:

```text
/dl short URL 00:10 00:25
/dl short15 URL
/dl clip URL 00:10 00:25 cleanforce
```

`/dl short URL START END` exports only that timestamp range. `/dl short15 URL` exports the first 15 seconds. `/dl clip URL START END cleanforce` trims first, then applies the same cleanforce crop/delogo/social-clean behavior and strips metadata/subtitles. Trim-only jobs use ffmpeg stream copy for speed and audio sync; if copy fails, the bot falls back to H264/AAC re-encode. Jobs that apply crop or delogo re-encode with H264/AAC while preserving fps and aspect ratio.

Configuration:

```env
CLEAN_MODE_DEFAULT=false
SOCIAL_CLEAN_MODE=false
ENABLE_DELOGO=true
ENABLE_CROP_FALLBACK=true
AUTO_DETECT_WATERMARK=true
OUTPUT_FORMAT=mp4
VIDEO_CODEC=libx264
AUDIO_CODEC=aac
FFMPEG_PRESET=fast
CRF=23
WATERMARK_MIN_CONFIDENCE=0.58
WATERMARK_SCAN_SECONDS=12
WATERMARK_CORNER_RATIO=0.28
```

Clean mode logs the selected source format, whether social UI or a watermark was detected, crop margins or delogo coordinates, whether crop fallback was used, and the final render size.

### Cookies (strongly recommended for YouTube, often required for Facebook)

YouTube increasingly demands sign-in verification ("Sign in to confirm you're not a bot"), and Facebook frequently blocks anonymous extraction. Providing browser cookies fixes both. The bot reads them from a `cookies/` directory that is **not** committed to Git, so you must create it yourself.

**1. Create the directory and files before starting the bot.**

The Docker Compose file mounts `./cookies` into the container, so the directory must exist. Create it plus empty placeholder files (yt-dlp simply skips a missing/empty file, so this is safe):

```bash
# macOS / Linux
mkdir -p cookies
touch cookies/youtube_cookies.txt cookies/facebook.txt
```

```powershell
# Windows PowerShell
New-Item -ItemType Directory -Force cookies | Out-Null
New-Item -ItemType File -Force cookies/youtube_cookies.txt, cookies/facebook.txt | Out-Null
```

**2. Export your cookies in Netscape `cookies.txt` format.**

The easiest way is the **"Get cookies.txt LOCALLY"** browser extension (open-source, exports locally without sending data anywhere):

- Chrome / Edge: install ["Get cookies.txt LOCALLY"](https://chromewebstore.google.com/detail/get-cookiestxt-locally/cclelndahbckbenkjhflpdbgdldlbecc) from the Chrome Web Store.
- Firefox: install the equivalent "cookies.txt" add-on from Firefox Add-ons.

Then:

1. Log in to **youtube.com** (and/or **facebook.com**) in that browser.
2. Open the site, click the extension, and choose **Export** for the current site.
3. Save/replace the file as `cookies/youtube_cookies.txt` (and `cookies/facebook.txt`).

**3. That's it.** On startup the bot logs whether `yt-dlp`, `node`, and the cookies files were found. Inside the container the paths are `/app/cookies/youtube_cookies.txt` and `/app/cookies/facebook.txt` (set via `YOUTUBE_COOKIES_PATH` / `FACEBOOK_COOKIES_PATH`); you only deal with the `cookies/` directory on the host.

YouTube downloads also use `yt-dlp` with Node.js runtime support and GitHub-hosted EJS remote components. For Facebook the downloader additionally uses Chrome impersonation, a desktop user-agent, and Android/Web/generic extraction retries before returning `Facebook extraction blocked or login required`.

> Cookies expire. If YouTube or Facebook downloads start failing again, re-export and replace the files.

Helper scripts:

```bash
scripts/test_clean.sh "https://example.com/video"
scripts/test_delogo.sh downloads/input.mp4 10 10 120 60
```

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

Install Python 3.11+, `ffmpeg`, Node.js, and dependencies:

```bash
pip install -r requirements.txt
python bot.py
```

On Windows, install `ffmpeg` and make sure it is available on `PATH`.

## Troubleshooting

### `[Errno 21] Is a directory: '/app/cookies/youtube_cookies.txt'`

yt-dlp is seeing the cookies path as a directory instead of a file. This happens on Docker Desktop for Windows when a single-file bind mount is mis-mapped, or when the host file does not exist and Docker auto-creates a directory in its place.

Fix:

1. Make sure the host file is a real file: `cookies/youtube_cookies.txt` (see [Cookies](#cookies-strongly-recommended-for-youtube-often-required-for-facebook)).
2. Recreate the container so the corrected mount takes effect:

   ```bash
   docker compose down
   docker compose up -d
   ```

This project already mounts the whole `cookies/` directory (`./cookies:/app/cookies`) rather than individual files to avoid this. Do not switch back to per-file mounts.

### YouTube: "Sign in to confirm you're not a bot" / sign-in required

YouTube is asking for authentication. Provide fresh YouTube cookies:

1. Re-export `cookies/youtube_cookies.txt` while logged in to youtube.com (see [Cookies](#cookies-strongly-recommended-for-youtube-often-required-for-facebook)).
2. Restart the bot: `docker compose restart` (or rerun `python bot.py` locally).

If it still fails, your cookies likely expired — export them again. Also confirm `node` is available (startup logs report it); it is required for YouTube challenge solving.

### `Facebook extraction blocked or login required`

Facebook blocked anonymous extraction. This almost always means cookies are missing or stale:

1. Provide/refresh `cookies/facebook.txt` while logged in to facebook.com.
2. Restart the bot.

Note that some Facebook videos are private or region-locked and cannot be downloaded even with valid cookies.

## VPS Deployment

1. Install Docker and Docker Compose.
2. Clone or copy the project to the server.
3. Create `.env` from `.env.example`.
4. Run `docker compose up -d --build`.
5. Check `docker compose ps` and `docker compose logs -f`.

The container uses `restart: unless-stopped`, a mounted `downloads/` directory, and a Docker healthcheck.

## Scaling Notes

The current queue is intentionally in-process for simple VPS deployment. The service boundaries are ready for a future external queue by replacing `services/queue.py` with Redis, Celery, RQ, or another worker backend while keeping the downloader and cleanup services isolated.
