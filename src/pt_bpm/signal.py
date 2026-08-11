from __future__ import annotations

from dataclasses import asdict, dataclass
import math

import numpy as np


@dataclass(frozen=True)
class PulseEstimate:
    bpm: float | None
    confidence: float
    snr_db: float | None
    duration_seconds: float
    sample_rate_hz: float | None
    roi_count: int
    usable_roi_count: int
    roi_agreement_bpm: float | None
    mode: str
    reason: str | None = None

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


@dataclass(frozen=True)
class PulseCandidate:
    bpm: float
    relative_power: float
    roi_support: float
    rank: int


@dataclass(frozen=True)
class PulseCandidateResult:
    candidates: tuple[PulseCandidate, ...]
    duration_seconds: float
    sample_rate_hz: float | None
    usable_roi_count: int
    reason: str | None = None


def _empty_estimate(
    *, duration: float, roi_count: int, mode: str, reason: str
) -> PulseEstimate:
    return PulseEstimate(
        bpm=None,
        confidence=0.0,
        snr_db=None,
        duration_seconds=max(0.0, duration),
        sample_rate_hz=None,
        roi_count=roi_count,
        usable_roi_count=0,
        roi_agreement_bpm=None,
        mode=mode,
        reason=reason,
    )


def _detrend_and_normalize(values: np.ndarray) -> np.ndarray | None:
    if not np.all(np.isfinite(values)):
        return None
    mean = float(np.mean(values))
    if abs(mean) < 1e-9:
        return None
    normalized = values / mean - 1.0
    axis = np.linspace(-1.0, 1.0, len(normalized))
    slope, offset = np.polyfit(axis, normalized, 1)
    detrended = normalized - (slope * axis + offset)
    deviation = float(np.std(detrended))
    if deviation < 1e-10:
        return None
    return detrended / deviation


def _pos_signal(bgr: np.ndarray) -> np.ndarray | None:
    """Plane-orthogonal-to-skin projection for a window of BGR means."""
    if not np.all(np.isfinite(bgr)):
        return None
    rgb = bgr[:, ::-1].astype(np.float64)
    means = np.mean(rgb, axis=0)
    if np.any(np.abs(means) < 1e-9):
        return None
    normalized = rgb / means
    first = normalized[:, 1] - normalized[:, 2]
    second = normalized[:, 1] + normalized[:, 2] - 2.0 * normalized[:, 0]
    second_std = float(np.std(second))
    if second_std < 1e-10:
        return None
    projected = first + (float(np.std(first)) / second_std) * second
    axis = np.linspace(-1.0, 1.0, len(projected))
    slope, offset = np.polyfit(axis, projected, 1)
    projected -= slope * axis + offset
    deviation = float(np.std(projected))
    return projected / deviation if deviation >= 1e-10 else None


def _trace_for_mode(bgr: np.ndarray, mode: str) -> np.ndarray | None:
    if mode == "pos":
        return _pos_signal(bgr)
    if mode == "green":
        return _detrend_and_normalize(bgr[:, 1])
    if mode == "gray":
        # ITU-R BT.601 luma coefficients, applied to OpenCV's BGR order.
        gray = bgr @ np.array([0.114, 0.587, 0.299])
        return _detrend_and_normalize(gray)
    raise ValueError(f"unsupported mode: {mode}")


def extract_pulse_candidates(
    times: np.ndarray,
    traces: np.ndarray,
    *,
    mode: str = "gray",
    min_bpm: float = 42.0,
    max_bpm: float = 180.0,
    min_seconds: float = 12.0,
    limit: int = 8,
    separation_bpm: float = 5.0,
) -> PulseCandidateResult:
    """Return separated spectral candidates instead of committing to one peak."""
    times = np.asarray(times, dtype=np.float64)
    traces = np.asarray(traces, dtype=np.float64)
    duration = float(times[-1] - times[0]) if len(times) >= 2 else 0.0
    if mode not in {"gray", "green", "pos"}:
        raise ValueError("mode must be one of: gray, green, pos")
    if limit < 1 or separation_bpm <= 0:
        raise ValueError("candidate limit and separation must be positive")
    if traces.ndim != 3 or traces.shape[2] != 3 or len(times) != len(traces):
        return PulseCandidateResult((), duration, None, 0, "invalid_input_shape")
    if len(times) < 8 or duration < min_seconds:
        return PulseCandidateResult((), duration, None, 0, "insufficient_duration")
    if min_bpm <= 0 or max_bpm <= min_bpm:
        raise ValueError("invalid BPM range")

    valid_times = np.isfinite(times)
    times = times[valid_times]
    traces = traces[valid_times]
    order = np.argsort(times, kind="stable")
    times = times[order]
    traces = traces[order]
    unique = np.concatenate(([True], np.diff(times) > 1e-6))
    times = times[unique]
    traces = traces[unique]
    if len(times) < 8:
        return PulseCandidateResult((), duration, None, 0, "insufficient_samples")

    intervals = np.diff(times)
    median_interval = float(np.median(intervals))
    if not math.isfinite(median_interval) or median_interval <= 0:
        return PulseCandidateResult((), duration, None, 0, "invalid_timestamps")
    sample_rate = 1.0 / median_interval
    if sample_rate < 2.2 * max_bpm / 60.0:
        return PulseCandidateResult((), duration, sample_rate, 0, "sample_rate_too_low")

    uniform_times = np.arange(times[0], times[-1], median_interval)
    if len(uniform_times) < 8:
        return PulseCandidateResult((), duration, sample_rate, 0, "insufficient_samples")
    nfft = max(2048, 1 << int(math.ceil(math.log2(len(uniform_times)))))
    frequencies = np.fft.rfftfreq(nfft, d=median_interval)
    band = (frequencies >= min_bpm / 60.0) & (frequencies <= max_bpm / 60.0)
    band_frequencies = frequencies[band]
    if not np.any(band):
        return PulseCandidateResult((), duration, sample_rate, 0, "empty_frequency_band")

    spectra: list[np.ndarray] = []
    weights: list[float] = []
    window = np.hanning(len(uniform_times))
    for roi_index in range(traces.shape[1]):
        roi_bgr = traces[:, roi_index, :]
        if np.mean(np.all(np.isfinite(roi_bgr), axis=1)) < 0.85:
            continue
        interpolated = np.column_stack(
            [np.interp(uniform_times, times, roi_bgr[:, channel]) for channel in range(3)]
        )
        pulse = _trace_for_mode(interpolated, mode)
        if pulse is None:
            continue
        spectrum = np.abs(np.fft.rfft(pulse * window, n=nfft)) ** 2
        band_power = spectrum[band]
        total = float(np.sum(band_power))
        if not math.isfinite(total) or total <= 1e-12:
            continue
        normalized = band_power / total
        strongest = int(np.argmax(normalized))
        near_strongest = np.abs(band_frequencies - band_frequencies[strongest]) <= 0.10
        signal_power = float(np.sum(normalized[near_strongest]))
        prominence = signal_power / max(1e-12, 1.0 - signal_power)
        spectra.append(normalized)
        weights.append(float(np.clip(prominence, 0.05, 20.0)))
    if not spectra:
        return PulseCandidateResult((), duration, sample_rate, 0, "no_usable_roi")

    stacked = np.stack(spectra)
    fused = np.average(stacked, axis=0, weights=np.asarray(weights))
    selected: list[tuple[int, float]] = []
    for peak_index in np.argsort(fused)[::-1]:
        bpm = float(band_frequencies[peak_index] * 60.0)
        if all(abs(bpm - existing_bpm) >= separation_bpm for _, existing_bpm in selected):
            selected.append((int(peak_index), bpm))
        if len(selected) >= limit:
            break

    integrated_powers = []
    roi_powers: list[np.ndarray] = []
    for peak_index, _ in selected:
        near = np.abs(band_frequencies - band_frequencies[peak_index]) <= 0.10
        integrated_powers.append(float(np.sum(fused[near])))
        roi_powers.append(np.sum(stacked[:, near], axis=1))
    strongest_power = max(integrated_powers)
    roi_power_matrix = np.column_stack(roi_powers)
    strongest_per_roi = np.maximum(1e-12, np.max(roi_power_matrix, axis=1))

    candidate_parts = []
    for selected_index, ((peak_index, _), power) in enumerate(
        zip(selected, integrated_powers)
    ):
        peak_bin = float(peak_index)
        if 0 < peak_index < len(fused) - 1:
            left, center, right = fused[peak_index - 1 : peak_index + 2]
            denominator = left - 2.0 * center + right
            if abs(denominator) > 1e-15:
                peak_bin += float(np.clip(0.5 * (left - right) / denominator, -0.5, 0.5))
        frequency_step = (
            float(band_frequencies[1] - band_frequencies[0])
            if len(band_frequencies) > 1
            else 0.0
        )
        interpolated_bpm = float((band_frequencies[0] + peak_bin * frequency_step) * 60.0)
        support = float(
            np.mean(roi_power_matrix[:, selected_index] / strongest_per_roi >= 0.25)
        )
        candidate_parts.append((power, interpolated_bpm, support))

    candidates = []
    for rank, (power, interpolated_bpm, support) in enumerate(
        sorted(candidate_parts, reverse=True), start=1
    ):
        candidates.append(
            PulseCandidate(
                bpm=round(interpolated_bpm, 3),
                relative_power=round(power / strongest_power, 6),
                roi_support=round(support, 6),
                rank=rank,
            )
        )
    return PulseCandidateResult(
        tuple(candidates),
        round(duration, 6),
        round(sample_rate, 6),
        len(spectra),
    )


def estimate_pulse(
    times: np.ndarray,
    traces: np.ndarray,
    *,
    mode: str = "gray",
    min_bpm: float = 42.0,
    max_bpm: float = 180.0,
    min_seconds: float = 12.0,
) -> PulseEstimate:
    """Estimate heart rate from timestamped per-ROI BGR spatial means.

    ``traces`` has shape ``(frames, rois, 3)``. Samples are resampled to a
    uniform timeline before spectral analysis. Each ROI is normalized on its
    own, then the normalized spectra are combined using peak prominence.
    """
    times = np.asarray(times, dtype=np.float64)
    traces = np.asarray(traces, dtype=np.float64)
    roi_count = traces.shape[1] if traces.ndim >= 2 else 0
    duration = float(times[-1] - times[0]) if len(times) >= 2 else 0.0

    if mode not in {"gray", "green", "pos"}:
        raise ValueError("mode must be one of: gray, green, pos")
    if traces.ndim != 3 or traces.shape[2] != 3 or len(times) != len(traces):
        return _empty_estimate(
            duration=duration, roi_count=roi_count, mode=mode, reason="invalid_input_shape"
        )
    if len(times) < 8 or duration < min_seconds:
        return _empty_estimate(
            duration=duration, roi_count=roi_count, mode=mode, reason="insufficient_duration"
        )
    if min_bpm <= 0 or max_bpm <= min_bpm:
        raise ValueError("invalid BPM range")

    valid_times = np.isfinite(times)
    times = times[valid_times]
    traces = traces[valid_times]
    order = np.argsort(times, kind="stable")
    times = times[order]
    traces = traces[order]
    unique = np.concatenate(([True], np.diff(times) > 1e-6))
    times = times[unique]
    traces = traces[unique]
    if len(times) < 8:
        return _empty_estimate(
            duration=duration, roi_count=roi_count, mode=mode, reason="insufficient_samples"
        )

    intervals = np.diff(times)
    median_interval = float(np.median(intervals))
    if not math.isfinite(median_interval) or median_interval <= 0:
        return _empty_estimate(
            duration=duration, roi_count=roi_count, mode=mode, reason="invalid_timestamps"
        )
    sample_rate = 1.0 / median_interval
    if sample_rate < 2.2 * max_bpm / 60.0:
        return _empty_estimate(
            duration=duration, roi_count=roi_count, mode=mode, reason="sample_rate_too_low"
        )

    uniform_times = np.arange(times[0], times[-1], median_interval)
    if len(uniform_times) < 8:
        return _empty_estimate(
            duration=duration, roi_count=roi_count, mode=mode, reason="insufficient_samples"
        )

    nfft = max(2048, 1 << int(math.ceil(math.log2(len(uniform_times)))))
    frequencies = np.fft.rfftfreq(nfft, d=median_interval)
    band = (frequencies >= min_bpm / 60.0) & (frequencies <= max_bpm / 60.0)
    band_frequencies = frequencies[band]
    if not np.any(band):
        return _empty_estimate(
            duration=duration, roi_count=roi_count, mode=mode, reason="empty_frequency_band"
        )

    spectra: list[np.ndarray] = []
    peak_bpms: list[float] = []
    weights: list[float] = []
    window = np.hanning(len(uniform_times))

    for roi_index in range(roi_count):
        roi_bgr = traces[:, roi_index, :]
        if np.mean(np.all(np.isfinite(roi_bgr), axis=1)) < 0.85:
            continue
        interpolated = np.column_stack(
            [np.interp(uniform_times, times, roi_bgr[:, channel]) for channel in range(3)]
        )
        pulse = _trace_for_mode(interpolated, mode)
        if pulse is None:
            continue
        spectrum = np.abs(np.fft.rfft(pulse * window, n=nfft)) ** 2
        band_power = spectrum[band]
        total = float(np.sum(band_power))
        if not math.isfinite(total) or total <= 1e-12:
            continue
        normalized_spectrum = band_power / total
        peak_index = int(np.argmax(normalized_spectrum))
        peak_frequency = float(band_frequencies[peak_index])
        # Power near the fundamental. A 0.1 Hz neighborhood is broad enough
        # for a 12-30 second window without rewarding the whole search band.
        near_peak = np.abs(band_frequencies - peak_frequency) <= 0.10
        signal_power = float(np.sum(normalized_spectrum[near_peak]))
        noise_power = max(1e-12, 1.0 - signal_power)
        prominence = signal_power / noise_power
        spectra.append(normalized_spectrum)
        peak_bpms.append(peak_frequency * 60.0)
        weights.append(float(np.clip(prominence, 0.05, 20.0)))

    if not spectra:
        result = _empty_estimate(
            duration=duration, roi_count=roi_count, mode=mode, reason="no_usable_roi"
        )
        return PulseEstimate(**{**result.to_dict(), "sample_rate_hz": sample_rate})

    stacked = np.stack(spectra)
    weight_array = np.asarray(weights)
    fused = np.average(stacked, axis=0, weights=weight_array)
    peak_index = int(np.argmax(fused))

    # Quadratic interpolation reduces visible quantization in the reported BPM.
    peak_bin = float(peak_index)
    if 0 < peak_index < len(fused) - 1:
        left, center, right = fused[peak_index - 1 : peak_index + 2]
        denominator = left - 2.0 * center + right
        if abs(denominator) > 1e-15:
            peak_bin += float(np.clip(0.5 * (left - right) / denominator, -0.5, 0.5))
    frequency_step = float(band_frequencies[1] - band_frequencies[0]) if len(band_frequencies) > 1 else 0.0
    peak_frequency = float(band_frequencies[0] + peak_bin * frequency_step)
    bpm = peak_frequency * 60.0

    near_peak = np.abs(band_frequencies - peak_frequency) <= 0.10
    signal_power = float(np.sum(fused[near_peak]))
    noise_power = max(1e-12, float(np.sum(fused[~near_peak])))
    snr_db = 10.0 * math.log10(signal_power / noise_power)

    peak_array = np.asarray(peak_bpms)
    agreement = float(np.median(np.abs(peak_array - np.median(peak_array))))
    agreement_score = float(np.clip(1.0 - agreement / 18.0, 0.0, 1.0))
    snr_score = float(np.clip((snr_db + 8.0) / 18.0, 0.0, 1.0))
    jitter = float(np.median(np.abs(intervals - median_interval)) / median_interval)
    timing_score = float(np.clip(1.0 - 4.0 * jitter, 0.0, 1.0))
    duration_score = float(np.clip((duration - min_seconds + 2.0) / 10.0, 0.15, 1.0))
    roi_score = float(np.clip(len(spectra) / min(4, max(1, roi_count)), 0.25, 1.0))
    confidence = duration_score * roi_score * (
        0.45 * snr_score + 0.35 * agreement_score + 0.20 * timing_score
    )

    return PulseEstimate(
        bpm=round(bpm, 2),
        confidence=round(float(np.clip(confidence, 0.0, 1.0)), 3),
        snr_db=round(snr_db, 2),
        duration_seconds=round(duration, 3),
        sample_rate_hz=round(sample_rate, 3),
        roi_count=roi_count,
        usable_roi_count=len(spectra),
        roi_agreement_bpm=round(agreement, 2),
        mode=mode,
        reason=None,
    )
