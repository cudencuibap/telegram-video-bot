import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv


@dataclass(frozen=True)
class Settings:
    telegram_bot_token: str
    download_dir: Path
    log_level: str
    queue_max_size: int
    queue_workers: int
    download_timeout_seconds: int
    download_max_filesize: str
    cleanup_max_age_seconds: int
    progress_update_interval_seconds: int
    rate_limit_count: int
    rate_limit_window_seconds: int
    telegram_connect_timeout: int
    telegram_read_timeout: int
    telegram_write_timeout: int
    drop_pending_updates: bool
    supported_domains: tuple[str, ...]
    clean_mode_default: bool
    social_clean_mode: bool
    enable_delogo: bool
    enable_crop_fallback: bool
    auto_detect_watermark: bool
    output_format: str
    video_codec: str
    audio_codec: str
    ffmpeg_preset: str
    crf: int
    watermark_min_confidence: float
    watermark_scan_seconds: int
    watermark_corner_ratio: float
    facebook_cookies_path: Path
    youtube_cookies_path: Path


class ConfigurationError(RuntimeError):
    pass


def load_settings() -> Settings:
    load_dotenv()

    token = _required("TELEGRAM_BOT_TOKEN")
    settings = Settings(
        telegram_bot_token=token,
        download_dir=Path(os.getenv("DOWNLOAD_DIR", "downloads")).resolve(),
        log_level=os.getenv("LOG_LEVEL", "INFO").upper(),
        queue_max_size=_int("QUEUE_MAX_SIZE", 20, minimum=1),
        queue_workers=_int("QUEUE_WORKERS", 1, minimum=1),
        download_timeout_seconds=_int("DOWNLOAD_TIMEOUT_SECONDS", 900, minimum=30),
        download_max_filesize=os.getenv("DOWNLOAD_MAX_FILESIZE", "50M"),
        cleanup_max_age_seconds=_int("CLEANUP_MAX_AGE_SECONDS", 3600, minimum=0),
        progress_update_interval_seconds=_int("PROGRESS_UPDATE_INTERVAL_SECONDS", 8, minimum=2),
        rate_limit_count=_int("RATE_LIMIT_COUNT", 5, minimum=1),
        rate_limit_window_seconds=_int("RATE_LIMIT_WINDOW_SECONDS", 60, minimum=1),
        telegram_connect_timeout=_int("TELEGRAM_CONNECT_TIMEOUT", 30, minimum=1),
        telegram_read_timeout=_int("TELEGRAM_READ_TIMEOUT", 120, minimum=1),
        telegram_write_timeout=_int("TELEGRAM_WRITE_TIMEOUT", 120, minimum=1),
        drop_pending_updates=_bool("DROP_PENDING_UPDATES", True),
        supported_domains=_supported_domains(),
        clean_mode_default=_bool("CLEAN_MODE_DEFAULT", False),
        social_clean_mode=_bool("SOCIAL_CLEAN_MODE", False),
        enable_delogo=_bool("ENABLE_DELOGO", True),
        enable_crop_fallback=_bool("ENABLE_CROP_FALLBACK", True),
        auto_detect_watermark=_bool("AUTO_DETECT_WATERMARK", True),
        output_format=os.getenv("OUTPUT_FORMAT", "mp4").strip().lower() or "mp4",
        video_codec=os.getenv("VIDEO_CODEC", "libx264").strip() or "libx264",
        audio_codec=os.getenv("AUDIO_CODEC", "aac").strip() or "aac",
        ffmpeg_preset=os.getenv("FFMPEG_PRESET", "fast").strip() or "fast",
        crf=_int("CRF", 23, minimum=0),
        watermark_min_confidence=_float("WATERMARK_MIN_CONFIDENCE", 0.58, minimum=0.0, maximum=1.0),
        watermark_scan_seconds=_int("WATERMARK_SCAN_SECONDS", 12, minimum=2),
        watermark_corner_ratio=_float("WATERMARK_CORNER_RATIO", 0.28, minimum=0.1, maximum=0.45),
        facebook_cookies_path=Path(os.getenv("FACEBOOK_COOKIES_PATH", "/app/cookies/facebook.txt")).expanduser(),
        youtube_cookies_path=Path(os.getenv("YOUTUBE_COOKIES_PATH", r"C:\Users\Hp\youtube_cookies.txt")).expanduser(),
    )
    settings.download_dir.mkdir(parents=True, exist_ok=True)
    return settings


def _required(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise ConfigurationError(f"Missing required environment variable: {name}")
    return value


def _int(name: str, default: int, minimum: int | None = None) -> int:
    raw = os.getenv(name)
    if raw is None or raw == "":
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ConfigurationError(f"{name} must be an integer") from exc
    if minimum is not None and value < minimum:
        raise ConfigurationError(f"{name} must be >= {minimum}")
    return value


def _bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or raw == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _float(name: str, default: float, minimum: float | None = None, maximum: float | None = None) -> float:
    raw = os.getenv(name)
    if raw is None or raw == "":
        return default
    try:
        value = float(raw)
    except ValueError as exc:
        raise ConfigurationError(f"{name} must be a number") from exc
    if minimum is not None and value < minimum:
        raise ConfigurationError(f"{name} must be >= {minimum}")
    if maximum is not None and value > maximum:
        raise ConfigurationError(f"{name} must be <= {maximum}")
    return value


def _supported_domains() -> tuple[str, ...]:
    raw = os.getenv(
        "SUPPORTED_DOMAINS",
        "youtube.com,youtu.be,tiktok.com,facebook.com,fb.watch,instagram.com,x.com,twitter.com",
    )
    domains = tuple(domain.strip().lower() for domain in raw.split(",") if domain.strip())
    if not domains:
        raise ConfigurationError("SUPPORTED_DOMAINS must contain at least one domain")
    return domains
