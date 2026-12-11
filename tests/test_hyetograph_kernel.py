"""Tests for private hyetograph generation primitives."""

import numpy as np
import pytest

from hms_commander import BalancedFrequencyStorm, FrequencyStorm
from hms_commander._hyetograph import (
    build_hyetograph_frame,
    incremental_depths_from_cumulative_pattern,
    incremental_depths_from_cumulative_values,
    resample_incremental_pattern,
    shift_incremental_peak,
)


def test_resample_incremental_pattern_preserves_unit_depth():
    pattern = np.array([0.25, 0.25, 0.25, 0.25])

    resampled = resample_incremental_pattern(pattern, target_intervals=8)

    assert len(resampled) == 8
    assert resampled.sum() == np.float64(1.0)


def test_cumulative_values_convert_to_incremental_depths():
    incremental = incremental_depths_from_cumulative_values(
        np.array([0, 25, 75, 100]),
        total_depth_inches=4.0,
        value_scale=100.0,
    )

    assert incremental.tolist() == [0.0, 1.0, 2.0, 1.0]


def test_cumulative_pattern_interpolation_preserves_total_depth():
    cumulative = np.linspace(0.0, 1.0, 11)

    incremental = incremental_depths_from_cumulative_pattern(
        cumulative,
        total_depth_inches=5.0,
        source_duration_min=10,
        time_interval_min=2,
    )

    assert len(incremental) == 6
    assert abs(incremental.sum() - 5.0) < 1e-12


def test_build_hyetograph_frame_contract():
    frame = build_hyetograph_frame(np.array([0.0, 1.0, 2.0]), time_interval_min=30)

    assert frame.columns.tolist() == ["hour", "incremental_depth", "cumulative_depth"]
    assert frame["hour"].tolist() == [0.0, 0.5, 1.0]
    assert frame["cumulative_depth"].tolist() == [0.0, 1.0, 3.0]


def _max_window_depths(increments, windows):
    cumulative = np.insert(np.cumsum(increments), 0, 0.0)
    return [(cumulative[w:] - cumulative[:-w]).max() for w in windows]


# 24-hour, 5-minute storm: 5, 15, 30, 60, 120, 180, 360, 720 and 1440 minutes
WINDOWS = [1, 3, 6, 12, 24, 36, 72, 144, 288]


@pytest.mark.parametrize("peak_pct", [25, 33, 50, 67, 75])
def test_peak_shift_preserves_nested_depths(peak_pct):
    reference = FrequencyStorm.generate_hyetograph(13.20)["incremental_depth"][1:]
    storm = FrequencyStorm.generate_hyetograph(13.20, peak_position_pct=peak_pct)
    increments = storm["incremental_depth"].to_numpy()[1:]

    assert int(increments.argmax()) == int(peak_pct * 288 / 100)
    assert sorted(increments) == pytest.approx(sorted(reference), abs=1e-12)
    # The bundled HMS pattern is not exactly monotone in its tails, so the windowed
    # maxima agree to about 1e-5. The earlier roll-and-rescale shift was off by 1e-2.
    assert _max_window_depths(increments, WINDOWS) == pytest.approx(
        _max_window_depths(reference, WINDOWS), rel=5e-5
    )


@pytest.mark.parametrize("peak_pct", [25, 33, 50, 75])
def test_peak_shift_matches_direct_alternating_block_storm(peak_pct):
    """Shifting a balanced storm equals building it at the target position."""
    blocks = np.sort(np.random.default_rng(0).random(96))[::-1]
    source = BalancedFrequencyStorm.alternating_blocks(blocks, 67)

    np.testing.assert_array_equal(
        shift_incremental_peak(source, peak_pct),
        BalancedFrequencyStorm.alternating_blocks(blocks, peak_pct),
    )
