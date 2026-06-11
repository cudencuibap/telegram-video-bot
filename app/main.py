import asyncio
import logging
import re
import shutil
import subprocess

from telegram.ext import Application, ApplicationBuilder, CommandHandler, MessageHandler, filters

from app.settings import Settings, load_settings
from services.cleanup import CleanupService
from services.downloader import TrimSpec, VideoDownloader
from services.queue import DownloadQueue
from utils.health import HealthState
from utils.logging import configure_logging
from utils.rate_limiter import RateLimiter
from utils.url import is_supported_url

logger = logging.getLogger(__name__)
TIMESTAMP_RE = re.compile(r"^(?:(\d{1,2}):)?\d{1,2}:\d{1,2}(?:\.\d{1,3})?$|^\d+(?:\.\d{1,3})?$")


async def start(update, context) -> None:
    await update.message.reply_text(
        "Send a video link from YouTube, TikTok, Facebook Reels, Instagram, or X/Twitter."
    )


async def health(update, context) -> None:
    health_state: HealthState = context.application.bot_data["health"]
    queue: DownloadQueue = context.application.bot_data["queue"]
    status = "ok" if health_state.ready else "starting"
    await update.message.reply_text(f"Health: {status}\nQueue: {queue.size}/{queue.max_size}")


async def handle_message(update, context) -> None:
    message = update.effective_message
    if not message or not message.text:
        return

    url = message.text.strip()
    if not url.startswith(("http://", "https://")):
        return

    await enqueue_download(update, context, url, "normal")


async def dl(update, context) -> None:
    message = update.effective_message
    if not message:
        return

    args = list(context.args or [])
    if not args:
        await message.reply_text(_dl_usage())
        return

    mode = "normal"
    trim = None
    command = args.pop(0)
    command_lower = command.lower()

    if command_lower in {"clean", "cleanforce"}:
        mode = command_lower
        if not args:
            await message.reply_text(_dl_usage())
            return
        url = args.pop(0).strip()
    elif command_lower == "short":
        if len(args) < 3:
            await message.reply_text("Usage: /dl short URL START END")
            return
        url = args.pop(0).strip()
        trim = _parse_trim(args.pop(0), args.pop(0))
        if not trim:
            await message.reply_text("Invalid timestamps. Use START before END, for example: 00:10 00:25")
            return
    elif command_lower == "short15":
        if not args:
            await message.reply_text("Usage: /dl short15 URL")
            return
        url = args.pop(0).strip()
        trim = _build_trim(0.0, 15.0)
    elif command_lower == "clip":
        if len(args) < 3:
            await message.reply_text("Usage: /dl clip URL START END [clean|cleanforce]")
            return
        url = args.pop(0).strip()
        trim = _parse_trim(args.pop(0), args.pop(0))
        if not trim:
            await message.reply_text("Invalid timestamps. Use START before END, for example: 00:10 00:25")
            return
        if args and args[0].lower() in {"clean", "cleanforce"}:
            mode = args.pop(0).lower()
    else:
        url = command.strip()

    if args:
        await message.reply_text(_dl_usage())
        return

    await enqueue_download(update, context, url, mode, trim)


def _dl_usage() -> str:
    return (
        "Usage: /dl URL, /dl clean URL, /dl cleanforce URL, "
        "/dl short URL START END, /dl short15 URL, or /dl clip URL START END [cleanforce]"
    )


def _parse_trim(start: str, end: str) -> TrimSpec | None:
    start_seconds = _timestamp_to_seconds(start)
    end_seconds = _timestamp_to_seconds(end)
    if start_seconds is None or end_seconds is None or start_seconds < 0 or end_seconds <= start_seconds:
        return None
    return _build_trim(start_seconds, end_seconds)


def _build_trim(start_seconds: float, end_seconds: float) -> TrimSpec:
    return TrimSpec(
        start=_format_timestamp(start_seconds),
        end=_format_timestamp(end_seconds),
        duration=_format_timestamp(end_seconds - start_seconds),
    )


def _timestamp_to_seconds(value: str) -> float | None:
    value = value.strip()
    if not TIMESTAMP_RE.match(value):
        return None
    if ":" not in value:
        return float(value)
    parts = [float(part) for part in value.split(":")]
    if len(parts) == 2:
        minutes, seconds = parts
        hours = 0.0
    elif len(parts) == 3:
        hours, minutes, seconds = parts
    else:
        return None
    if minutes >= 60 or seconds >= 60:
        return None
    return hours * 3600 + minutes * 60 + seconds


def _format_timestamp(seconds: float) -> str:
    milliseconds = int(round(seconds * 1000))
    total_seconds, millis = divmod(milliseconds, 1000)
    minutes, sec = divmod(total_seconds, 60)
    hours, minute = divmod(minutes, 60)
    return f"{hours:02d}:{minute:02d}:{sec:02d}.{millis:03d}"


async def enqueue_download(update, context, url: str, mode: str, trim: TrimSpec | None = None) -> None:
    message = update.effective_message
    if not message:
        return

    settings: Settings = context.application.bot_data["settings"]
    rate_limiter: RateLimiter = context.application.bot_data["rate_limiter"]
    queue: DownloadQueue = context.application.bot_data["queue"]

    user_id = update.effective_user.id if update.effective_user else 0
    if not rate_limiter.allow(user_id):
        await message.reply_text("Too many requests. Please wait a bit and try again.")
        return

    if not is_supported_url(url, settings.supported_domains):
        await message.reply_text(
            "Unsupported link. Send a URL from YouTube, TikTok, Facebook Reels, Instagram, or X/Twitter."
        )
        return

    try:
        position = await queue.enqueue(update, context, url, mode, trim)
    except asyncio.QueueFull:
        await message.reply_text("The download queue is full. Please try again shortly.")
        return

    await message.reply_text(f"Queued for download. Position: {position}")


async def post_init(application: Application) -> None:
    settings: Settings = application.bot_data["settings"]
    cleanup: CleanupService = application.bot_data["cleanup"]
    queue: DownloadQueue = application.bot_data["queue"]
    health_state: HealthState = application.bot_data["health"]

    cleanup.ensure_download_dir()
    cleanup.cleanup_old_files(max_age_seconds=0)
    _run_startup_checks(settings)
    await queue.start(application)
    health_state.ready = True
    logger.info("Bot initialized")


def _run_startup_checks(settings: Settings) -> None:
    for binary, version_arg in (("yt-dlp", "--version"), ("node", "-v")):
        path = shutil.which(binary)
        if not path:
            raise RuntimeError(f"Missing required startup dependency: {binary}")
        version = _command_version(binary, version_arg)
        logger.info("Startup check passed: %s version %s found at %s", binary, version, path)

    cookies_path = settings.youtube_cookies_path
    if cookies_path.exists():
        logger.info("Startup check passed: YouTube cookies found at %s", cookies_path)
    else:
        logger.info("Startup check: YouTube cookies not found at %s; continuing without cookies", cookies_path)


def _command_version(binary: str, version_arg: str) -> str:
    try:
        result = subprocess.run(
            [binary, version_arg],
            check=True,
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired):
        logger.exception("Startup check failed while reading %s version", binary)
        raise RuntimeError(f"Could not read startup dependency version: {binary}") from None
    version_lines = (result.stdout or result.stderr).strip().splitlines()
    if not version_lines:
        raise RuntimeError(f"Startup dependency did not report a version: {binary}")
    return version_lines[0]


async def post_shutdown(application: Application) -> None:
    health_state: HealthState = application.bot_data["health"]
    queue: DownloadQueue = application.bot_data["queue"]
    cleanup: CleanupService = application.bot_data["cleanup"]

    health_state.ready = False
    await queue.stop()
    cleanup.cleanup_old_files(max_age_seconds=0)
    logger.info("Bot shutdown complete")


def build_application(settings: Settings) -> Application:
    configure_logging(settings.log_level)

    downloader = VideoDownloader(settings)
    cleanup = CleanupService(settings.download_dir)
    queue = DownloadQueue(
        downloader=downloader,
        cleanup=cleanup,
        max_size=settings.queue_max_size,
        worker_count=settings.queue_workers,
    )

    application = (
        ApplicationBuilder()
        .token(settings.telegram_bot_token)
        .connect_timeout(settings.telegram_connect_timeout)
        .read_timeout(settings.telegram_read_timeout)
        .write_timeout(settings.telegram_write_timeout)
        .post_init(post_init)
        .post_shutdown(post_shutdown)
        .build()
    )

    application.bot_data.update(
        {
            "settings": settings,
            "downloader": downloader,
            "cleanup": cleanup,
            "queue": queue,
            "rate_limiter": RateLimiter(settings.rate_limit_count, settings.rate_limit_window_seconds),
            "health": HealthState(),
        }
    )

    application.add_handler(CommandHandler("start", start))
    application.add_handler(CommandHandler("health", health))
    application.add_handler(CommandHandler("dl", dl))
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))
    return application


def main() -> None:
    settings = load_settings()
    application = build_application(settings)

    logger.info("Starting Telegram video downloader bot")
    application.run_polling(
        allowed_updates=["message"],
        drop_pending_updates=settings.drop_pending_updates,
    )
