from __future__ import annotations

from bisect import bisect_left
import csv
from dataclasses import dataclass
import math
from pathlib import Path
import time
from typing import Mapping, Sequence

import cv2
import numpy as np

from .fusion import CandidateFrame, cluster_camera_candidates, track_candidate_path
from .signal import PulseCandidate


@dataclass(frozen=True)
class TimelinePoint:
    observed_at_unix_ms: int
    bpm: float
    confidence: float | None = None


@dataclass(frozen=True)
class CaptureCsvData:
    estimates: tuple[TimelinePoint, ...]
    pulsoid: tuple[TimelinePoint, ...]
    candidates: tuple["CandidateTimelinePoint", ...]


@dataclass(frozen=True)
class CandidateTimelinePoint:
    observed_at_unix_ms: int
    candidates: tuple[PulseCandidate, ...]
    motion_burden: float


@dataclass(frozen=True)
class DashboardSnapshot:
    series: dict[str, tuple[TimelinePoint, ...]]
    fused_status: str | None = None

    @property
    def latest_unix_ms(self) -> int | None:
        timestamps = [
            point.observed_at_unix_ms
            for points in self.series.values()
            for point in points[-1:]
        ]
        return max(timestamps) if timestamps else None


SERIES_STYLES: dict[str, tuple[str, tuple[int, int, int], int]] = {
    "pulsoid": ("Pulsoid", (242, 242, 242), 3),
    "fused": ("Live fused", (40, 220, 255), 3),
    "face": ("Face", (100, 220, 110), 2),
    "left_eye": ("Left eye", (255, 190, 70), 2),
    "right_eye": ("Right eye", (220, 100, 245), 2),
}


def _optional_float(value: str | None) -> float | None:
    if value is None or not value.strip():
        return None
    parsed = float(value)
    return parsed if math.isfinite(parsed) else None


def _pipe_floats(value: str | None) -> list[float]:
    if value is None or not value.strip():
        return []
    return [float(part) for part in value.split("|")]


def read_capture_csv(path: Path) -> CaptureCsvData:
    """Read a rolling analyzer CSV, tolerating a partially written final row."""
    if not path.exists():
        return CaptureCsvData((), (), ())
    try:
        with path.open(newline="", encoding="utf-8") as csv_file:
            rows = list(csv.DictReader(csv_file))
    except (OSError, csv.Error, UnicodeDecodeError):
        return CaptureCsvData((), (), ())

    estimates: list[TimelinePoint] = []
    pulsoid_by_measurement: dict[int, TimelinePoint] = {}
    candidate_frames: list[CandidateTimelinePoint] = []
    for row in rows:
        try:
            observed_at = int(row.get("observed_at_unix_ms", ""))
            bpm = _optional_float(row.get("bpm"))
            confidence = _optional_float(row.get("confidence"))
            if bpm is not None and 20.0 <= bpm <= 260.0:
                estimates.append(TimelinePoint(observed_at, bpm, confidence))

            pulsoid_bpm = _optional_float(row.get("pulsoid_bpm"))
            measured_at_text = row.get("pulsoid_measured_at_unix_ms")
            if pulsoid_bpm is not None and measured_at_text and measured_at_text.strip():
                measured_at = int(measured_at_text)
                if 20.0 <= pulsoid_bpm <= 260.0:
                    pulsoid_by_measurement[measured_at] = TimelinePoint(
                        measured_at, pulsoid_bpm
                    )

            candidate_bpms = _pipe_floats(row.get("candidate_bpms"))
            candidate_powers = _pipe_floats(row.get("candidate_relative_powers"))
            candidate_support = _pipe_floats(row.get("candidate_roi_support"))
            if candidate_bpms:
                count = min(
                    len(candidate_bpms),
                    len(candidate_powers),
                    len(candidate_support),
                )
                motion_burden = _optional_float(row.get("motion_burden"))
                if count:
                    candidate_frames.append(
                        CandidateTimelinePoint(
                            observed_at,
                            tuple(
                                PulseCandidate(
                                    bpm=candidate_bpms[index],
                                    relative_power=candidate_powers[index],
                                    roi_support=candidate_support[index],
                                    rank=index + 1,
                                )
                                for index in range(count)
                            ),
                            motion_burden if motion_burden is not None else 1.0,
                        )
                    )
        except (TypeError, ValueError):
            # The writer may be between fields when this snapshot is read.
            continue

    estimates.sort(key=lambda point: point.observed_at_unix_ms)
    pulsoid = tuple(
        pulsoid_by_measurement[timestamp]
        for timestamp in sorted(pulsoid_by_measurement)
    )
    candidate_frames.sort(key=lambda point: point.observed_at_unix_ms)
    return CaptureCsvData(tuple(estimates), pulsoid, tuple(candidate_frames))


def _nearest_point(
    points: Sequence[TimelinePoint], timestamps: Sequence[int], target_ms: int
) -> TimelinePoint | None:
    if not points:
        return None
    index = bisect_left(timestamps, target_ms)
    candidates = []
    if index < len(points):
        candidates.append(points[index])
    if index:
        candidates.append(points[index - 1])
    return min(candidates, key=lambda point: abs(point.observed_at_unix_ms - target_ms))


def live_median_series(
    camera_series: Mapping[str, Sequence[TimelinePoint]],
    *,
    tolerance_ms: int = 700,
) -> tuple[TimelinePoint, ...]:
    """Median of cameras aligned to face timestamps; intended for preview only."""
    anchors = camera_series.get("face", ())
    timestamp_index = {
        name: [point.observed_at_unix_ms for point in points]
        for name, points in camera_series.items()
    }
    result = []
    for anchor in anchors:
        values = []
        confidences = []
        for name, points in camera_series.items():
            point = _nearest_point(
                points,
                timestamp_index[name],
                anchor.observed_at_unix_ms,
            )
            if (
                point is not None
                and abs(point.observed_at_unix_ms - anchor.observed_at_unix_ms)
                <= tolerance_ms
            ):
                values.append(point.bpm)
                if point.confidence is not None:
                    confidences.append(point.confidence)
        if len(values) >= 2:
            result.append(
                TimelinePoint(
                    anchor.observed_at_unix_ms,
                    round(float(np.median(values)), 3),
                    round(float(np.median(confidences)), 3) if confidences else None,
                )
            )
    return tuple(result)


def _nearest_candidate_point(
    points: Sequence[CandidateTimelinePoint],
    timestamps: Sequence[int],
    target_ms: int,
) -> CandidateTimelinePoint | None:
    if not points:
        return None
    index = bisect_left(timestamps, target_ms)
    candidates = []
    if index < len(points):
        candidates.append(points[index])
    if index:
        candidates.append(points[index - 1])
    return min(candidates, key=lambda point: abs(point.observed_at_unix_ms - target_ms))


def live_fused_series(
    camera_series: Mapping[str, Sequence[CandidateTimelinePoint]],
    *,
    tolerance_ms: int = 700,
    history_seconds: float = 180.0,
) -> tuple[tuple[TimelinePoint, ...], str | None]:
    """Run reference-independent candidate fusion over the recent live history."""
    anchors = camera_series.get("face", ())
    latest_ms = max(
        (
            points[-1].observed_at_unix_ms
            for points in camera_series.values()
            if points
        ),
        default=0,
    )
    cutoff_ms = latest_ms - int(round(history_seconds * 1000.0))
    anchors = [point for point in anchors if point.observed_at_unix_ms >= cutoff_ms]
    timestamp_index = {
        name: [point.observed_at_unix_ms for point in points]
        for name, points in camera_series.items()
    }
    frames: list[CandidateFrame] = []
    first_timestamp = anchors[0].observed_at_unix_ms if anchors else latest_ms
    for anchor in anchors:
        per_camera: dict[str, tuple[PulseCandidate, ...]] = {}
        eye_motion = []
        all_motion = []
        for name, points in camera_series.items():
            point = _nearest_candidate_point(
                points,
                timestamp_index[name],
                anchor.observed_at_unix_ms,
            )
            if (
                point is None
                or abs(point.observed_at_unix_ms - anchor.observed_at_unix_ms)
                > tolerance_ms
                or not point.candidates
            ):
                continue
            per_camera[name] = point.candidates
            all_motion.append(point.motion_burden)
            if "eye" in name:
                eye_motion.append(point.motion_burden)
        if len(per_camera) < 2:
            continue
        motion_values = eye_motion or all_motion
        frames.append(
            CandidateFrame(
                time_seconds=(anchor.observed_at_unix_ms - first_timestamp) / 1000.0,
                observed_at_unix_ms=anchor.observed_at_unix_ms,
                candidates=cluster_camera_candidates(per_camera),
                motion_burden=float(np.median(motion_values)) if motion_values else 1.0,
            )
        )
    if not frames:
        return (), "collecting"
    tracked = track_candidate_path(frames)
    points = tuple(
        TimelinePoint(item.observed_at_unix_ms, item.bpm, item.confidence)
        for item in tracked
        if item.bpm is not None
    )
    return points, tracked[-1].reason


def load_dashboard_snapshot(
    face_csv: Path,
    left_eye_csv: Path,
    right_eye_csv: Path,
) -> DashboardSnapshot:
    captures = {
        "face": read_capture_csv(face_csv),
        "left_eye": read_capture_csv(left_eye_csv),
        "right_eye": read_capture_csv(right_eye_csv),
    }
    cameras = {name: capture.estimates for name, capture in captures.items()}
    camera_candidates = {
        name: capture.candidates for name, capture in captures.items()
    }
    pulsoid_by_timestamp = {
        point.observed_at_unix_ms: point
        for capture in captures.values()
        for point in capture.pulsoid
    }
    has_candidates = any(camera_candidates.values())
    if has_candidates:
        fused, fused_status = live_fused_series(camera_candidates)
    else:
        fused = live_median_series(cameras)
        fused_status = "legacy_median" if fused else "collecting"
    return DashboardSnapshot(
        {
            "pulsoid": tuple(
                pulsoid_by_timestamp[timestamp]
                for timestamp in sorted(pulsoid_by_timestamp)
            ),
            "fused": fused,
            **cameras,
        },
        fused_status=fused_status,
    )


def _latest_before(
    points: Sequence[TimelinePoint], end_ms: int, *, max_age_ms: int = 12_000
) -> TimelinePoint | None:
    eligible = [point for point in points if point.observed_at_unix_ms <= end_ms]
    if not eligible or end_ms - eligible[-1].observed_at_unix_ms > max_age_ms:
        return None
    return eligible[-1]


def _draw_text(
    image: np.ndarray,
    text: str,
    position: tuple[int, int],
    *,
    scale: float = 0.55,
    color: tuple[int, int, int] = (220, 224, 232),
    thickness: int = 1,
) -> None:
    cv2.putText(
        image,
        text,
        position,
        cv2.FONT_HERSHEY_SIMPLEX,
        scale,
        color,
        thickness,
        cv2.LINE_AA,
    )


def _draw_series(
    image: np.ndarray,
    points: Sequence[TimelinePoint],
    *,
    start_ms: int,
    end_ms: int,
    chart: tuple[int, int, int, int],
    y_min: float,
    y_max: float,
    color: tuple[int, int, int],
    thickness: int,
    stepped: bool = False,
) -> None:
    left, top, right, bottom = chart
    visible = [
        point for point in points if start_ms <= point.observed_at_unix_ms <= end_ms
    ]
    if not visible:
        return

    def pixel(point: TimelinePoint) -> tuple[int, int]:
        x_fraction = (point.observed_at_unix_ms - start_ms) / max(1, end_ms - start_ms)
        y_fraction = (point.bpm - y_min) / max(1e-6, y_max - y_min)
        return (
            int(round(left + x_fraction * (right - left))),
            int(round(bottom - y_fraction * (bottom - top))),
        )

    maximum_gap_ms = 12_000 if stepped else 4_000
    previous_point = visible[0]
    previous_pixel = pixel(previous_point)
    for point in visible[1:]:
        current_pixel = pixel(point)
        if point.observed_at_unix_ms - previous_point.observed_at_unix_ms <= maximum_gap_ms:
            if stepped:
                corner = (current_pixel[0], previous_pixel[1])
                cv2.line(image, previous_pixel, corner, color, thickness, cv2.LINE_AA)
                cv2.line(image, corner, current_pixel, color, thickness, cv2.LINE_AA)
            else:
                cv2.line(
                    image,
                    previous_pixel,
                    current_pixel,
                    color,
                    thickness,
                    cv2.LINE_AA,
                )
        previous_point = point
        previous_pixel = current_pixel
    cv2.circle(image, previous_pixel, 4, color, -1, cv2.LINE_AA)


def render_dashboard(
    snapshot: DashboardSnapshot,
    *,
    history_seconds: float = 120.0,
    end_unix_ms: int | None = None,
    run_name: str | None = None,
    width: int = 1280,
    height: int = 720,
) -> np.ndarray:
    if history_seconds <= 0 or width < 800 or height < 500:
        raise ValueError("dashboard dimensions and history must be positive")
    end_ms = end_unix_ms or snapshot.latest_unix_ms or time.time_ns() // 1_000_000
    start_ms = end_ms - int(round(history_seconds * 1000.0))
    image = np.full((height, width, 3), (22, 24, 30), dtype=np.uint8)

    title = "ft-rPPG live comparison"
    if run_name:
        title += f"  /  {run_name}"
    _draw_text(image, title, (28, 38), scale=0.8, thickness=2)
    _draw_text(
        image,
        f"Last {history_seconds:.0f} seconds",
        (width - 205, 38),
        scale=0.5,
        color=(155, 162, 176),
    )

    reference = _latest_before(snapshot.series.get("pulsoid", ()), end_ms)
    legend_order = ["pulsoid", "fused", "face", "left_eye", "right_eye"]
    column_width = (width - 48) // len(legend_order)
    for index, key in enumerate(legend_order):
        label, color, _ = SERIES_STYLES[key]
        current = _latest_before(snapshot.series.get(key, ()), end_ms)
        if key == "fused" and snapshot.fused_status in {
            "collecting",
            "motion_contaminated",
            "no_consensus",
            "weak_consensus",
        }:
            current = None
        x = 28 + index * column_width
        cv2.line(image, (x, 72), (x + 28, 72), color, 4, cv2.LINE_AA)
        _draw_text(image, label, (x + 36, 78), scale=0.5, color=(180, 186, 198))
        value = "--.- BPM" if current is None else f"{current.bpm:5.1f} BPM"
        _draw_text(image, value, (x, 112), scale=0.72, color=color, thickness=2)
        if key not in {"pulsoid", "fused"} and current is not None and reference is not None:
            delta = current.bpm - reference.bpm
            _draw_text(
                image,
                f"vs ref {delta:+.1f}",
                (x, 137),
                scale=0.45,
                color=(154, 160, 174),
            )
        elif key == "fused" and current is not None and reference is not None:
            delta = current.bpm - reference.bpm
            _draw_text(
                image,
                f"vs ref {delta:+.1f}",
                (x, 137),
                scale=0.45,
                color=(154, 160, 174),
            )
        elif key == "fused" and snapshot.fused_status is not None:
            status_labels = {
                "collecting": "collecting",
                "legacy_median": "legacy median",
                "motion_contaminated": "motion rejected",
                "no_consensus": "no consensus",
                "weak_consensus": "low consensus",
            }
            _draw_text(
                image,
                status_labels.get(snapshot.fused_status, snapshot.fused_status),
                (x, 137),
                scale=0.45,
                color=(154, 160, 174),
            )

    chart = (78, 178, width - 30, height - 70)
    left, top, right, bottom = chart
    cv2.rectangle(image, (left, top), (right, bottom), (74, 79, 91), 1)
    visible_values = [
        point.bpm
        for points in snapshot.series.values()
        for point in points
        if start_ms <= point.observed_at_unix_ms <= end_ms
    ]
    if visible_values:
        y_min = max(20.0, math.floor((min(visible_values) - 8.0) / 10.0) * 10.0)
        y_max = min(260.0, math.ceil((max(visible_values) + 8.0) / 10.0) * 10.0)
        if y_max - y_min < 40.0:
            center = (y_min + y_max) / 2.0
            y_min = max(20.0, center - 20.0)
            y_max = min(260.0, center + 20.0)
    else:
        y_min, y_max = 40.0, 120.0

    y_step = 20 if y_max - y_min > 80 else 10
    first_tick = int(math.ceil(y_min / y_step) * y_step)
    for bpm in range(first_tick, int(y_max) + 1, y_step):
        y = int(round(bottom - (bpm - y_min) / (y_max - y_min) * (bottom - top)))
        cv2.line(image, (left, y), (right, y), (48, 51, 61), 1)
        _draw_text(image, str(bpm), (35, y + 5), scale=0.43, color=(148, 154, 168))
    _draw_text(image, "BPM", (28, top - 13), scale=0.45, color=(148, 154, 168))

    x_ticks = {0, int(round(history_seconds))}
    x_ticks.update(range(30, int(history_seconds), 30))
    for seconds_ago in sorted(x_ticks, reverse=True):
        timestamp = end_ms - seconds_ago * 1000
        x = int(round(left + (timestamp - start_ms) / (end_ms - start_ms) * (right - left)))
        cv2.line(image, (x, top), (x, bottom), (48, 51, 61), 1)
        label = "now" if seconds_ago == 0 else f"-{seconds_ago}s"
        text_x = x - 18 if seconds_ago else x - 32
        _draw_text(image, label, (text_x, bottom + 24), scale=0.43, color=(148, 154, 168))

    draw_order = ["face", "left_eye", "right_eye", "fused", "pulsoid"]
    for key in draw_order:
        _, color, thickness = SERIES_STYLES[key]
        _draw_series(
            image,
            snapshot.series.get(key, ()),
            start_ms=start_ms,
            end_ms=end_ms,
            chart=chart,
            y_min=y_min,
            y_max=y_max,
            color=color,
            thickness=thickness,
            stepped=key == "pulsoid",
        )

    if not visible_values:
        _draw_text(
            image,
            "Waiting for rolling CSV data...",
            (left + 330, top + (bottom - top) // 2),
            scale=0.8,
            color=(160, 166, 180),
            thickness=2,
        )
    _draw_text(
        image,
        "Live fused uses camera candidates only; gaps mean rejected or unreliable.",
        (left, height - 20),
        scale=0.43,
        color=(145, 151, 165),
    )
    _draw_text(
        image,
        "Pulsoid is display-only  /  Q or Esc: close graph",
        (width - 380, height - 20),
        scale=0.43,
        color=(145, 151, 165),
    )
    return image


def _file_signature(paths: Sequence[Path]) -> tuple[tuple[int, int], ...]:
    signature = []
    for path in paths:
        try:
            stat = path.stat()
            signature.append((stat.st_size, stat.st_mtime_ns))
        except OSError:
            signature.append((0, 0))
    return tuple(signature)


def run_dashboard(
    face_csv: Path,
    left_eye_csv: Path,
    right_eye_csv: Path,
    *,
    history_seconds: float = 120.0,
    refresh_seconds: float = 0.25,
    duration_seconds: float | None = None,
    stale_exit_seconds: float | None = None,
    run_name: str | None = None,
) -> None:
    if history_seconds <= 0 or refresh_seconds <= 0:
        raise ValueError("dashboard history and refresh must be positive")
    paths = (face_csv, left_eye_csv, right_eye_csv)
    title = "ft-rPPG live comparison"
    window_open = False
    try:
        cv2.namedWindow(title, cv2.WINDOW_NORMAL)
        cv2.resizeWindow(title, 1280, 720)
        window_open = True
        started = time.monotonic()
        last_change = started
        previous_signature: tuple[tuple[int, int], ...] | None = None
        snapshot = DashboardSnapshot({})
        saw_data = False
        while True:
            now_ms = time.time_ns() // 1_000_000
            signature = _file_signature(paths)
            if signature != previous_signature:
                snapshot = load_dashboard_snapshot(*paths)
                previous_signature = signature
                last_change = time.monotonic()
            saw_data = saw_data or snapshot.latest_unix_ms is not None
            image = render_dashboard(
                snapshot,
                history_seconds=history_seconds,
                end_unix_ms=now_ms,
                run_name=run_name,
            )
            cv2.imshow(title, image)
            key = cv2.waitKey(max(1, int(round(refresh_seconds * 1000.0)))) & 0xFF
            if key in (27, ord("q"), ord("Q")):
                break
            try:
                visible = cv2.getWindowProperty(title, cv2.WND_PROP_VISIBLE)
            except cv2.error:
                break
            if visible < 1:
                break
            elapsed = time.monotonic() - started
            if duration_seconds is not None and elapsed >= duration_seconds + 5.0:
                break
            if (
                saw_data
                and stale_exit_seconds is not None
                and time.monotonic() - last_change >= stale_exit_seconds
            ):
                break
    except cv2.error as exc:
        raise RuntimeError("OpenCV could not open or update the dashboard window") from exc
    finally:
        if window_open:
            try:
                cv2.destroyWindow(title)
            except cv2.error:
                pass


def write_dashboard_screenshot(
    face_csv: Path,
    left_eye_csv: Path,
    right_eye_csv: Path,
    output_path: Path,
    *,
    history_seconds: float = 120.0,
    run_name: str | None = None,
) -> None:
    snapshot = load_dashboard_snapshot(face_csv, left_eye_csv, right_eye_csv)
    if snapshot.latest_unix_ms is None:
        raise ValueError("dashboard source CSV files contain no displayable data")
    image = render_dashboard(
        snapshot,
        history_seconds=history_seconds,
        end_unix_ms=snapshot.latest_unix_ms,
        run_name=run_name,
    )
    output_path.parent.mkdir(parents=True, exist_ok=True)
    if not cv2.imwrite(str(output_path), image):
        raise OSError(f"could not write dashboard screenshot: {output_path}")
