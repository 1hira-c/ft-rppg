import csv
from pathlib import Path

import numpy as np

from pt_bpm.dashboard import (
    load_dashboard_snapshot,
    read_capture_csv,
    render_dashboard,
    write_dashboard_screenshot,
)


HEADER = (
    "time_seconds,observed_at_unix_ms,bpm,confidence,snr_db,usable_roi_count,reason,"
    "pulsoid_bpm,pulsoid_measured_at_unix_ms,pulsoid_received_at_unix_ms\n"
)


def _write_capture(
    path: Path,
    rows: list[tuple[int, float, float, float | None, int | None]],
) -> None:
    content = HEADER
    for timestamp, bpm, confidence, reference, measured_at in rows:
        content += (
            f"0,{timestamp},{bpm},{confidence},0,3,,"
            f"{reference if reference is not None else ''},"
            f"{measured_at if measured_at is not None else ''},\n"
        )
    path.write_text(content, encoding="utf-8")


def test_dashboard_loads_aligned_median_and_pulsoid(tmp_path: Path) -> None:
    face = tmp_path / "face.csv"
    left = tmp_path / "left.csv"
    right = tmp_path / "right.csv"
    _write_capture(face, [(1_000, 70, 0.8, None, None), (2_000, 72, 0.8, None, None)])
    _write_capture(left, [(1_010, 74, 0.7, None, None), (2_010, 76, 0.7, None, None)])
    _write_capture(
        right,
        [(1_005, 72, 0.9, 71, 900), (2_005, 74, 0.9, 73, 1_900)],
    )

    snapshot = load_dashboard_snapshot(face, left, right)
    assert [point.bpm for point in snapshot.series["fused"]] == [72.0, 74.0]
    assert snapshot.fused_status == "legacy_median"
    assert [point.bpm for point in snapshot.series["pulsoid"]] == [71.0, 73.0]
    assert snapshot.latest_unix_ms == 2_010

    image = render_dashboard(snapshot, history_seconds=120, end_unix_ms=2_010)
    assert image.shape == (720, 1280, 3)
    assert image.dtype == np.uint8
    assert np.unique(image.reshape(-1, 3), axis=0).shape[0] > 20


def test_dashboard_tolerates_partial_row_and_writes_screenshot(tmp_path: Path) -> None:
    paths = [tmp_path / f"camera-{index}.csv" for index in range(3)]
    for index, path in enumerate(paths):
        _write_capture(path, [(1_000 + index * 5, 68 + index, 0.8, None, None)])
    with paths[0].open("a", encoding="utf-8") as csv_file:
        csv_file.write("partial,row")
    assert len(read_capture_csv(paths[0]).estimates) == 1

    screenshot = tmp_path / "dashboard.png"
    write_dashboard_screenshot(*paths, screenshot, run_name="test-run")
    assert screenshot.exists()
    assert screenshot.stat().st_size > 10_000


def test_dashboard_fuses_candidates_and_rejects_motion(tmp_path: Path) -> None:
    fields = HEADER.strip().split(",") + [
        "candidate_bpms",
        "candidate_relative_powers",
        "candidate_roi_support",
        "motion_burden",
    ]
    specifications = {
        "face": ("70|150", "0.4|1.0"),
        "left": ("71|45", "0.5|1.0"),
        "right": ("69|55", "0.6|1.0"),
    }
    paths = {}
    for camera, (bpms, powers) in specifications.items():
        path = tmp_path / f"{camera}.csv"
        paths[camera] = path
        with path.open("w", newline="", encoding="utf-8") as csv_file:
            writer = csv.DictWriter(csv_file, fieldnames=fields)
            writer.writeheader()
            for timestamp, motion in [(1_000, 1.0), (2_000, 2.2)]:
                writer.writerow(
                    {
                        "time_seconds": timestamp / 1000,
                        "observed_at_unix_ms": timestamp,
                        "bpm": 150,
                        "confidence": 0.9,
                        "candidate_bpms": bpms,
                        "candidate_relative_powers": powers,
                        "candidate_roi_support": "1.0|1.0",
                        "motion_burden": motion,
                    }
                )

    snapshot = load_dashboard_snapshot(paths["face"], paths["left"], paths["right"])
    assert len(snapshot.series["fused"]) == 1
    assert abs(snapshot.series["fused"][0].bpm - 70.0) < 1.0
    assert snapshot.fused_status == "motion_contaminated"
