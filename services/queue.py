import asyncio
import logging
import time
from dataclasses import dataclass
from pathlib import Path

from telegram.constants import ChatAction

from services.cleanup import CleanupService
from services.downloader import DownloadError, DownloadMode, TrimSpec, VideoDownloader

logger = logging.getLogger(__name__)


@dataclass
class DownloadJob:
    update: object
    context: object
    url: str
    mode: DownloadMode = "normal"
    trim: TrimSpec | None = None


class DownloadQueue:
    def __init__(
        self,
        downloader: VideoDownloader,
        cleanup: CleanupService,
        max_size: int,
        worker_count: int,
    ) -> None:
        self.downloader = downloader
        self.cleanup = cleanup
        self.max_size = max_size
        self.worker_count = worker_count
        self._queue: asyncio.Queue[DownloadJob] = asyncio.Queue(maxsize=max_size)
        self._workers: list[asyncio.Task] = []
        self._stopping = asyncio.Event()

    @property
    def size(self) -> int:
        return self._queue.qsize()

    async def enqueue(
        self,
        update,
        context,
        url: str,
        mode: DownloadMode = "normal",
        trim: TrimSpec | None = None,
    ) -> int:
        job = DownloadJob(update=update, context=context, url=url, mode=mode, trim=trim)
        self._queue.put_nowait(job)
        return self._queue.qsize()

    async def start(self, application) -> None:
        self._stopping.clear()
        self._workers = [
            asyncio.create_task(self._worker(index), name=f"download-worker-{index}")
            for index in range(self.worker_count)
        ]
        logger.info("Started %s download worker(s)", self.worker_count)

    async def stop(self) -> None:
        self._stopping.set()
        for worker in self._workers:
            worker.cancel()
        await asyncio.gather(*self._workers, return_exceptions=True)
        self._workers.clear()
        logger.info("Stopped download workers")

    async def _worker(self, index: int) -> None:
        logger.info("Download worker %s ready", index)
        while not self._stopping.is_set():
            try:
                job = await self._queue.get()
            except asyncio.CancelledError:
                break

            try:
                await self._process(job)
            except Exception:
                logger.exception("Unhandled download job failure")
            finally:
                self._queue.task_done()

    async def _process(self, job: DownloadJob) -> None:
        message = job.update.effective_message
        chat = job.update.effective_chat
        if not message or not chat:
            return

        settings = job.context.application.bot_data["settings"]
        progress_message = await message.reply_text("Downloading video: 0%")
        last_update = 0.0
        downloaded_path: Path | None = None

        async def on_progress(percent: float) -> None:
            nonlocal last_update
            now = time.monotonic()
            if now - last_update < settings.progress_update_interval_seconds and percent < 100:
                return
            last_update = now
            try:
                await progress_message.edit_text(f"Downloading video: {percent:.0f}%")
            except Exception:
                logger.debug("Failed to update progress message", exc_info=True)

        try:
            await job.context.bot.send_chat_action(chat_id=chat.id, action=ChatAction.UPLOAD_VIDEO)
            result = await self.downloader.download(job.url, on_progress, job.mode, job.trim)
            downloaded_path = result.path
            await progress_message.edit_text("Upload started.")
            with downloaded_path.open("rb") as video:
                await message.reply_video(video=video, caption="Done")
            await progress_message.delete()
        except DownloadError as exc:
            logger.info("Download failed: %s", exc)
            await progress_message.edit_text(f"Error: {exc}")
        except Exception:
            logger.exception("Failed to process download job")
            await progress_message.edit_text("Unexpected error while processing this video.")
        finally:
            if downloaded_path:
                self.cleanup.cleanup_file(downloaded_path)
            self.cleanup.cleanup_old_files(settings.cleanup_max_age_seconds)
