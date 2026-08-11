import numpy as np
import pytest

from pt_bpm.signal import estimate_pulse, extract_pulse_candidates


def _synthetic_traces(*, bpm: float, seconds: float = 24.0, fps: float = 29.7):
    rng = np.random.default_rng(42)
    count = int(seconds * fps)
    intervals = np.clip(rng.normal(1.0 / fps, 0.0015, count), 0.01, None)
    times = np.cumsum(intervals)
    times -= times[0]
    phase = 2 * np.pi * (bpm / 60.0) * times
    rois = []
    for index in range(5):
        pulse = np.sin(phase + index * 0.07)
        baseline = 90 + 8 * index
        noise = rng.normal(0, 0.12, (count, 3))
        bgr = np.column_stack(
            [
                baseline + 0.15 * pulse,
                baseline + 0.70 * pulse,
                baseline + 0.28 * pulse,
            ]
        ) + noise
        rois.append(bgr)
    return times, np.stack(rois, axis=1)


def test_estimates_grayscale_pulse() -> None:
    times, traces = _synthetic_traces(bpm=78.0)
    estimate = estimate_pulse(times, traces, mode="gray")
    assert estimate.bpm is not None
    assert abs(estimate.bpm - 78.0) < 1.0
    assert estimate.usable_roi_count == 5
    assert estimate.confidence > 0.6

    candidates = extract_pulse_candidates(times, traces, mode="gray")
    assert candidates.reason is None
    assert candidates.candidates
    assert abs(candidates.candidates[0].bpm - 78.0) < 1.0
    assert candidates.candidates[0].relative_power == pytest.approx(1.0)


def test_estimates_pos_pulse() -> None:
    times, traces = _synthetic_traces(bpm=105.0)
    estimate = estimate_pulse(times, traces, mode="pos")
    assert estimate.bpm is not None
    assert abs(estimate.bpm - 105.0) < 1.0


def test_rejects_short_window() -> None:
    times, traces = _synthetic_traces(bpm=72.0, seconds=5.0)
    estimate = estimate_pulse(times, traces, mode="gray")
    assert estimate.bpm is None
    assert estimate.confidence == 0
    assert estimate.reason == "insufficient_duration"
