import asyncio
import logging

from telegram.ext import Application, ApplicationBuilder, CommandHandler, MessageHandler, filters

from app.settings import Settings, load_settings
from services.cleanup import CleanupService
from services.downloader import VideoDownloader
from services.queue import DownloadQueue
from utils.health import HealthState
from utils.logging import configure_logging
from utils.rate_limiter import RateLimiter
from utils.url import is_supported_url

logger = logging.getLogger(__name__)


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
        position = await queue.enqueue(update, context, url)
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
    await queue.start(application)
    health_state.ready = True
    logger.info("Bot initialized")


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
