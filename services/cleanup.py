import logging
import time
from pathlib import Path

logger = logging.getLogger(__name__)


class CleanupService:
    def __init__(self, download_dir: Path) -> None:
        self.download_dir = download_dir

    def ensure_download_dir(self) -> None:
        self.download_dir.mkdir(parents=True, exist_ok=True)

    def cleanup_file(self, path: Path) -> None:
        try:
            if path.exists() and path.is_file():
                path.unlink()
                logger.debug("Removed download artifact: %s", path)
        except OSError:
            logger.exception("Failed to remove download artifact: %s", path)

    def cleanup_old_files(self, max_age_seconds: int) -> int:
        self.ensure_download_dir()
        now = time.time()
        removed = 0
        for path in self.download_dir.glob("*"):
            if not path.is_file():
                continue
            try:
                if max_age_seconds == 0 or now - path.stat().st_mtime > max_age_seconds:
                    path.unlink()
                    removed += 1
            except OSError:
                logger.exception("Failed to remove stale file: %s", path)
        if removed:
            logger.info("Removed %s stale download files", removed)
        return removed
