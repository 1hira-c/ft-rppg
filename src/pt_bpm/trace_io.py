from __future__ import annotations

import csv
from dataclasses import dataclass
from pathlib import Path

import numpy as np


@dataclass(frozen=True)
class TraceRecording:
    times: np.ndarray
    observed_at_unix_ms: np.ndarray
    traces: np.ndarray
    motion: np.ndarray
    saturation_fraction: np.ndarray

    @property
    def duration_seconds(self) -> float:
        if len(self.times) < 2:
            return 0.0
        return float(self.times[-1] - self.times[0])


def read_trace_csv(path: Path) -> TraceRecording:
    with path.open(newline="", encoding="utf-8") as csv_file:
        reader = csv.DictReader(csv_file)
        fieldnames = reader.fieldnames or []
        rows = list(reader)
    required = {"time_seconds", "observed_at_unix_ms", "motion", "saturation_fraction"}
    if not required.issubset(fieldnames):
        raise ValueError(f"trace CSV is missing required columns: {path}")

    roi_indices = sorted(
        {
            int(name.removeprefix("roi_").removesuffix("_b"))
            for name in fieldnames
            if name.startswith("roi_") and name.endswith("_b")
        }
    )
    if not roi_indices or roi_indices != list(range(1, len(roi_indices) + 1)):
        raise ValueError(f"trace CSV has invalid ROI columns: {path}")
    for roi_index in roi_indices:
        for channel in "bgr":
            if f"roi_{roi_index}_{channel}" not in fieldnames:
                raise ValueError(f"trace CSV has incomplete ROI columns: {path}")
    if not rows:
        raise ValueError(f"trace CSV is empty: {path}")

    try:
        times = np.asarray([float(row["time_seconds"]) for row in rows], dtype=np.float64)
        observed = np.asarray(
            [int(row["observed_at_unix_ms"]) for row in rows], dtype=np.int64
        )
        motion = np.asarray([float(row["motion"]) for row in rows], dtype=np.float64)
        saturation = np.asarray(
            [float(row["saturation_fraction"]) for row in rows], dtype=np.float64
        )
        traces = np.asarray(
            [
                [
                    [float(row[f"roi_{roi_index}_{channel}"]) for channel in "bgr"]
                    for roi_index in roi_indices
                ]
                for row in rows
            ],
            dtype=np.float64,
        )
    except (TypeError, ValueError, KeyError) as exc:
        raise ValueError(f"trace CSV contains invalid numeric data: {path}") from exc
    if np.any(np.diff(times) <= 0) or np.any(np.diff(observed) < 0):
        raise ValueError(f"trace CSV timestamps are not monotonic: {path}")
    return TraceRecording(times, observed, traces, motion, saturation)
