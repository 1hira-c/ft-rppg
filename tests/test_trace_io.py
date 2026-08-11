from pathlib import Path

import pytest

from pt_bpm.trace_io import read_trace_csv


def test_read_trace_csv(tmp_path: Path) -> None:
    path = tmp_path / "trace.csv"
    path.write_text(
        "time_seconds,observed_at_unix_ms,motion,saturation_fraction,roi_1_b,roi_1_g,roi_1_r\n"
        "0.0,1000,0.0,0.1,10,11,12\n"
        "0.1,1100,0.2,0.0,13,14,15\n",
        encoding="utf-8",
    )
    recording = read_trace_csv(path)
    assert recording.times.tolist() == [0.0, 0.1]
    assert recording.observed_at_unix_ms.tolist() == [1000, 1100]
    assert recording.traces.shape == (2, 1, 3)
    assert recording.duration_seconds == pytest.approx(0.1)


def test_read_trace_csv_rejects_non_monotonic_time(tmp_path: Path) -> None:
    path = tmp_path / "trace.csv"
    path.write_text(
        "time_seconds,observed_at_unix_ms,motion,saturation_fraction,roi_1_b,roi_1_g,roi_1_r\n"
        "0.1,1000,0,0,1,1,1\n"
        "0.0,1100,0,0,1,1,1\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="not monotonic"):
        read_trace_csv(path)
