import asyncio
import logging
import re
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from app.settings import Settings

logger = logging.getLogger(__name__)

PROGRESS_RE = re.compile(r"\[download\]\s+(?P<percent>\d+(?:\.\d+)?)%")


@dataclass(frozen=True)
class DownloadResult:
    path: Path
    title: str | None = None


class DownloadError(RuntimeError):
    pass


class VideoDownloader:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    async def download(self, url: str, progress_callback) -> DownloadResult:
        uid = uuid4().hex
        output_template = str(self.settings.download_dir / f"{uid}.%(ext)s")
        expected_path = self.settings.download_dir / f"{uid}.mp4"

        cmd = [
            "yt-dlp",
            "--newline",
            "--no-playlist",
            "--no-part",
            "--restrict-filenames",
            "--trim-filenames",
            "180",
            "--max-filesize",
            self.settings.download_max_filesize,
            "-f",
            "bv*[ext=mp4][vcodec^=avc1]+ba[ext=m4a][acodec^=mp4a]/b[ext=mp4][vcodec^=avc1]/b[ext=mp4]/best",
            "--merge-output-format",
            "mp4",
            "--recode-video",
            "mp4",
            "--postprocessor-args",
            "ffmpeg:-movflags +faststart -c:v libx264 -preset veryfast -pix_fmt yuv420p -c:a aac",
            "-o",
            output_template,
            url,
        ]

        logger.info("Starting download: %s", url)
        process = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )

        output_lines: list[str] = []
        try:
            await asyncio.wait_for(
                self._read_progress(process, output_lines, progress_callback),
                timeout=self.settings.download_timeout_seconds,
            )
        except asyncio.TimeoutError as exc:
            process.kill()
            await process.wait()
            raise DownloadError("Download timed out") from exc

        return_code = await process.wait()
        if return_code != 0:
            tail = "\n".join(output_lines[-10:])
            logger.warning("yt-dlp failed with code %s: %s", return_code, tail)
            raise DownloadError(self._friendly_error(tail))

        final_path = expected_path if expected_path.exists() else self._find_output_file(uid)
        if not final_path or not final_path.exists():
            raise DownloadError("Download completed but no output file was created")

        logger.info("Download complete: %s", final_path)
        return DownloadResult(path=final_path)

    async def _read_progress(self, process, output_lines: list[str], progress_callback) -> None:
        assert process.stdout is not None
        while True:
            line = await process.stdout.readline()
            if not line:
                break
            text = line.decode("utf-8", errors="replace").strip()
            output_lines.append(text)
            logger.debug("yt-dlp: %s", text)
            match = PROGRESS_RE.search(text)
            if match:
                await progress_callback(float(match.group("percent")))

    def _find_output_file(self, uid: str) -> Path | None:
        matches = sorted(self.settings.download_dir.glob(f"{uid}.*"))
        return matches[0] if matches else None

    def _friendly_error(self, details: str) -> str:
        lowered = details.lower()
        if "file is larger than max-filesize" in lowered:
            return "The video is too large for this bot."
        if "unsupported url" in lowered:
            return "This link is not supported by the downloader."
        if "private" in lowered or "login" in lowered:
            return "This video is private or requires login."
        if "copyright" in lowered or "unavailable" in lowered:
            return "This video is unavailable."
        return "Could not download this video. Please try another link."
