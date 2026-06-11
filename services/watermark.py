import asyncio
import logging
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

from app.settings import Settings
from services.ffmpeg_utils import Box, CropMargins

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class WatermarkDetection:
    detected: bool
    box: Box | None = None
    corner: str | None = None
    confidence: float = 0.0


@dataclass(frozen=True)
class SocialCleanDetection:
    detected: bool
    margins: CropMargins = CropMargins()
    top_overlay: bool = False
    watermark: bool = False
    confidence: float = 0.0


class WatermarkDetector:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    async def detect(self, path: Path) -> WatermarkDetection:
        return await asyncio.to_thread(self._detect_sync, path)

    async def detect_social_clean(self, path: Path) -> SocialCleanDetection:
        return await asyncio.to_thread(self._detect_social_clean_sync, path)

    def _detect_sync(self, path: Path) -> WatermarkDetection:
        capture = cv2.VideoCapture(str(path))
        if not capture.isOpened():
            logger.warning("OpenCV could not open video for watermark detection: %s", path)
            return WatermarkDetection(detected=False)

        fps = capture.get(cv2.CAP_PROP_FPS) or 25
        frame_count = int(capture.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        max_frames = max(1, int(min(frame_count or fps * self.settings.watermark_scan_seconds, fps * self.settings.watermark_scan_seconds)))
        sample_count = min(12, max_frames)
        frame_indexes = np.linspace(0, max_frames - 1, sample_count, dtype=int)

        corner_samples: dict[str, list[np.ndarray]] = {
            "top-left": [],
            "top-right": [],
            "bottom-left": [],
            "bottom-right": [],
        }
        frame_size: tuple[int, int] | None = None

        for frame_index in frame_indexes:
            capture.set(cv2.CAP_PROP_POS_FRAMES, int(frame_index))
            ok, frame = capture.read()
            if not ok:
                continue
            height, width = frame.shape[:2]
            frame_size = (width, height)
            corner_width = max(24, int(width * self.settings.watermark_corner_ratio))
            corner_height = max(24, int(height * self.settings.watermark_corner_ratio))
            gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            corner_samples["top-left"].append(gray[0:corner_height, 0:corner_width])
            corner_samples["top-right"].append(gray[0:corner_height, width - corner_width : width])
            corner_samples["bottom-left"].append(gray[height - corner_height : height, 0:corner_width])
            corner_samples["bottom-right"].append(gray[height - corner_height : height, width - corner_width : width])

        capture.release()

        if frame_size is None:
            return WatermarkDetection(detected=False)

        best: WatermarkDetection | None = None
        for corner, samples in corner_samples.items():
            if len(samples) < 3:
                continue
            detection = self._score_corner(corner, samples, frame_size)
            if best is None or detection.confidence > best.confidence:
                best = detection

        if best and best.confidence >= self.settings.watermark_min_confidence:
            logger.info(
                "Watermark detected: corner=%s confidence=%.2f box=%s",
                best.corner,
                best.confidence,
                best.box,
            )
            return best

        logger.info("Watermark not detected; best confidence=%.2f", best.confidence if best else 0.0)
        return WatermarkDetection(detected=False, confidence=best.confidence if best else 0.0)

    def _detect_social_clean_sync(self, path: Path) -> SocialCleanDetection:
        samples, frame_size = self._sample_gray_frames(path)
        if not samples or frame_size is None:
            return SocialCleanDetection(detected=False)

        width, height = frame_size
        top_crop, top_confidence = self._detect_top_overlay_crop(samples, width, height)
        corner_margins, corner_confidence = self._detect_corner_logo_margins(samples, width, height, top_crop)
        margins = CropMargins(
            left=corner_margins.left,
            top=top_crop,
            right=corner_margins.right,
            bottom=corner_margins.bottom,
        )
        detected = margins.has_crop()
        logger.info(
            "Social clean detected=%s top_overlay=%s watermark=%s margins=%s confidence=%.2f",
            detected,
            top_crop > 0,
            corner_margins.has_crop(),
            margins,
            max(top_confidence, corner_confidence),
        )
        return SocialCleanDetection(
            detected=detected,
            margins=margins,
            top_overlay=top_crop > 0,
            watermark=corner_margins.has_crop(),
            confidence=max(top_confidence, corner_confidence),
        )

    def _sample_gray_frames(self, path: Path) -> tuple[list[np.ndarray], tuple[int, int] | None]:
        capture = cv2.VideoCapture(str(path))
        if not capture.isOpened():
            logger.warning("OpenCV could not open video for social clean detection: %s", path)
            return [], None

        fps = capture.get(cv2.CAP_PROP_FPS) or 25
        frame_count = int(capture.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        max_frames = max(1, int(min(frame_count or fps * self.settings.watermark_scan_seconds, fps * self.settings.watermark_scan_seconds)))
        sample_count = min(12, max_frames)
        frame_indexes = np.linspace(0, max_frames - 1, sample_count, dtype=int)

        samples: list[np.ndarray] = []
        frame_size: tuple[int, int] | None = None
        for frame_index in frame_indexes:
            capture.set(cv2.CAP_PROP_POS_FRAMES, int(frame_index))
            ok, frame = capture.read()
            if not ok:
                continue
            height, width = frame.shape[:2]
            frame_size = (width, height)
            samples.append(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY))

        capture.release()
        return samples, frame_size

    def _detect_top_overlay_crop(self, samples: list[np.ndarray], width: int, height: int) -> tuple[int, float]:
        stack = np.stack([sample[: int(height * 0.18), :] for sample in samples]).astype(np.float32)
        mean = np.mean(stack, axis=0)
        stddev = np.std(stack, axis=0)
        edges = cv2.Canny(mean.astype(np.uint8), 70, 150)

        stable_mask = stddev < 18
        candidate = ((edges > 0) & stable_mask).astype(np.uint8)
        row_density = np.mean(candidate, axis=1)

        min_y = int(height * 0.015)
        max_y = int(height * 0.12)
        search_limit = min(candidate.shape[0], int(height * 0.16))
        active_rows = np.flatnonzero(row_density[:search_limit] > 0.03)
        if active_rows.size == 0:
            return 0, 0.0

        last_active = int(active_rows[-1])
        crop = min(max(last_active + int(height * 0.012), int(height * 0.05)), max_y)
        if crop < min_y:
            return 0, 0.0

        top_density = float(np.mean(row_density[:crop]))
        confidence = min(1.0, top_density / 0.025)
        if top_density < 0.015 or confidence < 0.75:
            return 0, confidence
        return crop, confidence

    def _detect_corner_logo_margins(
        self,
        samples: list[np.ndarray],
        width: int,
        height: int,
        top_crop: int,
    ) -> tuple[CropMargins, float]:
        scan_width = max(24, int(width * 0.12))
        scan_height = max(24, int(height * 0.22))
        y_start = min(top_crop, int(height * 0.12))
        regions = {
            "top-left": [sample[y_start:scan_height, 0:scan_width] for sample in samples],
            "top-right": [sample[y_start:scan_height, width - scan_width : width] for sample in samples],
            "bottom-left": [sample[height - scan_height : height, 0:scan_width] for sample in samples],
            "bottom-right": [sample[height - scan_height : height, width - scan_width : width] for sample in samples],
        }

        margins = CropMargins()
        best_confidence = 0.0
        for corner, region_samples in regions.items():
            if any(region.size == 0 for region in region_samples):
                continue
            detection = self._score_corner(corner, region_samples, (width, height))
            best_confidence = max(best_confidence, detection.confidence)
            if not detection.detected or not detection.box or detection.confidence < self.settings.watermark_min_confidence:
                continue
            side_crop = min(max(int(width * 0.02), detection.box.width + detection.box.x), int(width * 0.05))
            if "left" in corner:
                margins = CropMargins(left=max(margins.left, side_crop), top=margins.top, right=margins.right, bottom=margins.bottom)
            else:
                right_crop = min(max(int(width * 0.02), width - detection.box.x), int(width * 0.05))
                margins = CropMargins(left=margins.left, top=margins.top, right=max(margins.right, right_crop), bottom=margins.bottom)

        return margins, best_confidence

    def _score_corner(self, corner: str, samples: list[np.ndarray], frame_size: tuple[int, int]) -> WatermarkDetection:
        stack = np.stack(samples).astype(np.float32)
        mean = np.mean(stack, axis=0)
        stddev = np.std(stack, axis=0)

        edges = cv2.Canny(mean.astype(np.uint8), 80, 160)
        stable_mask = stddev < 12
        bright_mask = mean > 145
        dark_mask = mean < 80
        candidate_mask = ((edges > 0) & stable_mask) | ((bright_mask | dark_mask) & stable_mask)
        candidate_mask = candidate_mask.astype(np.uint8) * 255
        candidate_mask = cv2.morphologyEx(candidate_mask, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))

        contours, _ = cv2.findContours(candidate_mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        if not contours:
            return WatermarkDetection(detected=False, corner=corner)

        region_area = candidate_mask.shape[0] * candidate_mask.shape[1]
        min_area = max(64, int(region_area * 0.002))
        max_area = int(region_area * 0.35)
        boxes = [cv2.boundingRect(contour) for contour in contours]
        boxes = [box for box in boxes if min_area <= box[2] * box[3] <= max_area]
        if not boxes:
            return WatermarkDetection(detected=False, corner=corner)

        x1 = min(box[0] for box in boxes)
        y1 = min(box[1] for box in boxes)
        x2 = max(box[0] + box[2] for box in boxes)
        y2 = max(box[1] + box[3] for box in boxes)

        pad = 8
        region_width = candidate_mask.shape[1]
        region_height = candidate_mask.shape[0]
        local_box = Box(
            x=max(0, x1 - pad),
            y=max(0, y1 - pad),
            width=min(region_width, x2 + pad) - max(0, x1 - pad),
            height=min(region_height, y2 + pad) - max(0, y1 - pad),
        )

        confidence = float(np.count_nonzero(candidate_mask[local_box.y : local_box.y + local_box.height, local_box.x : local_box.x + local_box.width]))
        confidence /= max(1, local_box.width * local_box.height)
        box = self._to_frame_box(corner, local_box, frame_size, region_width, region_height)
        return WatermarkDetection(detected=True, box=box, corner=corner, confidence=min(confidence, 1.0))

    def _to_frame_box(
        self,
        corner: str,
        box: Box,
        frame_size: tuple[int, int],
        region_width: int,
        region_height: int,
    ) -> Box:
        width, height = frame_size
        if "right" in corner:
            x = width - region_width + box.x
        else:
            x = box.x
        if "bottom" in corner:
            y = height - region_height + box.y
        else:
            y = box.y
        return Box(x=x, y=y, width=box.width, height=box.height)
