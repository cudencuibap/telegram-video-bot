import asyncio
import json
import logging
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Literal
from urllib.parse import urlparse
from uuid import uuid4

from app.settings import Settings
from services.ffmpeg_utils import (
    FfmpegError,
    android_safe_mp4,
    crop_margins_mp4,
    crop_mp4,
    delogo_mp4,
    probe_video,
    strip_mp4_copy,
    trim_copy_mp4,
    trim_reencode_mp4,
)
from services.watermark import WatermarkDetector

logger = logging.getLogger(__name__)

PROGRESS_RE = re.compile(r"\[download\]\s+(?P<percent>\d+(?:\.\d+)?)%")
DownloadMode = Literal["normal", "clean", "cleanforce"]
FACEBOOK_BLOCKED_ERROR = "Facebook extraction blocked or login required"
DESKTOP_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/145.0.0.0 Safari/537.36"
)


@dataclass(frozen=True)
class DownloadResult:
    path: Path
    title: str | None = None


@dataclass(frozen=True)
class TrimSpec:
    start: str
    end: str
    duration: str


@dataclass(frozen=True)
class YtdlpAttempt:
    name: str
    extractor_args: str | None = None
    force_generic: bool = False


@dataclass(frozen=True)
class YtdlpRun:
    return_code: int
    stdout_lines: list[str]
    stderr_lines: list[str]

    @property
    def output_lines(self) -> list[str]:
        return [*self.stdout_lines, *self.stderr_lines]


class DownloadError(RuntimeError):
    pass


class VideoDownloader:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.watermark_detector = WatermarkDetector(settings)

    async def download(
        self,
        url: str,
        progress_callback,
        mode: DownloadMode = "normal",
        trim: TrimSpec | None = None,
    ) -> DownloadResult:
        uid = uuid4().hex
        output_template = str(self.settings.download_dir / f"{uid}.%(ext)s")
        expected_path = self.settings.download_dir / f"{uid}.mp4"
        effective_mode: DownloadMode = "clean" if self.settings.clean_mode_default and mode == "normal" else mode
        is_facebook = self._is_facebook_url(url)
        is_youtube = self._is_youtube_url(url)
        run: YtdlpRun | None = None
        downloaded = False

        for attempt in self._ytdlp_attempts(is_facebook):
            self._cleanup_attempt_files(uid)
            cmd = self._build_ytdlp_command(url, output_template, effective_mode, attempt, is_facebook, is_youtube)
            logger.info("Starting %s download via extractor=%s: %s", effective_mode, attempt.name, url)
            run = await self._run_ytdlp(cmd, progress_callback)
            self._log_ytdlp_run(attempt, run)

            final_path = expected_path if expected_path.exists() else self._find_output_file(uid)
            if run.return_code == 0 and final_path and final_path.exists():
                downloaded = True
                break

            if not is_facebook:
                details = "\n".join(run.stderr_lines[-10:] or run.output_lines[-10:])
                logger.warning("yt-dlp failed with code %s: %s", run.return_code, details)
                raise DownloadError(self._friendly_error(details))

            if self._facebook_no_formats(run):
                logger.warning("Facebook extractor=%s returned no formats", attempt.name)
            else:
                tail = "\n".join(run.stderr_lines[-10:] or run.output_lines[-10:])
                logger.warning("Facebook extractor=%s failed with code %s: %s", attempt.name, run.return_code, tail)

        if run is None:
            raise DownloadError("Could not download this video. Please try another link.")
        if not downloaded:
            if is_facebook and self._facebook_no_formats(run):
                raise DownloadError(FACEBOOK_BLOCKED_ERROR)
            details = "\n".join(run.stderr_lines[-10:] or run.output_lines[-10:])
            raise DownloadError(self._friendly_error(details))

        self._log_selected_format(run.output_lines)

        final_path = expected_path if expected_path.exists() else self._find_output_file(uid)
        if not final_path or not final_path.exists():
            if is_facebook:
                raise DownloadError(FACEBOOK_BLOCKED_ERROR)
            raise DownloadError("Download completed but no output file was created")

        if trim and effective_mode == "cleanforce":
            final_path = await self._trim_copy_with_fallback(final_path, self.settings.download_dir / f"{uid}.trim.mp4", trim)
            final_path = await self._finalize_clean_output(final_path, uid, effective_mode, copy_when_no_filters=True)
        elif trim:
            final_path = await self._trim_copy_with_fallback(final_path, self.settings.download_dir / f"{uid}.trim.mp4", trim)
            if effective_mode == "clean":
                stripped_path = await strip_mp4_copy(final_path, self.settings.download_dir / f"{uid}.clean.mp4")
                self._cleanup_intermediate(final_path, stripped_path)
                final_path = stripped_path
        elif effective_mode in {"clean", "cleanforce"}:
            final_path = await self._finalize_clean_output(final_path, uid, effective_mode)

        logger.info("Download complete: %s", final_path)
        return DownloadResult(path=final_path)

    def _build_ytdlp_command(
        self,
        url: str,
        output_template: str,
        mode: DownloadMode,
        attempt: YtdlpAttempt,
        is_facebook: bool,
        is_youtube: bool,
    ) -> list[str]:
        format_selector = (
            "bv*[ext=mp4][vcodec^=avc1]+ba[ext=m4a][acodec^=mp4a]/"
            "bv*[vcodec^=avc1]+ba[acodec^=mp4a]/"
            "b[ext=mp4][vcodec^=avc1]/b[ext=mp4]/best"
        )
        cmd = [
            "yt-dlp",
            "--newline",
            "--no-playlist",
            "--no-part",
            "--user-agent",
            DESKTOP_USER_AGENT,
            "--restrict-filenames",
            "--trim-filenames",
            "180",
            "--max-filesize",
            self.settings.download_max_filesize,
            "-f",
            format_selector,
            "-S",
            "codec:avc:m4a,ext:mp4:m4a,res,br",
            "--merge-output-format",
            self.settings.output_format,
            "--recode-video",
            self.settings.output_format,
            "--print",
            "before_dl:AVAILABLE_FORMATS:%(formats)j",
            "--print",
            "after_move:SELECTED_FORMAT:%(format_id)s %(ext)s %(vcodec)s %(acodec)s %(resolution)s",
            "--postprocessor-args",
            (
                "ffmpeg:-movflags +faststart "
                f"-c:v {self.settings.video_codec} -preset {self.settings.ffmpeg_preset} "
                f"-crf {self.settings.crf} -pix_fmt yuv420p -c:a {self.settings.audio_codec}"
            ),
            "-o",
            output_template,
            url,
        ]
        if is_youtube:
            cmd[1:1] = self._youtube_ytdlp_args()
        if is_facebook:
            facebook_args = ["--impersonate", "chrome"]
            if attempt.extractor_args:
                facebook_args.extend(["--extractor-args", attempt.extractor_args])
            if attempt.force_generic:
                facebook_args.append("--force-generic-extractor")
            cookies_path = self.settings.facebook_cookies_path
            if cookies_path.exists():
                logger.info("Using Facebook cookies: %s", cookies_path)
                facebook_args.extend(["--cookies", str(cookies_path)])
            else:
                logger.info("Facebook cookies not found at %s; continuing without cookies", cookies_path)
            cmd[1:1] = facebook_args
        if mode in {"clean", "cleanforce"}:
            cmd[1:1] = [
                "--no-write-subs",
                "--no-write-auto-subs",
                "--no-embed-subs",
                "--no-embed-metadata",
                "--no-embed-thumbnail",
                "--no-write-thumbnail",
                "--remove-chapters",
                ".*",
            ]
        return cmd

    def _youtube_ytdlp_args(self) -> list[str]:
        args = [
            "--js-runtimes",
            "node",
            "--remote-components",
            "ejs:github",
        ]
        cookies_path = self.settings.youtube_cookies_path
        if cookies_path.exists():
            logger.info("Using YouTube cookies: %s", cookies_path)
            args.extend(["--cookies", str(cookies_path)])
        else:
            logger.info("YouTube cookies not found at %s; continuing without cookies", cookies_path)
        return args

    async def _run_ytdlp(self, cmd: list[str], progress_callback) -> YtdlpRun:
        process = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            limit=1024*1024,
        )
        stdout_lines: list[str] = []
        stderr_lines: list[str] = []
        try:
            await asyncio.wait_for(
                asyncio.gather(
                    self._read_stream(process.stdout, stdout_lines, progress_callback, "stdout"),
                    self._read_stream(process.stderr, stderr_lines, progress_callback, "stderr"),
                ),
                timeout=self.settings.download_timeout_seconds,
            )
        except asyncio.TimeoutError as exc:
            process.kill()
            await process.wait()
            raise DownloadError("Download timed out") from exc

        return YtdlpRun(
            return_code=await process.wait(),
            stdout_lines=stdout_lines,
            stderr_lines=stderr_lines,
        )

    async def _read_stream(self, stream, output_lines: list[str], progress_callback, stream_name: str) -> None:
        assert stream is not None
        while True:
            line = await stream.readline()
            if not line:
                break
            text = line.decode("utf-8", errors="replace").strip()
            output_lines.append(text)
            if not text.startswith("AVAILABLE_FORMATS:"):
                logger.debug("yt-dlp %s: %s", stream_name, text)
            match = PROGRESS_RE.search(text)
            if match:
                await progress_callback(float(match.group("percent")))

    def _find_output_file(self, uid: str) -> Path | None:
        matches = sorted(self.settings.download_dir.glob(f"{uid}.*"))
        return matches[0] if matches else None

    async def _finalize_clean_output(
        self,
        path: Path,
        uid: str,
        mode: DownloadMode,
        copy_when_no_filters: bool = False,
    ) -> Path:
        clean_path = self.settings.download_dir / f"{uid}.clean.mp4"
        force_path = self.settings.download_dir / f"{uid}.cleanforce.mp4"
        crop_path = self.settings.download_dir / f"{uid}.crop.mp4"

        if mode == "clean":
            logger.info("Rendering clean Android-safe MP4 without subtitles or metadata")
            final_path = await android_safe_mp4(path, clean_path, self.settings)
            self._cleanup_intermediate(path, final_path)
            await self._log_final_size(final_path)
            return final_path

        if self.settings.social_clean_mode:
            social_path = self.settings.download_dir / f"{uid}.social-clean.mp4"
            detection = await self.watermark_detector.detect_social_clean(path)
            if detection.detected and detection.margins.has_crop() and self.settings.enable_crop_fallback:
                try:
                    logger.info(
                        "Social clean crop used: margins=%s top_overlay=%s watermark=%s",
                        detection.margins,
                        detection.top_overlay,
                        detection.watermark,
                    )
                    final_path = await crop_margins_mp4(path, social_path, detection.margins, self.settings)
                    self._cleanup_intermediate(path, final_path)
                    await self._log_final_size(final_path)
                    return final_path
                except FfmpegError:
                    logger.exception("ffmpeg social clean crop failed")

            logger.info("Social clean found no crop target; returning metadata-stripped MP4")
            final_path = await strip_mp4_copy(path, clean_path) if copy_when_no_filters else await android_safe_mp4(path, clean_path, self.settings)
            self._cleanup_intermediate(path, final_path)
            await self._log_final_size(final_path)
            return final_path

        detection = None
        if self.settings.auto_detect_watermark:
            detection = await self.watermark_detector.detect(path)
        else:
            logger.info("Automatic watermark detection disabled")

        if not detection or not detection.detected or detection.box is None:
            logger.info("Watermark detected: no; delogo skipped")
            final_path = await strip_mp4_copy(path, clean_path) if copy_when_no_filters else await android_safe_mp4(path, clean_path, self.settings)
            self._cleanup_intermediate(path, final_path)
            await self._log_final_size(final_path)
            return final_path

        logger.info("Watermark detected: yes; delogo coordinates used: %s", detection.box)
        if self.settings.enable_delogo:
            try:
                final_path = await delogo_mp4(path, force_path, detection.box, self.settings)
                logger.info("Fallback crop used: no")
                self._cleanup_intermediate(path, final_path)
                await self._log_final_size(final_path)
                return final_path
            except FfmpegError:
                logger.exception("ffmpeg delogo failed")

        if self.settings.enable_crop_fallback:
            try:
                final_path = await crop_mp4(path, crop_path, detection.box, self.settings)
                logger.info("Fallback crop used: yes")
                self._cleanup_intermediate(path, final_path)
                await self._log_final_size(final_path)
                return final_path
            except FfmpegError:
                logger.exception("ffmpeg crop fallback failed")

        logger.info("Fallback crop used: no; returning metadata-stripped MP4")
        final_path = await strip_mp4_copy(path, clean_path) if copy_when_no_filters else await android_safe_mp4(path, clean_path, self.settings)
        self._cleanup_intermediate(path, final_path)
        await self._log_final_size(final_path)
        return final_path

    async def _trim_copy_with_fallback(self, path: Path, output_path: Path, trim: TrimSpec) -> Path:
        try:
            logger.info("Trimming with stream copy: start=%s end=%s duration=%s", trim.start, trim.end, trim.duration)
            final_path = await trim_copy_mp4(path, output_path, trim.start, trim.duration)
            self._cleanup_intermediate(path, final_path)
            return final_path
        except FfmpegError:
            logger.info("ffmpeg stream-copy trim failed or produced no video; falling back to re-encode")
            self._cleanup_intermediate(output_path, path)
            reencode_path = output_path.with_name(f"{output_path.stem}.reencode{output_path.suffix}")
            final_path = await trim_reencode_mp4(path, reencode_path, trim.start, trim.duration, self.settings)
            self._cleanup_intermediate(path, final_path)
            return final_path

    def _cleanup_intermediate(self, source: Path, final_path: Path) -> None:
        if source != final_path and source.exists():
            try:
                source.unlink()
            except OSError:
                logger.debug("Failed to remove intermediate file: %s", source, exc_info=True)

    async def _log_final_size(self, path: Path) -> None:
        try:
            info = await probe_video(path)
            logger.info("Final render size: %sx%s", info.width, info.height)
        except FfmpegError:
            logger.debug("Could not probe final render size: %s", path, exc_info=True)

    def _log_selected_format(self, output_lines: list[str]) -> None:
        for line in output_lines:
            if line.startswith("SELECTED_FORMAT:"):
                logger.info("Selected source format: %s", line.removeprefix("SELECTED_FORMAT:").strip())
                return
        logger.info("Selected source format: unavailable")

    def _log_ytdlp_run(self, attempt: YtdlpAttempt, run: YtdlpRun) -> None:
        logger.info("yt-dlp extractor used: %s", attempt.name)
        logger.info("Available formats count: %s", self._available_formats_count(run.output_lines))
        if run.stderr_lines:
            logger.info("Raw yt-dlp stderr:\n%s", "\n".join(run.stderr_lines))
        else:
            logger.info("Raw yt-dlp stderr: <empty>")

    def _available_formats_count(self, output_lines: list[str]) -> int:
        for line in output_lines:
            if not line.startswith("AVAILABLE_FORMATS:"):
                continue
            raw = line.removeprefix("AVAILABLE_FORMATS:").strip()
            try:
                formats = json.loads(raw)
            except json.JSONDecodeError:
                logger.debug("Could not parse yt-dlp formats JSON", exc_info=True)
                return 0
            return len(formats) if isinstance(formats, list) else 0
        return 0

    def _facebook_no_formats(self, run: YtdlpRun) -> bool:
        details = "\n".join(run.output_lines).lower()
        return (
            self._available_formats_count(run.output_lines) == 0
            or "requested format is not available" in details
            or "no video formats found" in details
            or "no formats found" in details
            or "selected source format: unavailable" in details
        )

    def _ytdlp_attempts(self, is_facebook: bool) -> tuple[YtdlpAttempt, ...]:
        if not is_facebook:
            return (YtdlpAttempt(name="default"),)
        return (
            YtdlpAttempt(name="facebook-android", extractor_args="facebook:client=android"),
            YtdlpAttempt(name="facebook-web", extractor_args="facebook:client=web"),
            YtdlpAttempt(name="generic", force_generic=True),
        )

    def _is_facebook_url(self, url: str) -> bool:
        host = (urlparse(url).hostname or "").lower()
        return host == "fb.watch" or host.endswith(".facebook.com") or host == "facebook.com"

    def _is_youtube_url(self, url: str) -> bool:
        host = (urlparse(url).hostname or "").lower()
        return host in {"youtube.com", "youtu.be"} or host.endswith(".youtube.com")

    def _cleanup_attempt_files(self, uid: str) -> None:
        for path in self.settings.download_dir.glob(f"{uid}.*"):
            try:
                path.unlink()
            except OSError:
                logger.debug("Failed to remove failed yt-dlp attempt output: %s", path, exc_info=True)

    def _friendly_error(self, details: str) -> str:
        lowered = details.lower()
        if "file is larger than max-filesize" in lowered:
            return "The video is too large for this bot."
        if "sign in to confirm" in lowered and "not a bot" in lowered:
            return "YouTube is asking for sign-in verification. Add or refresh youtube_cookies.txt, then try again."
        if "only images are available for download" in lowered:
            return "Only images are available for this link, so there is no video to download."
        if "requested format is not available" in lowered:
            return "The requested video format is not available. Try another video or lower quality source."
        if "challenge solving failed" in lowered:
            return "YouTube challenge solving failed. Make sure Node.js is installed and yt-dlp is up to date."
        if "unsupported url" in lowered:
            return "This link is not supported by the downloader."
        if "private" in lowered or "login" in lowered:
            return "This video is private or requires login."
        if "copyright" in lowered or "unavailable" in lowered:
            return "This video is unavailable."
        return "Could not download this video. Please try another link."
