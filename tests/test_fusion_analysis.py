from pathlib import Path

from pt_bpm.fusion_analysis import (
    latest_reference_bpm,
    read_pulsoid_csv,
    window_reference_bpm,
)


def test_window_reference_uses_measurement_time_and_window_mean(tmp_path: Path) -> None:
    path = tmp_path / "pulsoid.csv"
    path.write_text(
        "measured_at_unix_ms,received_at_unix_ms,heart_rate\n"
        "1000,1500,60\n"
        "6000,6500,70\n"
        "11000,11500,80\n",
        encoding="utf-8",
    )
    reference = read_pulsoid_csv(path)
    assert window_reference_bpm(reference, end_unix_ms=12000, window_seconds=10) == 75.0
    assert window_reference_bpm(reference, end_unix_ms=500, window_seconds=10) is None
    assert latest_reference_bpm(reference, end_unix_ms=12000) == 80.0
    assert latest_reference_bpm(reference, end_unix_ms=500) is None
