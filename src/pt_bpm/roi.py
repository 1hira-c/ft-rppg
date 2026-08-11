from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np


@dataclass(frozen=True)
class NormalizedRoi:
    """A rectangle expressed as fractions of image width and height."""

    x: float
    y: float
    width: float
    height: float

    def __post_init__(self) -> None:
        values = (self.x, self.y, self.width, self.height)
        if not all(np.isfinite(value) for value in values):
            raise ValueError("ROI values must be finite")
        if self.x < 0 or self.y < 0 or self.width <= 0 or self.height <= 0:
            raise ValueError("ROI must have non-negative origin and positive size")
        if self.x + self.width > 1 or self.y + self.height > 1:
            raise ValueError("ROI must fit inside normalized image bounds")

    def pixels(self, frame_shape: tuple[int, ...]) -> tuple[int, int, int, int]:
        height, width = frame_shape[:2]
        x0 = min(width - 1, int(round(self.x * width)))
        y0 = min(height - 1, int(round(self.y * height)))
        x1 = max(x0 + 1, min(width, int(round((self.x + self.width) * width))))
        y1 = max(y0 + 1, min(height, int(round((self.y + self.height) * height))))
        return x0, y0, x1 - x0, y1 - y0


def parse_roi(value: str) -> NormalizedRoi:
    try:
        parts = [float(part.strip()) for part in value.split(",")]
    except ValueError as exc:
        raise ValueError(f"invalid ROI {value!r}; expected x,y,width,height") from exc
    if len(parts) != 4:
        raise ValueError(f"invalid ROI {value!r}; expected four comma-separated numbers")
    return NormalizedRoi(*parts)


def default_grid(rows: int = 3, columns: int = 3, margin: float = 0.04) -> list[NormalizedRoi]:
    if rows < 1 or columns < 1:
        raise ValueError("grid dimensions must be positive")
    cell_width = (1.0 - 2 * margin) / columns
    cell_height = (1.0 - 2 * margin) / rows
    inset_x = min(0.015, cell_width * 0.08)
    inset_y = min(0.015, cell_height * 0.08)
    return [
        NormalizedRoi(
            margin + column * cell_width + inset_x,
            margin + row * cell_height + inset_y,
            cell_width - 2 * inset_x,
            cell_height - 2 * inset_y,
        )
        for row in range(rows)
        for column in range(columns)
    ]


class RoiTraceExtractor:
    """Extract robust BGR means and simple frame-quality metadata from fixed ROIs."""

    def __init__(self, rois: list[NormalizedRoi]) -> None:
        if not rois:
            raise ValueError("at least one ROI is required")
        self.rois = rois
        self._previous_gray: np.ndarray | None = None

    def extract(self, frame: np.ndarray) -> tuple[np.ndarray, float, float]:
        if frame is None or frame.size == 0:
            raise ValueError("frame is empty")
        if frame.ndim == 2:
            bgr = cv2.cvtColor(frame, cv2.COLOR_GRAY2BGR)
        elif frame.ndim == 3 and frame.shape[2] == 3:
            bgr = frame
        elif frame.ndim == 3 and frame.shape[2] == 4:
            bgr = cv2.cvtColor(frame, cv2.COLOR_BGRA2BGR)
        else:
            raise ValueError(f"unsupported frame shape: {frame.shape}")

        traces: list[np.ndarray] = []
        saturated = 0
        pixels = 0
        for roi in self.rois:
            x, y, width, height = roi.pixels(bgr.shape)
            patch = bgr[y : y + height, x : x + width]
            gray = cv2.cvtColor(patch, cv2.COLOR_BGR2GRAY)
            usable = (gray > 4) & (gray < 251)
            pixels += usable.size
            saturated += usable.size - int(np.count_nonzero(usable))
            if np.count_nonzero(usable) < max(16, usable.size // 10):
                traces.append(np.full(3, np.nan, dtype=np.float64))
            else:
                traces.append(np.mean(patch[usable], axis=0, dtype=np.float64))

        small_gray = cv2.resize(
            cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY), (64, 48), interpolation=cv2.INTER_AREA
        ).astype(np.float32)
        motion = 0.0
        if self._previous_gray is not None:
            motion = float(np.mean(np.abs(small_gray - self._previous_gray)) / 255.0)
        self._previous_gray = small_gray
        saturation_fraction = saturated / pixels if pixels else 1.0
        return np.stack(traces), motion, saturation_fraction


def draw_rois(frame: np.ndarray, rois: list[NormalizedRoi]) -> None:
    for index, roi in enumerate(rois):
        x, y, width, height = roi.pixels(frame.shape)
        cv2.rectangle(frame, (x, y), (x + width, y + height), (0, 220, 255), 1)
        cv2.putText(
            frame,
            str(index + 1),
            (x + 3, y + 14),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.4,
            (0, 220, 255),
            1,
            cv2.LINE_AA,
        )
