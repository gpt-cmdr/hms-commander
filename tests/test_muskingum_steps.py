"""Muskingum sub-reach sizing in HmsBasinBuilder (positivity of routing weights)."""

from __future__ import annotations

import logging
import math

import pytest

from hms_commander import HmsBasinBuilder


def _weights(k_hours: float, x: float, dt_minutes: float, steps: int):
    """Muskingum C1, C2, C3 for one of ``steps`` sub-reaches (computed independently)."""
    k_sub = k_hours * 60.0 / steps
    denom = 2.0 * k_sub * (1.0 - x) + dt_minutes
    c1 = (dt_minutes - 2.0 * k_sub * x) / denom
    c2 = (dt_minutes + 2.0 * k_sub * x) / denom
    c3 = (2.0 * k_sub * (1.0 - x) - dt_minutes) / denom
    return c1, c2, c3


def test_spring_creek_witness_hardcoded_five_steps_is_negative():
    """K = 4 hr, X = 0.2, dt = 5 min with the old fixed N = 5 gives C1 < 0."""
    c1, _, _ = _weights(4.0, 0.2, 5.0, 5)
    assert c1 == pytest.approx(-14.2 / 81.8)
    assert c1 < 0


def test_spring_creek_witness_safe_steps_are_non_negative():
    steps = HmsBasinBuilder.compute_safe_muskingum_steps(4.0, 0.2, 5.0)
    assert steps == 48  # K / dt = 240 / 5, centre of the stable range [19.2, 76.8]
    c1, c2, c3 = _weights(4.0, 0.2, 5.0, steps)
    assert min(c1, c2, c3) >= 0
    assert c1 + c2 + c3 == pytest.approx(1.0)
    # First routed step of a dry start with a unit inflow pulse stays non-negative.
    assert c1 * 100.0 >= 0


@pytest.mark.parametrize(
    "k_hours,x,dt_minutes",
    [
        (1.0, 0.2, 5.0),
        (4.0, 0.2, 5.0),
        (4.0, 0.2, 15.0),
        (0.5, 0.0, 1.0),
        (10.0, 0.3, 60.0),
        (2.0, 1.0 / 3.0, 10.0),
        (3.0, 0.5, 60.0),   # K / dt = 3 is an integer, so N = 3 is admissible
        (1.0, 0.2, 96.0),   # dt = 2 K (1 - X): N = 1 sits on the upper bound
    ],
)
def test_steps_lie_in_positivity_cone(k_hours, x, dt_minutes):
    steps = HmsBasinBuilder.compute_safe_muskingum_steps(k_hours, x, dt_minutes)
    k_minutes = k_hours * 60.0
    assert steps >= 1
    assert 2.0 * k_minutes * x / dt_minutes <= steps + 1e-9
    assert steps <= 2.0 * k_minutes * (1.0 - x) / dt_minutes + 1e-9
    assert min(_weights(k_hours, x, dt_minutes, steps)) >= -1e-12


@pytest.mark.parametrize(
    "k_hours,x,dt_minutes,expected",
    [
        (4.0, 0.6, 5.0, 48),    # X > 0.5: range is empty
        (1.0, 0.2, 120.0, 1),   # dt > 2 K (1 - X): even N = 1 gives C3 < 0
        (1.1, 0.5, 60.0, 1),    # X = 0.5 with non-integer K / dt
    ],
)
def test_no_admissible_steps_warns_and_falls_back(k_hours, x, dt_minutes, expected, caplog):
    with caplog.at_level(logging.WARNING):
        steps = HmsBasinBuilder.compute_safe_muskingum_steps(k_hours, x, dt_minutes)
    assert steps == expected
    assert "No Muskingum sub-reach count" in caplog.text


@pytest.mark.parametrize(
    "k_hours,x,dt_minutes",
    [(0.0, 0.2, 5.0), (-1.0, 0.2, 5.0), (1.0, -0.1, 5.0), (1.0, 0.2, 0.0),
     (math.inf, 0.2, 5.0), (1.0, math.nan, 5.0)],
)
def test_invalid_arguments_raise(k_hours, x, dt_minutes):
    with pytest.raises(ValueError):
        HmsBasinBuilder.compute_safe_muskingum_steps(k_hours, x, dt_minutes)
