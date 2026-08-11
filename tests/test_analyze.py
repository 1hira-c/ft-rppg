from pathlib import Path
from io import StringIO

import cv2
import numpy as np

from pt_bpm.analyze import analyze_source
from pt_bpm.roi import NormalizedRoi


class FlushCountingStringIO(StringIO):
    def __init__(self) -> None:
        super().__init__()
        self.flush_count = 0

    def flush(self) -> None:
        self.flush_count += 1
        super().flush()


def test_analyze_synthetic_grayscale_video(tmp_path: Path) -> None:
    fps = 20.0
    seconds = 16.0
    bpm = 84.0
    path = tmp_path / "pulse.avi"
    writer = cv2.VideoWriter(
        str(path), cv2.VideoWriter_fourcc(*"MJPG"), fps, (64, 48), isColor=True
    )
    assert writer.isOpened()
    try:
        for index in range(int(fps * seconds)):
            value = 110 + 12 * np.sin(2 * np.pi * (bpm / 60.0) * index / fps)
            frame = np.full((48, 64, 3), round(value), dtype=np.uint8)
            writer.write(frame)
    finally:
        writer.release()

    trace_csv = StringIO()
    rolling_csv = FlushCountingStringIO()
    summary = analyze_source(
        str(path),
        [NormalizedRoi(0.05, 0.05, 0.9, 0.9)],
        mode="gray",
        window_seconds=20,
        update_seconds=20,
        emit_candidates=True,
        csv_file=rolling_csv,
        trace_csv_file=trace_csv,
    )
    assert summary.frames_read == int(fps * seconds)
    assert summary.estimate.bpm is not None
    assert abs(summary.estimate.bpm - bpm) < 1.0
    trace_lines = trace_csv.getvalue().splitlines()
    assert len(trace_lines) == int(fps * seconds) + 1
    assert trace_lines[0].startswith("time_seconds,observed_at_unix_ms,motion,saturation_fraction")
    assert "roi_1_b,roi_1_g,roi_1_r" in trace_lines[0]
    assert rolling_csv.flush_count >= 2
    assert "candidate_bpms" in rolling_csv.getvalue().splitlines()[0]
    assert "motion_burden" in rolling_csv.getvalue().splitlines()[0]
