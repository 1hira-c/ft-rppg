from __future__ import annotations

import csv
from dataclasses import asdict, dataclass
import json
from pathlib import Path
from typing import Mapping, TextIO

import numpy as np

from .fusion import CandidateFrame, TrackedPulse, build_candidate_timeline, track_candidate_path
from .trace_io import read_trace_csv


@dataclass(frozen=True)
class ReferenceSeries:
    measured_at_unix_ms: np.ndarray
    heart_rate: np.ndarray


@dataclass(frozen=True)
class ReferenceMetrics:
    compared_count: int
    mean_absolute_error_bpm: float | None
    median_absolute_error_bpm: float | None
    bias_bpm: float | None
    within_5_bpm_fraction: float | None
    within_10_bpm_fraction: float | None


@dataclass(frozen=True)
class FusionSummary:
    trace_files: dict[str, str]
    window_seconds: float
    update_seconds: float
    mode: str
    frame_count: int
    estimate_count: int
    motion_rejected_count: int
    weak_consensus_count: int
    availability_fraction: float
    motion_reject_burden: float
    motion_recovery_burden: float
    max_observed_motion_burden: float
    first_bpm: float | None
    final_bpm: float | None
    reference_file: str | None
    reference_latest_metrics: ReferenceMetrics | None
    reference_window_metrics: ReferenceMetrics | None

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


@dataclass(frozen=True)
class FusionAnalysis:
    frames: tuple[CandidateFrame, ...]
    tracked: tuple[TrackedPulse, ...]
    reference_latest_bpms: tuple[float | None, ...]
    reference_window_bpms: tuple[float | None, ...]
    summary: FusionSummary


def read_pulsoid_csv(path: Path) -> ReferenceSeries:
    with path.open(newline="", encoding="utf-8") as csv_file:
        rows = list(csv.DictReader(csv_file))
    if not rows:
        raise ValueError(f"Pulsoid CSV is empty: {path}")
    try:
        measured = np.asarray(
            [int(row["measured_at_unix_ms"]) for row in rows], dtype=np.int64
        )
        heart_rate = np.asarray([float(row["heart_rate"]) for row in rows], dtype=np.float64)
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"Pulsoid CSV contains invalid data: {path}") from exc
    if np.any(np.diff(measured) < 0) or not np.all(np.isfinite(heart_rate)):
        raise ValueError(f"Pulsoid CSV values are not valid and monotonic: {path}")
    return ReferenceSeries(measured, heart_rate)


def window_reference_bpm(
    reference: ReferenceSeries,
    *,
    end_unix_ms: int,
    window_seconds: float,
) -> float | None:
    start_unix_ms = end_unix_ms - int(round(window_seconds * 1000.0))
    selected = (reference.measured_at_unix_ms > start_unix_ms) & (
        reference.measured_at_unix_ms <= end_unix_ms
    )
    if not np.any(selected):
        return None
    return round(float(np.mean(reference.heart_rate[selected])), 3)


def latest_reference_bpm(
    reference: ReferenceSeries,
    *,
    end_unix_ms: int,
    max_age_seconds: float = 10.0,
) -> float | None:
    index = int(np.searchsorted(reference.measured_at_unix_ms, end_unix_ms, side="right")) - 1
    if index < 0:
        return None
    age_ms = end_unix_ms - int(reference.measured_at_unix_ms[index])
    if age_ms > max_age_seconds * 1000.0:
        return None
    return round(float(reference.heart_rate[index]), 3)


def _reference_metrics(
    tracked: tuple[TrackedPulse, ...], reference_bpms: tuple[float | None, ...]
) -> ReferenceMetrics:
    differences = np.asarray(
        [
            item.bpm - reference
            for item, reference in zip(tracked, reference_bpms)
            if item.bpm is not None and reference is not None
        ],
        dtype=np.float64,
    )
    if not len(differences):
        return ReferenceMetrics(0, None, None, None, None, None)
    absolute = np.abs(differences)
    return ReferenceMetrics(
        compared_count=len(differences),
        mean_absolute_error_bpm=round(float(np.mean(absolute)), 3),
        median_absolute_error_bpm=round(float(np.median(absolute)), 3),
        bias_bpm=round(float(np.mean(differences)), 3),
        within_5_bpm_fraction=round(float(np.mean(absolute <= 5.0)), 4),
        within_10_bpm_fraction=round(float(np.mean(absolute <= 10.0)), 4),
    )


def analyze_trace_fusion(
    trace_paths: Mapping[str, Path],
    *,
    window_seconds: float = 30.0,
    update_seconds: float = 1.0,
    mode: str = "gray",
    reference_path: Path | None = None,
    max_motion_burden: float = 1.7,
    recovery_motion_burden: float = 1.3,
) -> FusionAnalysis:
    """Fuse camera traces first, then optionally score against a reference."""
    recordings = {camera: read_trace_csv(path) for camera, path in trace_paths.items()}
    frames = tuple(
        build_candidate_timeline(
            recordings,
            window_seconds=window_seconds,
            update_seconds=update_seconds,
            mode=mode,
        )
    )
    tracked = tuple(
        track_candidate_path(
            frames,
            max_motion_burden=max_motion_burden,
            recovery_motion_burden=recovery_motion_burden,
        )
    )

    # The reference is deliberately loaded only after the candidate path has
    # been fixed. It cannot influence candidate selection or confidence.
    reference_latest_bpms: tuple[float | None, ...] = (None,) * len(frames)
    reference_window_bpms: tuple[float | None, ...] = (None,) * len(frames)
    latest_metrics = None
    window_metrics = None
    if reference_path is not None:
        reference = read_pulsoid_csv(reference_path)
        reference_latest_bpms = tuple(
            latest_reference_bpm(reference, end_unix_ms=frame.observed_at_unix_ms)
            for frame in frames
        )
        reference_window_bpms = tuple(
            window_reference_bpm(
                reference,
                end_unix_ms=frame.observed_at_unix_ms,
                window_seconds=window_seconds,
            )
            for frame in frames
        )
        latest_metrics = _reference_metrics(tracked, reference_latest_bpms)
        window_metrics = _reference_metrics(tracked, reference_window_bpms)

    available = [item.bpm for item in tracked if item.bpm is not None]
    motion_rejected = sum(item.reason == "motion_contaminated" for item in tracked)
    weak_consensus = sum(item.reason == "weak_consensus" for item in tracked)
    summary = FusionSummary(
        trace_files={camera: str(path) for camera, path in trace_paths.items()},
        window_seconds=window_seconds,
        update_seconds=update_seconds,
        mode=mode,
        frame_count=len(frames),
        estimate_count=len(available),
        motion_rejected_count=motion_rejected,
        weak_consensus_count=weak_consensus,
        availability_fraction=round(len(available) / max(1, len(frames)), 4),
        motion_reject_burden=max_motion_burden,
        motion_recovery_burden=recovery_motion_burden,
        max_observed_motion_burden=round(
            max((frame.motion_burden for frame in frames), default=1.0), 4
        ),
        first_bpm=available[0] if available else None,
        final_bpm=available[-1] if available else None,
        reference_file=str(reference_path) if reference_path is not None else None,
        reference_latest_metrics=latest_metrics,
        reference_window_metrics=window_metrics,
    )
    return FusionAnalysis(
        frames,
        tracked,
        reference_latest_bpms,
        reference_window_bpms,
        summary,
    )


def write_fusion_csv(analysis: FusionAnalysis, csv_file: TextIO) -> None:
    fieldnames = [
        "time_seconds",
        "observed_at_unix_ms",
        "bpm",
        "confidence",
        "camera_count",
        "evidence",
        "reason",
        "motion_burden",
        "candidate_count",
        "candidate_bpms",
        "candidate_evidence",
        "reference_bpm",
        "error_bpm",
        "reference_window_mean_bpm",
        "window_error_bpm",
    ]
    writer = csv.DictWriter(csv_file, fieldnames=fieldnames)
    writer.writeheader()
    for frame, item, reference, window_reference in zip(
        analysis.frames,
        analysis.tracked,
        analysis.reference_latest_bpms,
        analysis.reference_window_bpms,
    ):
        writer.writerow(
            {
                "time_seconds": frame.time_seconds,
                "observed_at_unix_ms": frame.observed_at_unix_ms,
                "bpm": item.bpm,
                "confidence": item.confidence,
                "camera_count": item.camera_count,
                "evidence": item.evidence,
                "reason": item.reason,
                "motion_burden": frame.motion_burden,
                "candidate_count": len(frame.candidates),
                "candidate_bpms": "|".join(f"{candidate.bpm:.2f}" for candidate in frame.candidates),
                "candidate_evidence": "|".join(
                    f"{candidate.evidence:.6f}" for candidate in frame.candidates
                ),
                "reference_bpm": reference,
                "error_bpm": (
                    round(item.bpm - reference, 3)
                    if item.bpm is not None and reference is not None
                    else None
                ),
                "reference_window_mean_bpm": window_reference,
                "window_error_bpm": (
                    round(item.bpm - window_reference, 3)
                    if item.bpm is not None and window_reference is not None
                    else None
                ),
            }
        )


def write_fusion_json(summary: FusionSummary, path: Path | None) -> None:
    content = json.dumps(summary.to_dict(), ensure_ascii=False, indent=2)
    if path is None:
        print(content)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content + "\n", encoding="utf-8")
