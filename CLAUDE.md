# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Overview

Docker-first Telegram bot that downloads videos from YouTube, TikTok, Facebook Reels, Instagram, and X/Twitter via `yt-dlp`, then returns Telegram-compatible H264/AAC MP4 files. Intended for private local use, not public SaaS.

## Commands

```bash
# Run locally (needs Python 3.11+, ffmpeg, Node.js on PATH)
pip install -r requirements.txt
python bot.py

# Run with Docker Compose
docker compose up -d --build
docker compose logs -f telegram-video-bot
docker compose down

# Manual ffmpeg pipeline test helpers (bash; written for the container/Linux)
scripts/test_clean.sh "https://example.com/video"
scripts/test_delogo.sh downloads/input.mp4 10 10 120 60
```

There is **no test suite, linter, or formatter** configured. `app/healthcheck.py` is the Docker healthcheck (only verifies the `downloads/` dir exists), not a test runner.

Only `TELEGRAM_BOT_TOKEN` is required in `.env`. Every other setting has a default in `app/settings.py`. Copy `.env.example` to `.env` to start.

## Architecture

Entry point is `bot.py` → `app.main:main`. `build_application()` wires everything into `python-telegram-bot`'s `Application`, storing shared services in `application.bot_data` (settings, downloader, cleanup, queue, rate_limiter, health). Handlers pull dependencies out of `bot_data` rather than using globals.

Request flow:

1. **Handlers** (`app/main.py`) — `/dl` command parsing (modes + trim timestamps) and plain-URL messages. `enqueue_download()` applies rate limiting (`utils/rate_limiter.py`) and URL allowlist validation (`utils/url.py`) before enqueueing.
2. **Queue** (`services/queue.py`) — bounded in-process `asyncio.Queue` with N worker tasks (`QUEUE_WORKERS`). Workers own the full job lifecycle: progress messages, calling the downloader, uploading the video, and post-job cleanup. This is intentionally in-process; the service boundaries are designed so it can be swapped for Redis/Celery/RQ without touching the downloader or cleanup.
3. **Downloader** (`services/downloader.py`) — builds and runs `yt-dlp` as an async subprocess, streams stdout/stderr to parse progress (`PROGRESS_RE`) and selected/available formats, then post-processes via ffmpeg. This is the most complex file.
4. **ffmpeg utils** (`services/ffmpeg_utils.py`) — pure async wrappers around `ffmpeg`/`ffprobe` (probe, trim copy/re-encode, strip metadata, android-safe re-encode, delogo, crop). Defines the shared `Box` / `CropMargins` value types.
5. **Watermark detection** (`services/watermark.py`) — OpenCV (`cv2`) corner/overlay analysis run in a thread (`asyncio.to_thread`). Returns boxes/margins consumed by `ffmpeg_utils`.
6. **Cleanup** (`services/cleanup.py`) — removes per-job artifacts and stale files. Runs on startup, after each job, and on shutdown.

`utils/health.py` holds a tiny mutable `HealthState` flag flipped in `post_init`/`post_shutdown`.

### Download modes

Mode is `Literal["normal", "clean", "cleanforce"]`. The user-facing `/dl` subcommands (`clean`, `cleanforce`, `short`, `short15`, `clip`) map to a mode plus an optional `TrimSpec`. `CLEAN_MODE_DEFAULT=true` promotes `normal` to `clean`.

- **normal** — download + recode to MP4 only.
- **clean** — also strip subtitles/metadata/thumbnails/chapters, force H264/AAC, render android-safe MP4.
- **cleanforce** — clean, then attempt watermark removal. Branching in `_finalize_clean_output`:
  - If `SOCIAL_CLEAN_MODE=true`: crop-first — detect top reply/comment banners and corner logos, crop minimally, preserve center frame.
  - Otherwise: OpenCV corner scan → `delogo` (if `ENABLE_DELOGO`) → crop fallback (if `ENABLE_CROP_FALLBACK`) → metadata-strip-only as last resort.

Trim jobs use ffmpeg stream copy first and fall back to H264/AAC re-encode (`_trim_copy_with_fallback`).

### Per-platform yt-dlp handling

`download()` branches on the URL host:

- **Facebook** (`_is_facebook_url`) — tries multiple extractors in order (`_ytdlp_attempts`): `facebook:client=android`, `facebook:client=web`, then `--force-generic-extractor`, all with `--impersonate chrome` and a desktop UA. Uses `cookies/facebook.txt` if present. Returns `FACEBOOK_BLOCKED_ERROR` when all attempts yield no formats.
- **YouTube** (`_is_youtube_url`) — adds `--js-runtimes node --remote-components ejs:github` and YouTube cookies if present (`YOUTUBE_COOKIES_PATH`).
- Everything else uses a single default attempt; any failure raises immediately.

`_friendly_error()` maps known yt-dlp stderr substrings to user-facing messages — extend it there rather than parsing errors elsewhere.

## Conventions

- **Strictly typed and async.** Services take `Settings` in their constructor; new tunables go in the frozen `Settings` dataclass and `load_settings()` in `app/settings.py` (use the `_int`/`_bool`/`_float` helpers with validation), plus `.env.example`.
- **External tools are subprocesses, never libraries.** `yt-dlp`, `ffmpeg`, `ffprobe`, and `node` are invoked via `asyncio.create_subprocess_exec`. Startup (`_run_startup_checks`) hard-fails if `yt-dlp` or `node` is missing.
- **Errors:** raise `DownloadError` / `FfmpegError` for expected, user-surfaceable failures; let unexpected ones bubble to the worker's catch-all.
- **Temp files** live in `download_dir` keyed by a per-job `uuid4().hex` with stage suffixes (`.trim.mp4`, `.clean.mp4`, `.cleanforce.mp4`, etc.); always clean intermediates via `_cleanup_intermediate`.

## Environment notes

- `cookies/` and `scripts/` are untracked working dirs; `downloads/` is the artifact dir mounted into the container.
- `YOUTUBE_COOKIES_PATH` defaults to a Windows path (`C:\Users\Hp\youtube_cookies.txt`) for local runs but is overridden to `/app/cookies/youtube_cookies.txt` inside `docker-compose.yml`. `docker-compose.yml` bind-mounts the whole `cookies/` directory to `/app/cookies` (read-write), so both `facebook.txt` and `youtube_cookies.txt` land at their expected in-container paths.
- The Dockerfile installs the pre-release `yt-dlp[default]` and copies the `node` binary from a `node:lts` stage; OpenCV needs `libglib2.0-0`/`libgl1` (already in the image).

## Known issues

- **`[Errno 21] Is a directory: '/app/cookies/youtube_cookies.txt'`** — yt-dlp fails because the cookies path is a directory inside the container, not a file. Cause: bind-mounting *individual files* on Docker Desktop for Windows is unreliable — the Windows file-sharing layer often presents a single-file bind target as a directory. Fix (already applied): mount the whole `cookies/` directory (`./cookies:/app/cookies`) instead of each file, and `docker compose down && up -d` to drop any stale auto-created directory. Do not revert to per-file `type: bind` mounts. Don't use `:ro` on this mount — yt-dlp may rewrite the cookie jar after a download.
