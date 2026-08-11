from pt_bpm.fusion import (
    CandidateFrame,
    FusedCandidate,
    cluster_camera_candidates,
    track_candidate_path,
)
from pt_bpm.signal import PulseCandidate


def _candidate(bpm: float, power: float, rank: int = 1) -> PulseCandidate:
    return PulseCandidate(bpm=bpm, relative_power=power, roi_support=1.0, rank=rank)


def test_cluster_camera_candidates_prefers_three_camera_consensus() -> None:
    fused = cluster_camera_candidates(
        {
            "face": [_candidate(78.0, 1.0), _candidate(149.0, 0.9, 2)],
            "left-eye": [_candidate(77.5, 0.5, 2), _candidate(48.0, 1.0)],
            "right-eye": [_candidate(78.4, 0.6, 2), _candidate(54.0, 1.0)],
        }
    )
    assert fused
    assert abs(fused[0].bpm - 78.0) < 1.0
    assert fused[0].camera_count == 3


def test_track_candidate_path_uses_future_consensus_to_avoid_spike() -> None:
    frames = []
    for index in range(8):
        real = FusedCandidate(70.0 + index, 0.35, 3, ("face", "left-eye", "right-eye"), 1.0, 0.5)
        false = FusedCandidate(150.0, 0.8 if index == 3 else 0.05, 2, ("face", "left-eye"), 1.0, 0.8)
        frames.append(CandidateFrame(float(index), index * 1000, (false, real)))
    tracked = track_candidate_path(frames)
    assert all(item.bpm is not None and item.bpm < 100 for item in tracked)


def test_track_candidate_path_withholds_motion_contaminated_window() -> None:
    candidate = FusedCandidate(
        52.0, 0.9, 3, ("face", "left-eye", "right-eye"), 0.5, 0.9
    )
    frame = CandidateFrame(30.0, 30_000, (candidate,), motion_burden=2.2)
    tracked = track_candidate_path([frame])
    assert tracked[0].bpm is None
    assert tracked[0].reason == "motion_contaminated"


def test_motion_rejection_stays_latched_until_window_is_clean() -> None:
    candidate = FusedCandidate(
        72.0, 0.9, 3, ("face", "left-eye", "right-eye"), 0.5, 0.9
    )
    burdens = [1.0, 2.0, 1.5, 1.2]
    frames = [
        CandidateFrame(float(index), index * 1000, (candidate,), motion_burden=burden)
        for index, burden in enumerate(burdens)
    ]
    tracked = track_candidate_path(frames)
    assert [item.reason for item in tracked] == [
        None,
        "motion_contaminated",
        "motion_contaminated",
        None,
    ]
