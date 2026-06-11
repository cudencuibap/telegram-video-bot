import asyncio
import json
import logging
from dataclasses import dataclass
from pathlib import Path

from app.settings import Settings

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class VideoInfo:
    width: int
    height: int
    duration: float | None = None


@dataclass(frozen=True)
class Box:
    x: int
    y: int
    width: int
    height: int


@dataclass(frozen=True)
class CropMargins:
    left: int = 0
    top: int = 0
    right: int = 0
    bottom: int = 0

    def has_crop(self) -> bool:
        return any((self.left, self.top, self.right, self.bottom))


class FfmpegError(RuntimeError):
    pass


async def probe_video(path: Path) -> VideoInfo:
    cmd = [
        "ffprobe",
        "-v",
        "error",
        "-select_streams",
        "v:0",
        "-show_entries",
        "stream=width,height,duration",
        "-of",
        "json",
        str(path),
    ]
    process = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await process.communicate()
    if process.returncode != 0:
        raise FfmpegError(stderr.decode("utf-8", errors="replace").strip() or "ffprobe failed")

    data = json.loads(stdout.decode("utf-8"))
    streams = data.get("streams") or []
    if not streams:
        raise FfmpegError("No video stream found")

    stream = streams[0]
    duration = stream.get("duration")
    return VideoInfo(
        width=int(stream["width"]),
        height=int(stream["height"]),
        duration=float(duration) if duration not in (None, "N/A") else None,
    )


async def android_safe_mp4(input_path: Path, output_path: Path, settings: Settings) -> Path:
    filters = "scale='trunc(iw/2)*2':'trunc(ih/2)*2',setsar=1"
    await _run_ffmpeg(
        [
            "ffmpeg",
            "-y",
            "-i",
            str(input_path),
            "-map",
            "0:v:0",
            "-map",
            "0:a?",
            "-map_metadata",
            "-1",
            "-map_chapters",
            "-1",
            "-sn",
            "-dn",
            "-vf",
            filters,
            "-c:v",
            settings.video_codec,
            "-preset",
            settings.ffmpeg_preset,
            "-crf",
            str(settings.crf),
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            settings.audio_codec,
            "-b:a",
            "128k",
            "-movflags",
            "+faststart",
            str(output_path),
        ]
    )
    await probe_video(output_path)
    return output_path


async def strip_mp4_copy(input_path: Path, output_path: Path) -> Path:
    await _run_ffmpeg(
        [
            "ffmpeg",
            "-y",
            "-i",
            str(input_path),
            "-map",
            "0:v:0",
            "-map",
            "0:a?",
            "-map_metadata",
            "-1",
            "-map_chapters",
            "-1",
            "-sn",
            "-dn",
            "-c",
            "copy",
            "-movflags",
            "+faststart",
            str(output_path),
        ]
    )
    return output_path


async def trim_copy_mp4(input_path: Path, output_path: Path, start: str, duration: str) -> Path:
    await _run_ffmpeg(
        [
            "ffmpeg",
            "-y",
            "-i",
            str(input_path),
            "-ss",
            start,
            "-t",
            duration,
            "-map",
            "0:v:0",
            "-map",
            "0:a?",
            "-map_metadata",
            "-1",
            "-map_chapters",
            "-1",
            "-sn",
            "-dn",
            "-c",
            "copy",
            "-avoid_negative_ts",
            "make_zero",
            "-movflags",
            "+faststart",
            str(output_path),
        ]
    )
    await probe_video(output_path)
    return output_path


async def trim_reencode_mp4(input_path: Path, output_path: Path, start: str, duration: str, settings: Settings) -> Path:
    await _run_ffmpeg(
        [
            "ffmpeg",
            "-y",
            "-ss",
            start,
            "-i",
            str(input_path),
            "-t",
            duration,
            "-map",
            "0:v:0",
            "-map",
            "0:a?",
            "-map_metadata",
            "-1",
            "-map_chapters",
            "-1",
            "-sn",
            "-dn",
            "-vf",
            "scale='trunc(iw/2)*2':'trunc(ih/2)*2',setsar=1",
            "-c:v",
            settings.video_codec,
            "-preset",
            settings.ffmpeg_preset,
            "-crf",
            str(settings.crf),
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            settings.audio_codec,
            "-b:a",
            "128k",
            "-movflags",
            "+faststart",
            str(output_path),
        ]
    )
    return output_path


async def delogo_mp4(input_path: Path, output_path: Path, box: Box, settings: Settings) -> Path:
    video = await probe_video(input_path)
    safe_box = clamp_box(box, video.width, video.height)
    vf = (
        f"delogo=x={safe_box.x}:y={safe_box.y}:w={safe_box.width}:h={safe_box.height}:show=0,"
        "scale='trunc(iw/2)*2':'trunc(ih/2)*2',setsar=1"
    )
    await _run_ffmpeg(
        [
            "ffmpeg",
            "-y",
            "-i",
            str(input_path),
            "-map",
            "0:v:0",
            "-map",
            "0:a?",
            "-map_metadata",
            "-1",
            "-map_chapters",
            "-1",
            "-sn",
            "-dn",
            "-vf",
            vf,
            "-c:v",
            settings.video_codec,
            "-preset",
            settings.ffmpeg_preset,
            "-crf",
            str(settings.crf),
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            settings.audio_codec,
            "-b:a",
            "128k",
            "-movflags",
            "+faststart",
            str(output_path),
        ]
    )
    return output_path


async def crop_mp4(input_path: Path, output_path: Path, box: Box, settings: Settings) -> Path:
    video = await probe_video(input_path)
    crop = crop_filter_for_box(clamp_box(box, video.width, video.height), video.width, video.height)
    await _run_ffmpeg(
        [
            "ffmpeg",
            "-y",
            "-i",
            str(input_path),
            "-map",
            "0:v:0",
            "-map",
            "0:a?",
            "-map_metadata",
            "-1",
            "-map_chapters",
            "-1",
            "-sn",
            "-dn",
            "-vf",
            f"{crop},scale='trunc(iw/2)*2':'trunc(ih/2)*2',setsar=1",
            "-c:v",
            settings.video_codec,
            "-preset",
            settings.ffmpeg_preset,
            "-crf",
            str(settings.crf),
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            settings.audio_codec,
            "-b:a",
            "128k",
            "-movflags",
            "+faststart",
            str(output_path),
        ]
    )
    return output_path


async def crop_margins_mp4(input_path: Path, output_path: Path, margins: CropMargins, settings: Settings) -> Path:
    video = await probe_video(input_path)
    safe_margins = clamp_margins(margins, video.width, video.height)
    crop = crop_filter_for_margins(safe_margins, video.width, video.height)
    await _run_ffmpeg(
        [
            "ffmpeg",
            "-y",
            "-i",
            str(input_path),
            "-map",
            "0:v:0",
            "-map",
            "0:a?",
            "-map_metadata",
            "-1",
            "-map_chapters",
            "-1",
            "-sn",
            "-dn",
            "-vf",
            f"{crop},scale='trunc(iw/2)*2':'trunc(ih/2)*2',setsar=1",
            "-c:v",
            settings.video_codec,
            "-preset",
            settings.ffmpeg_preset,
            "-crf",
            str(settings.crf),
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            settings.audio_codec,
            "-b:a",
            "128k",
            "-movflags",
            "+faststart",
            str(output_path),
        ]
    )
    return output_path


def clamp_box(box: Box, video_width: int, video_height: int) -> Box:
    x = max(0, min(box.x, video_width - 2))
    y = max(0, min(box.y, video_height - 2))
    width = max(2, min(box.width, video_width - x))
    height = max(2, min(box.height, video_height - y))
    return Box(x=x, y=y, width=width, height=height)


def clamp_margins(margins: CropMargins, video_width: int, video_height: int) -> CropMargins:
    left = max(0, min(margins.left, video_width - 2))
    right = max(0, min(margins.right, video_width - left - 2))
    top = max(0, min(margins.top, video_height - 2))
    bottom = max(0, min(margins.bottom, video_height - top - 2))
    return CropMargins(left=left, top=top, right=right, bottom=bottom)


def crop_filter_for_box(box: Box, video_width: int, video_height: int) -> str:
    left = box.x
    top = box.y
    right = video_width - (box.x + box.width)
    bottom = video_height - (box.y + box.height)
    margins = {"left": left, "top": top, "right": right, "bottom": bottom}
    edge = min(margins, key=margins.get)

    if edge == "left":
        return f"crop=w={video_width - box.x - box.width}:h={video_height}:x={box.x + box.width}:y=0"
    if edge == "right":
        return f"crop=w={box.x}:h={video_height}:x=0:y=0"
    if edge == "top":
        return f"crop=w={video_width}:h={video_height - box.y - box.height}:x=0:y={box.y + box.height}"
    return f"crop=w={video_width}:h={box.y}:x=0:y=0"


def crop_filter_for_margins(margins: CropMargins, video_width: int, video_height: int) -> str:
    width = video_width - margins.left - margins.right
    height = video_height - margins.top - margins.bottom
    return f"crop=w={width}:h={height}:x={margins.left}:y={margins.top}"


async def _run_ffmpeg(cmd: list[str]) -> None:
    logger.debug("Running ffmpeg command: %s", " ".join(cmd))
    process = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await process.communicate()
    if process.returncode != 0:
        details = stderr.decode("utf-8", errors="replace").strip() or stdout.decode("utf-8", errors="replace").strip()
        raise FfmpegError(details[-2000:])
