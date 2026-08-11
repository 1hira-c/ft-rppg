from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Mapping, Sequence

import numpy as np

from .signal import PulseCandidate, extract_pulse_candidates
from .trace_io import TraceRecording


@dataclass(frozen=True)
class FusedCandidate:
    bpm: float
    evidence: float
    camera_count: int
    cameras: tuple[str, ...]
    spread_bpm: float
    geometric_power: float


@dataclass(frozen=True)
class CandidateFrame:
    time_seconds: float
    observed_at_unix_ms: int
    candidates: tuple[FusedCandidate, ...]
    motion_burden: float = 1.0


@dataclass(frozen=True)
class TrackedPulse:
    time_seconds: float
    observed_at_unix_ms: int
    bpm: float | None
    confidence: float
    camera_count: int
    evidence: float
    reason: str | None


def _boundary_weight(bpm: float) -> float:
    # Peaks crowded against the experimental search limits have repeatedly
    # represented drift or harmonics. Keep them available to the path solver,
    # but require substantially stronger temporal evidence.
    if bpm < 48.0:
        return 0.04
    if bpm < 55.0:
        return 0.20 + 0.80 * (bpm - 48.0) / 7.0
    if bpm > 165.0:
        return 0.35
    if bpm > 145.0:
        return 0.35 + 0.65 * (165.0 - bpm) / 20.0
    return 1.0


def cluster_camera_candidates(
    candidates_by_camera: Mapping[str, Sequence[PulseCandidate]],
    *,
    tolerance_bpm: float = 3.5,
) -> tuple[FusedCandidate, ...]:
    """Cluster nearby candidates while using at most one peak per camera."""
    if tolerance_bpm <= 0:
        raise ValueError("candidate tolerance must be positive")
    seeds = [candidate.bpm for candidates in candidates_by_camera.values() for candidate in candidates]
    discovered: dict[tuple[tuple[str, int], ...], FusedCandidate] = {}
    for seed in seeds:
        center = seed
        selected: dict[str, PulseCandidate] = {}
        for _ in range(3):
            selected = {}
            for camera, candidates in candidates_by_camera.items():
                nearby = [candidate for candidate in candidates if abs(candidate.bpm - center) <= tolerance_bpm]
                if nearby:
                    selected[camera] = min(
                        nearby,
                        key=lambda candidate: (
                            abs(candidate.bpm - center),
                            -candidate.relative_power,
                        ),
                    )
            if not selected:
                break
            center = float(np.median([candidate.bpm for candidate in selected.values()]))
        if len(selected) < 2:
            continue
        key = tuple(sorted((camera, candidate.rank) for camera, candidate in selected.items()))
        bpms = np.asarray([candidate.bpm for candidate in selected.values()])
        strengths = [
            max(0.01, candidate.relative_power)
            * (0.65 + 0.35 * candidate.roi_support)
            for candidate in selected.values()
        ]
        geometric_power = float(np.exp(np.mean(np.log(strengths))))
        spread = float(np.max(bpms) - np.min(bpms))
        camera_count = len(selected)
        support_weight = 1.0 if camera_count >= 3 else 0.32
        tightness = math.exp(-((spread / 4.0) ** 2))
        evidence = geometric_power * support_weight * tightness * _boundary_weight(center)
        fused = FusedCandidate(
            bpm=round(center, 3),
            evidence=round(float(np.clip(evidence, 0.0, 1.0)), 6),
            camera_count=camera_count,
            cameras=tuple(sorted(selected)),
            spread_bpm=round(spread, 3),
            geometric_power=round(geometric_power, 6),
        )
        previous = discovered.get(key)
        if previous is None or fused.evidence > previous.evidence:
            discovered[key] = fused
    return tuple(sorted(discovered.values(), key=lambda candidate: candidate.evidence, reverse=True))


def build_candidate_timeline(
    recordings: Mapping[str, TraceRecording],
    *,
    window_seconds: float = 30.0,
    update_seconds: float = 1.0,
    mode: str = "gray",
    candidate_limit: int = 8,
) -> list[CandidateFrame]:
    if len(recordings) < 2:
        raise ValueError("at least two camera traces are required")
    if window_seconds < 12 or update_seconds <= 0:
        raise ValueError("window must be at least 12 seconds and update must be positive")
    common_start_ms = max(int(recording.observed_at_unix_ms[0]) for recording in recordings.values())
    common_end_ms = min(int(recording.observed_at_unix_ms[-1]) for recording in recordings.values())
    if common_end_ms - common_start_ms < window_seconds * 1000:
        raise ValueError("camera traces do not have a long enough overlapping interval")

    motion_camera_names = [name for name in recordings if "eye" in name]
    if not motion_camera_names:
        motion_camera_names = list(recordings)
    baseline_end_ms = common_start_ms + int(round(min(20.0, window_seconds * 0.67) * 1000.0))
    motion_baselines: dict[str, float] = {}
    for camera in motion_camera_names:
        recording = recordings[camera]
        baseline_last = int(
            np.searchsorted(recording.observed_at_unix_ms, baseline_end_ms, side="right")
        )
        baseline_motion = recording.motion[:baseline_last]
        baseline_motion = baseline_motion[np.isfinite(baseline_motion)]
        motion_baselines[camera] = max(
            1e-8,
            float(np.median(baseline_motion)) if len(baseline_motion) else 1e-8,
        )

    frames = []
    for elapsed in np.arange(window_seconds, (common_end_ms - common_start_ms) / 1000.0, update_seconds):
        end_ms = int(round(common_start_ms + elapsed * 1000.0))
        start_ms = end_ms - int(round(window_seconds * 1000.0))
        per_camera: dict[str, tuple[PulseCandidate, ...]] = {}
        actual_end_times = []
        motion_ratios = []
        for camera, recording in recordings.items():
            last = int(np.searchsorted(recording.observed_at_unix_ms, end_ms, side="right"))
            first = max(
                0,
                int(np.searchsorted(recording.observed_at_unix_ms, start_ms, side="right")) - 1,
            )
            result = extract_pulse_candidates(
                recording.times[first:last],
                recording.traces[first:last],
                mode=mode,
                min_seconds=max(11.5, window_seconds * 0.96),
                limit=candidate_limit,
            )
            per_camera[camera] = result.candidates
            if camera in motion_baselines:
                window_motion = recording.motion[first:last]
                finite_motion = window_motion[np.isfinite(window_motion)]
                if len(finite_motion):
                    motion_ratios.append(
                        float(np.median(finite_motion)) / motion_baselines[camera]
                    )
            if last:
                actual_end_times.append(int(recording.observed_at_unix_ms[last - 1]))
        frames.append(
            CandidateFrame(
                time_seconds=round(float(elapsed), 3),
                observed_at_unix_ms=min(actual_end_times) if actual_end_times else end_ms,
                candidates=cluster_camera_candidates(per_camera),
                motion_burden=round(
                    float(np.median(motion_ratios)) if motion_ratios else 1.0,
                    4,
                ),
            )
        )
    return frames


def track_candidate_path(
    frames: Sequence[CandidateFrame],
    *,
    transition_bpm: float = 7.0,
    acceleration_bpm_per_second: float = 3.0,
    emission_weight: float = 0.45,
    min_output_evidence: float = 0.055,
    max_motion_burden: float = 1.7,
    recovery_motion_burden: float = 1.3,
) -> list[TrackedPulse]:
    """Select a globally smooth candidate path without using reference heart rate."""
    if transition_bpm <= 0 or acceleration_bpm_per_second <= 0 or emission_weight <= 0:
        raise ValueError("tracker weights must be positive")
    if max_motion_burden <= 1.0 or not 1.0 < recovery_motion_burden < max_motion_burden:
        raise ValueError("motion thresholds must satisfy 1 < recovery < rejection")
    if not frames:
        return []
    usable_indices = [index for index, frame in enumerate(frames) if frame.candidates]
    if not usable_indices:
        return [TrackedPulse(f.time_seconds, f.observed_at_unix_ms, None, 0.0, 0, 0.0, "no_consensus") for f in frames]
    usable_frames = [frames[index] for index in usable_indices]
    emissions = []
    soft_motion_burden = (max_motion_burden + recovery_motion_burden) / 2.0
    for frame in usable_frames:
        # Strong movement corrupts an entire FFT window even after movement
        # stops. Let the clean frames on both sides bridge it, but do not let a
        # large motion peak dominate the global path.
        motion_quality = (
            1.0
            if frame.motion_burden <= soft_motion_burden
            else max(
                0.03,
                math.exp(-3.0 * (frame.motion_burden - soft_motion_burden)),
            )
        )
        emissions.append(
            emission_weight
            * motion_quality
            * np.log(
                np.maximum(
                    1e-8,
                    np.asarray([candidate.evidence for candidate in frame.candidates]),
                )
            )
        )
    usable_path: list[int]
    if len(usable_frames) == 1:
        usable_path = [int(np.argmax(emissions[0]))]
    else:
        first = usable_frames[0]
        second = usable_frames[1]
        first_bpms = np.asarray([candidate.bpm for candidate in first.candidates])
        second_bpms = np.asarray([candidate.bpm for candidate in second.candidates])
        first_delta_time = max(1e-3, second.time_seconds - first.time_seconds)
        first_scale = transition_bpm * max(1.0, math.sqrt(first_delta_time))
        pair_scores = (
            emissions[0][:, None]
            + emissions[1][None, :]
            - ((second_bpms[None, :] - first_bpms[:, None]) / first_scale) ** 2
        )
        pair_scores -= float(np.max(pair_scores))
        pair_backpointers: list[np.ndarray | None] = [None, None]

        for usable_index in range(2, len(usable_frames)):
            previous_previous = usable_frames[usable_index - 2]
            previous = usable_frames[usable_index - 1]
            current = usable_frames[usable_index]
            prior_bpms = np.asarray(
                [candidate.bpm for candidate in previous_previous.candidates]
            )
            previous_bpms = np.asarray([candidate.bpm for candidate in previous.candidates])
            current_bpms = np.asarray([candidate.bpm for candidate in current.candidates])
            prior_dt = max(1e-3, previous.time_seconds - previous_previous.time_seconds)
            current_dt = max(1e-3, current.time_seconds - previous.time_seconds)
            transition_scale = transition_bpm * max(1.0, math.sqrt(current_dt))
            current_scores = np.empty((len(previous_bpms), len(current_bpms)))
            pointers = np.empty((len(previous_bpms), len(current_bpms)), dtype=np.int64)
            for previous_index, previous_bpm in enumerate(previous_bpms):
                prior_velocity = (previous_bpm - prior_bpms) / prior_dt
                for current_index, current_bpm in enumerate(current_bpms):
                    current_velocity = (current_bpm - previous_bpm) / current_dt
                    transition_penalty = ((current_bpm - previous_bpm) / transition_scale) ** 2
                    acceleration_penalty = (
                        (current_velocity - prior_velocity) / acceleration_bpm_per_second
                    ) ** 2
                    options = (
                        pair_scores[:, previous_index]
                        - transition_penalty
                        - acceleration_penalty
                    )
                    best_prior = int(np.argmax(options))
                    current_scores[previous_index, current_index] = (
                        emissions[usable_index][current_index] + options[best_prior]
                    )
                    pointers[previous_index, current_index] = best_prior
            current_scores -= float(np.max(current_scores))
            pair_scores = current_scores
            pair_backpointers.append(pointers)

        previous_index, current_index = np.unravel_index(
            int(np.argmax(pair_scores)), pair_scores.shape
        )
        usable_path = [0] * len(usable_frames)
        usable_path[-2] = int(previous_index)
        usable_path[-1] = int(current_index)
        for usable_index in range(len(usable_frames) - 1, 1, -1):
            pointers = pair_backpointers[usable_index]
            assert pointers is not None
            usable_path[usable_index - 2] = int(
                pointers[usable_path[usable_index - 1], usable_path[usable_index]]
            )

    # Empty frames are uncommon with overlapping traces. Preserve them as
    # unavailable rather than inventing a spectral candidate.
    path_indices: list[int | None] = [None] * len(frames)
    for frame_index, candidate_index in zip(usable_indices, usable_path):
        path_indices[frame_index] = candidate_index

    motion_contamination = []
    motion_latched = False
    for frame in frames:
        if frame.motion_burden >= max_motion_burden:
            motion_latched = True
        elif motion_latched and frame.motion_burden <= recovery_motion_burden:
            motion_latched = False
        motion_contamination.append(motion_latched)

    tracked = []
    previous_bpm: float | None = None
    for frame, candidate_index, contaminated in zip(
        frames, path_indices, motion_contamination
    ):
        if candidate_index is None or candidate_index >= len(frame.candidates):
            tracked.append(
                TrackedPulse(
                    frame.time_seconds,
                    frame.observed_at_unix_ms,
                    None,
                    0.0,
                    0,
                    0.0,
                    "no_consensus",
                )
            )
            continue
        candidate = frame.candidates[candidate_index]
        alternatives = [
            other.evidence
            for index, other in enumerate(frame.candidates)
            if index != candidate_index and abs(other.bpm - candidate.bpm) > 7.0
        ]
        strongest_alternative = max(alternatives, default=0.0)
        margin = candidate.evidence / max(1e-8, candidate.evidence + strongest_alternative)
        continuity = 1.0
        if previous_bpm is not None:
            continuity = math.exp(-((candidate.bpm - previous_bpm) / 10.0) ** 2)
        confidence = float(
            np.clip(
                (0.45 * candidate.evidence + 0.35 * margin + 0.20 * continuity)
                * (candidate.camera_count / 3.0),
                0.0,
                1.0,
            )
        )
        accepted = candidate.evidence >= min_output_evidence and not contaminated
        reason = None
        if contaminated:
            reason = "motion_contaminated"
        elif not accepted:
            reason = "weak_consensus"
        tracked.append(
            TrackedPulse(
                frame.time_seconds,
                frame.observed_at_unix_ms,
                round(candidate.bpm, 2) if accepted else None,
                round(confidence, 3) if accepted else 0.0,
                candidate.camera_count,
                candidate.evidence,
                reason,
            )
        )
        if accepted:
            previous_bpm = candidate.bpm
    return tracked
