from __future__ import annotations

import csv
from dataclasses import dataclass
import json
from pathlib import Path
import time
from typing import TextIO

import cv2
import numpy as np

from .roi import NormalizedRoi, RoiTraceExtractor, draw_rois
from .signal import PulseEstimate, estimate_pulse, extract_pulse_candidates
from .npcap_source import PaperTrackerUdpCapture
from .pulsoid import PulsoidCollector
from .window_capture import PaperTrackerPreviewCapture


@dataclass(frozen=True)
class AnalysisSummary:
    estimate: PulseEstimate
    frames_read: int
    mean_motion: float
    mean_saturation_fraction: float
    source: str
    pulsoid_enabled: bool
    pulsoid_sample_count: int
    pulsoid_latest_bpm: int | None
    pulsoid_mae_bpm: float | None
    pulsoid_error_type: str | None

    def to_dict(self) -> dict[str, object]:
        result: dict[str, object] = {
            **self.estimate.to_dict(),
            "frames_read": self.frames_read,
            "mean_motion": round(self.mean_motion, 5),
            "mean_saturation_fraction": round(self.mean_saturation_fraction, 5),
            "source": self.source,
        }
        if self.pulsoid_enabled:
            result["pulsoid"] = {
                "sample_count": self.pulsoid_sample_count,
                "latest_bpm": self.pulsoid_latest_bpm,
                "paired_mae_bpm": self.pulsoid_mae_bpm,
                "error_type": self.pulsoid_error_type,
            }
        return result


def _open_source(
    source: str,
) -> tuple[cv2.VideoCapture | PaperTrackerPreviewCapture | PaperTrackerUdpCapture, bool]:
    normalized_source = source.casefold()
    if normalized_source == "papertracker-window":
        return PaperTrackerPreviewCapture(), True
    if normalized_source in {"papertracker", "papertracker-udp"}:
        return PaperTrackerUdpCapture(channel="face"), True
    if normalized_source.startswith("papertracker:"):
        return PaperTrackerUdpCapture(channel=normalized_source.split(":", 1)[1]), True
    is_camera = source.isdecimal()
    capture_source: int | str = int(source) if is_camera else source
    if is_camera:
        capture = cv2.VideoCapture(capture_source, cv2.CAP_DSHOW)
        if not capture.isOpened():
            capture.release()
            capture = cv2.VideoCapture(capture_source)
    else:
        capture = cv2.VideoCapture(capture_source)
    if not capture.isOpened():
        raise RuntimeError(f"could not open video source: {source}")
    return capture, is_camera


def _window_start(timestamps: list[float], end: float, window_seconds: float) -> int:
    """Include the sample immediately before the time boundary when available."""
    boundary = max(timestamps[0], end - window_seconds)
    return max(0, int(np.searchsorted(timestamps, boundary, side="right")) - 1)


def analyze_source(
    source: str,
    rois: list[NormalizedRoi],
    *,
    mode: str = "gray",
    window_seconds: float = 20.0,
    update_seconds: float = 1.0,
    duration_seconds: float | None = None,
    preview: bool = False,
    quiet: bool = False,
    rolling_only: bool = False,
    emit_candidates: bool = False,
    csv_file: TextIO | None = None,
    trace_csv_file: TextIO | None = None,
    record_path: Path | None = None,
    pulsoid: PulsoidCollector | None = None,
) -> AnalysisSummary:
    capture, is_camera = _open_source(source)
    extractor = RoiTraceExtractor(rois)
    times: list[float] = []
    traces: list[np.ndarray] = []
    motions: list[float] = []
    baseline_motions: list[float] = []
    saturations: list[float] = []
    pulsoid_differences: list[float] = []
    last_compared_pulsoid_ms: int | None = None
    start_clock = time.perf_counter()
    fps = float(capture.get(cv2.CAP_PROP_FPS))
    if not np.isfinite(fps) or fps <= 0:
        fps = 30.0
    last_update = -update_seconds
    writer = None
    video_writer: cv2.VideoWriter | None = None
    if csv_file is not None:
        rolling_fields = [
            "time_seconds",
            "observed_at_unix_ms",
            "bpm",
            "confidence",
            "snr_db",
            "usable_roi_count",
            "reason",
            "pulsoid_bpm",
            "pulsoid_measured_at_unix_ms",
            "pulsoid_received_at_unix_ms",
        ]
        if emit_candidates:
            rolling_fields.extend(
                [
                    "candidate_bpms",
                    "candidate_relative_powers",
                    "candidate_roi_support",
                    "motion_burden",
                ]
            )
        writer = csv.DictWriter(
            csv_file,
            fieldnames=rolling_fields,
        )
        writer.writeheader()
        csv_file.flush()
    trace_writer = None
    if trace_csv_file is not None:
        trace_fields = ["time_seconds", "observed_at_unix_ms", "motion", "saturation_fraction"]
        for roi_index in range(len(rois)):
            trace_fields.extend(
                [f"roi_{roi_index + 1}_b", f"roi_{roi_index + 1}_g", f"roi_{roi_index + 1}_r"]
            )
        trace_writer = csv.DictWriter(trace_csv_file, fieldnames=trace_fields)
        trace_writer.writeheader()

    final_estimate = estimate_pulse(np.array([]), np.empty((0, len(rois), 3)), mode=mode)
    frame_index = 0
    if pulsoid is not None:
        pulsoid.start()
    try:
        while True:
            ok, frame = capture.read()
            if not ok:
                break
            if is_camera:
                timestamp = time.perf_counter() - start_clock
            else:
                position_ms = float(capture.get(cv2.CAP_PROP_POS_MSEC))
                timestamp = position_ms / 1000.0 if position_ms > 0 else frame_index / fps
            observed_at_ms = time.time_ns() // 1_000_000

            values, motion, saturation = extractor.extract(frame)
            times.append(timestamp)
            traces.append(values)
            motions.append(motion)
            if timestamp <= 20.0:
                baseline_motions.append(motion)
            saturations.append(saturation)
            frame_index += 1

            if trace_writer is not None:
                trace_row: dict[str, object] = {
                    "time_seconds": round(timestamp, 6),
                    "observed_at_unix_ms": observed_at_ms,
                    "motion": round(motion, 8),
                    "saturation_fraction": round(saturation, 8),
                }
                for roi_index, roi_values in enumerate(values):
                    trace_row[f"roi_{roi_index + 1}_b"] = roi_values[0]
                    trace_row[f"roi_{roi_index + 1}_g"] = roi_values[1]
                    trace_row[f"roi_{roi_index + 1}_r"] = roi_values[2]
                trace_writer.writerow(trace_row)

            if record_path is not None:
                if video_writer is None:
                    record_path.parent.mkdir(parents=True, exist_ok=True)
                    codec = "MJPG" if record_path.suffix.casefold() == ".avi" else "mp4v"
                    video_writer = cv2.VideoWriter(
                        str(record_path),
                        cv2.VideoWriter_fourcc(*codec),
                        fps,
                        (frame.shape[1], frame.shape[0]),
                        isColor=frame.ndim == 3,
                    )
                    if not video_writer.isOpened():
                        raise RuntimeError(f"could not open recording output: {record_path}")
                video_writer.write(frame)

            if timestamp - last_update >= update_seconds:
                first = _window_start(times, timestamp, window_seconds)
                final_estimate = estimate_pulse(
                    np.asarray(times[first:]), np.asarray(traces[first:]), mode=mode
                )
                candidate_result = None
                motion_burden = None
                if emit_candidates:
                    candidate_result = extract_pulse_candidates(
                        np.asarray(times[first:]),
                        np.asarray(traces[first:]),
                        mode=mode,
                    )
                    baseline_motion = max(
                        1e-8,
                        float(np.median(baseline_motions))
                        if baseline_motions
                        else 1e-8,
                    )
                    motion_burden = float(np.median(motions[first:])) / baseline_motion
                reference = pulsoid.latest() if pulsoid is not None else None
                reference_is_fresh = (
                    reference is not None
                    and observed_at_ms - reference.received_at_unix_ms <= 10_000
                )
                if (
                    reference_is_fresh
                    and reference is not None
                    and final_estimate.bpm is not None
                    and reference.measured_at_ms != last_compared_pulsoid_ms
                ):
                    pulsoid_differences.append(abs(final_estimate.bpm - reference.heart_rate))
                    last_compared_pulsoid_ms = reference.measured_at_ms
                if writer is not None:
                    rolling_row: dict[str, object] = {
                        "time_seconds": round(timestamp, 3),
                        "observed_at_unix_ms": observed_at_ms,
                        "bpm": final_estimate.bpm,
                        "confidence": final_estimate.confidence,
                        "snr_db": final_estimate.snr_db,
                        "usable_roi_count": final_estimate.usable_roi_count,
                        "reason": final_estimate.reason,
                        "pulsoid_bpm": (
                            reference.heart_rate if reference_is_fresh and reference else None
                        ),
                        "pulsoid_measured_at_unix_ms": (
                            reference.measured_at_ms if reference_is_fresh and reference else None
                        ),
                        "pulsoid_received_at_unix_ms": (
                            reference.received_at_unix_ms
                            if reference_is_fresh and reference
                            else None
                        ),
                    }
                    if emit_candidates and candidate_result is not None:
                        rolling_row.update(
                            {
                                "candidate_bpms": "|".join(
                                    str(candidate.bpm)
                                    for candidate in candidate_result.candidates
                                ),
                                "candidate_relative_powers": "|".join(
                                    str(candidate.relative_power)
                                    for candidate in candidate_result.candidates
                                ),
                                "candidate_roi_support": "|".join(
                                    str(candidate.roi_support)
                                    for candidate in candidate_result.candidates
                                ),
                                "motion_burden": (
                                    round(motion_burden, 4)
                                    if motion_burden is not None
                                    else None
                                ),
                            }
                        )
                    writer.writerow(rolling_row)
                    csv_file.flush()
                if not quiet:
                    if final_estimate.bpm is not None:
                        reference_label = (
                            f"  pulsoid={reference.heart_rate:3d}"
                            if reference_is_fresh and reference is not None
                            else ("  pulsoid=waiting" if pulsoid is not None else "")
                        )
                        print(
                            f"t={timestamp:6.1f}s  bpm={final_estimate.bpm:6.1f}  "
                            f"confidence={final_estimate.confidence:.2f}  "
                            f"snr={final_estimate.snr_db:.1f} dB{reference_label}"
                        )
                    elif pulsoid is not None:
                        reference_label = (
                            str(reference.heart_rate)
                            if reference_is_fresh and reference is not None
                            else "waiting"
                        )
                        print(
                            f"t={timestamp:6.1f}s  bpm=collecting  pulsoid={reference_label}"
                        )
                last_update = timestamp

                if rolling_only and len(times) > 1:
                    retain_after = timestamp - window_seconds - max(2.0, update_seconds)
                    discard = max(
                        0,
                        int(np.searchsorted(times, retain_after, side="right")) - 1,
                    )
                    if discard:
                        del times[:discard]
                        del traces[:discard]
                        del motions[:discard]
                        del saturations[:discard]

            if preview:
                display = frame.copy()
                draw_rois(display, rois)
                label = "collecting"
                if final_estimate.bpm is not None:
                    label = f"{final_estimate.bpm:.1f} BPM  conf {final_estimate.confidence:.2f}"
                if pulsoid is not None:
                    preview_reference = pulsoid.latest()
                    if preview_reference is not None:
                        label += f"  / Pulsoid {preview_reference.heart_rate}"
                cv2.putText(
                    display,
                    label,
                    (12, 28),
                    cv2.FONT_HERSHEY_SIMPLEX,
                    0.7,
                    (0, 255, 0),
                    2,
                    cv2.LINE_AA,
                )
                cv2.imshow("ft-rPPG experimental preview (Q/Esc to stop)", display)
                if cv2.waitKey(1) & 0xFF in (27, ord("q"), ord("Q")):
                    break

            if duration_seconds is not None and timestamp >= duration_seconds:
                break
    finally:
        capture.release()
        if video_writer is not None:
            video_writer.release()
        if pulsoid is not None:
            pulsoid.stop()
        if preview:
            cv2.destroyAllWindows()

    if times:
        first = _window_start(times, times[-1], window_seconds)
        final_estimate = estimate_pulse(
            np.asarray(times[first:]), np.asarray(traces[first:]), mode=mode
        )
    pulsoid_samples = pulsoid.samples() if pulsoid is not None else []
    return AnalysisSummary(
        estimate=final_estimate,
        frames_read=frame_index,
        mean_motion=float(np.mean(motions)) if motions else 0.0,
        mean_saturation_fraction=float(np.mean(saturations)) if saturations else 1.0,
        source=source,
        pulsoid_enabled=pulsoid is not None,
        pulsoid_sample_count=len(pulsoid_samples),
        pulsoid_latest_bpm=pulsoid_samples[-1].heart_rate if pulsoid_samples else None,
        pulsoid_mae_bpm=(
            round(float(np.mean(pulsoid_differences)), 3) if pulsoid_differences else None
        ),
        pulsoid_error_type=pulsoid.error_type if pulsoid is not None else None,
    )


def write_json(summary: AnalysisSummary, path: Path | None) -> None:
    content = json.dumps(summary.to_dict(), ensure_ascii=False, indent=2)
    if path is None:
        print(content)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content + "\n", encoding="utf-8")
