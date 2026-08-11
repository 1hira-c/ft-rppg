import pytest

from pt_bpm.roi import NormalizedRoi, default_grid, parse_roi


def test_parse_roi() -> None:
    roi = parse_roi("0.1, 0.2, 0.3, 0.4")
    assert roi == NormalizedRoi(0.1, 0.2, 0.3, 0.4)
    assert roi.pixels((100, 200, 3)) == (20, 20, 60, 40)


@pytest.mark.parametrize("value", ["0,0,1", "x,0,1,1", "0.9,0,0.2,1", "0,0,-1,1"])
def test_invalid_roi(value: str) -> None:
    with pytest.raises(ValueError):
        parse_roi(value)


def test_default_grid_has_nine_non_overflowing_regions() -> None:
    rois = default_grid()
    assert len(rois) == 9
    assert all(roi.x + roi.width <= 1 and roi.y + roi.height <= 1 for roi in rois)
