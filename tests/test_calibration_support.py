"""Regression checks for fixed observation support and separate crest windows."""

import numpy as np
import pandas as pd
import pytest

from hms_commander import HmsCalibration, HmsDss, HmsExamples


def test_full_grid_preserves_raw_scores_and_negative_nse():
    grid = pd.date_range("2020-01-01", periods=4, freq="h", tz="UTC")
    obs = pd.Series([1, 2, 9, 3], grid)
    sim = obs * 3
    raw = HmsCalibration.fit_statistics(sim, obs, expected_index=grid)
    scores = HmsCalibration.evaluate_candidates(
        {"scaled": sim[::-1], "perfect": obs}, obs, expected_index=grid
    ).set_index("candidate")
    scaled = scores.loc["scaled"]
    for key, value in raw.items():
        assert scaled[key] == pytest.approx(value)
    assert scaled.nse_for_ranking == scaled.nse < 0
    assert scaled.eligible_nse and scaled.eligible_peak_timing_error_min
    assert scaled.window_complete and scaled.eligible_volume_error_pct
    assert scores.loc["perfect", "nse_for_ranking"] == 1
    assert scores.window.tolist() == ["full", "full"]


@pytest.mark.parametrize("value", [np.nan, np.inf, -np.inf, -901, -902])
def test_missing_crest_cannot_earn_a_perfect_score(value):
    grid = pd.date_range("2020-01-01", periods=3, freq="5min")
    obs = pd.Series([1, 100, 3], grid)
    sim = pd.Series([1, value, 3], grid)
    rows = HmsCalibration.evaluate_candidates(
        {"gap": sim, "complete": obs * 0.9}, obs, expected_index=grid
    ).set_index("candidate")
    gap = rows.loc["gap"]
    assert gap.nse == 1 and gap.n_compared == 2
    assert gap.missing_required == gap.missing_simulated == (grid[1],)
    assert gap.observed_peak_time == grid[1] and not gap.observed_peak_paired
    assert not gap.window_complete
    assert not gap.filter(like="eligible_").any()
    assert np.isnan(gap.nse_for_ranking)
    assert rows.nse_for_ranking.idxmax() == "complete"
    assert rows.loc["complete", "n_compared"] == 3


def test_observed_mask_is_fixed_even_with_shared_gaps_and_decimation():
    grid = pd.date_range("2020-01-01", periods=6, freq="h")
    flow = pd.Series([1, 6, 4, 5, 3, 2], grid)
    obs = flow[::2]
    rows = HmsCalibration.evaluate_candidates(
        {"shared": obs, "extra_gap": obs.drop(grid[2]), "all": flow},
        obs,
        expected_index=grid,
    ).set_index("candidate")
    shared = rows.loc["shared"]
    assert shared.n_expected == 6 and shared.coverage == 0.5
    assert shared.missing_observed == shared.missing_simulated == tuple(grid[1::2])
    assert shared.observed_peak_paired and shared.simulated_peak_paired
    assert not shared.window_complete and not shared.eligible_peak_error_pct
    assert not shared.eligible_peak_timing_error_min
    assert not shared.eligible_volume_error_pct and np.isnan(shared.volume_error_pct)
    assert shared.nse_for_ranking == rows.loc["all", "nse_for_ranking"] == 1
    assert rows.n_observed.tolist() == [3, 3, 3]
    assert rows.loc["extra_gap", "missing_required"] == (grid[2],)
    assert not rows.loc["extra_gap", "eligible_nse"]


def test_extra_timestamps_and_no_pairs_remain_visible():
    grid = pd.date_range("2020-01-01", periods=4, freq="h")
    obs = pd.Series([1, 6, 4, 2], grid)
    shifted = obs.shift(1, freq="h")
    rows = HmsCalibration.evaluate_candidates(
        {"offset": shifted, "empty": obs[:0]}, obs, expected_index=grid
    ).set_index("candidate")
    offset, empty = rows.loc["offset"], rows.loc["empty"]
    assert offset.extra_simulated == (shifted.index[-1],)
    assert offset.missing_required == (grid[0],)
    assert offset.n_compared == 3 and not offset.eligible_nse
    assert empty.n_compared == empty.n_simulated == 0 and empty.n_observed == 4
    assert empty.coverage == 0 and empty.missing_required == tuple(grid)
    assert not empty.filter(like="eligible_").any()
    assert np.isnan(empty.nse) and pd.isna(empty.simulated_peak_time)
    extra = HmsCalibration.evaluate_candidates(
        {"exact": obs},
        obs,
        expected_index=grid[:-1],
        event_windows={"first": (grid[0], grid[1])},
    ).set_index("window")
    assert extra.loc["full", "extra_observed"] == (grid[-1],)
    assert not extra.loc["full", "eligible_nse"]
    assert extra.loc["first", "eligible_nse"]


def test_event_windows_cover_each_crest_independently():
    grid = pd.date_range("2020-01-01", periods=6, freq="h", tz="UTC")
    obs = pd.Series([1, 10, 2, 2, 9, 3], grid)
    sim = obs.drop(grid[4])
    scores = HmsCalibration.evaluate_candidates(
        {"gap": sim, "flat": obs * 0},
        obs,
        expected_index=grid,
        event_windows={"first": (grid[0], grid[2]), "second": (grid[3], grid[5])},
    ).set_index(["candidate", "window"])
    assert scores.loc[("gap", "full"), "observed_peak_paired"]
    assert not scores.loc[("gap", "full"), "eligible_nse"]
    assert scores.loc[("gap", "first"), "eligible_peak_timing_error_min"]
    second = scores.loc["gap", "second"]
    assert second.n_expected == 3 and second.missing_required == (grid[4],)
    assert not second.observed_peak_paired and not second.eligible_peak_error_pct
    flat = scores.loc["flat", "full"]
    assert flat.eligible_nse and flat.peak_error_pct == -100
    assert not flat.eligible_mkge and not flat.eligible_peak_timing_error_min


@pytest.mark.parametrize("level", [0.0, 0.1])
def test_constant_obs_keeps_absolute_errors_and_undefined_ratios(level):
    grid = pd.date_range("2020-01-01", periods=3, freq="h")
    obs = pd.Series(level, grid)
    row = HmsCalibration.evaluate_candidates(
        {"same": obs}, obs, expected_index=grid
    ).iloc[0]
    assert row.eligible_rmse and row.eligible_mae and row.rmse == row.mae == 0
    assert np.isnan(row.nse) and not row.eligible_nse and not row.eligible_mkge
    assert not row.eligible_peak_timing_error_min
    assert row.n_zero_observed == row.n_zero_simulated == (3 if level == 0 else 0)
    assert row.eligible_pbias_pct == row.eligible_volume_error_pct == (level > 0)
    assert not row.eligible_peak_error_pct


def test_rejects_ambiguous_grid_indexes_and_windows():
    grid = pd.date_range("2020-01-01", periods=4, freq="h")
    obs = pd.Series([1, 6, 4, 2], grid)
    with pytest.raises(ValueError, match="candidate"):
        HmsCalibration.evaluate_candidates({}, obs, expected_index=grid)
    for bad in (grid[:0], grid[::-1], grid.delete(1), grid.insert(0, grid[0])):
        with pytest.raises(ValueError, match="grid"):
            HmsCalibration.evaluate_candidates({"x": obs}, obs, expected_index=bad)
    for bad in (
        obs.tz_localize("UTC"),
        pd.concat([obs, obs]),
        obs.reset_index(drop=True),
    ):
        with pytest.raises(ValueError, match="timestamps"):
            HmsCalibration.evaluate_candidates({"x": bad}, obs, expected_index=grid)
    for windows in (
        {"full": (grid[0], grid[1])},
        {"late": (grid[-1], grid[1])},
        {"off": (grid[0], grid[1] + pd.Timedelta(minutes=5))},
    ):
        with pytest.raises(ValueError, match="window"):
            HmsCalibration.evaluate_candidates(
                {"x": obs}, obs, expected_index=grid, event_windows=windows
            )


@pytest.mark.requires_hms
@pytest.mark.requires_java
def test_castro_second_crest_and_worst_residual(tmp_path, monkeypatch):
    home = HmsExamples.detect_installed_versions().get("4.13")
    if home is None:
        pytest.skip("Requires HEC-HMS 4.13 samples")
    if (home / "jre/bin/server/jvm.dll").is_file():
        monkeypatch.setenv("JAVA_HOME", str(home / "jre"))
    folder = HmsExamples.extract_project("castro", version="4.13", output_path=tmp_path)
    dss = folder / "Current.dss"

    def read(kind):
        path = f"//OUTLET/{kind}/16JAN1973/5MIN/RUN:CURRENT/"
        frame = HmsDss.read_timeseries(dss, path)
        assert frame.attrs["units"] == "CFS" and frame.attrs["type"] == "INST-VAL"
        return frame.value

    sim, obs = read("FLOW"), read("FLOW-OBSERVED")
    grid = pd.date_range("1973-01-16 03:00", periods=120, freq="5min")
    worst = (sim - obs).abs().idxmax()
    assert worst == pd.Timestamp("1973-01-16 09:40")
    scores = HmsCalibration.evaluate_candidates(
        {"current": sim, "omitted": sim.drop(worst)},
        obs,
        expected_index=grid,
        event_windows={
            "first": ("1973-01-16 06:30", "1973-01-16 08:00"),
            "second": ("1973-01-16 09:10", "1973-01-16 10:00"),
        },
    ).set_index(["candidate", "window"])
    full = scores.loc["current", "full"]
    gap = scores.loc["omitted", "full"]
    assert full.nse_for_ranking == pytest.approx(0.862633, abs=1e-5)
    assert full.peak_timing_error_min == -45 and full.peak_obs == 537
    assert gap.nse == pytest.approx(0.871920, abs=1e-5)
    assert np.isnan(gap.nse_for_ranking) and gap.missing_required == (worst,)
    assert gap.observed_peak_paired and gap.simulated_peak_paired
    assert scores.loc[("omitted", "first"), "eligible_peak_error_pct"]
    current = scores.loc["current", "second"]
    assert current.peak_obs == 529 and current.interior_peaks
    assert current.simulated_peak_time == pd.Timestamp("1973-01-16 09:25")
    second = scores.loc["omitted", "second"]
    assert second.observed_peak_time == worst and not second.observed_peak_paired
    assert (
        not second.eligible_peak_error_pct and not second.eligible_peak_timing_error_min
    )


@pytest.mark.parametrize("values", [[6, 4, 2], [2, 4, 6], [6, 6, 2]])
def test_boundary_maximum_is_not_a_crest(values):
    grid = pd.date_range("2020", periods=3, freq="h")
    row = HmsCalibration.evaluate_candidates(
        {"limb": pd.Series(values, grid)}, pd.Series([2, 9, 3], grid),
        expected_index=grid,
    ).iloc[0]
    assert row.window_complete and row.eligible_nse and row.eligible_volume_error_pct
    assert not row.interior_peaks and not row.eligible_peak_error_pct
    assert not row.eligible_peak_timing_error_min and np.isfinite(row.peak_error_pct)


def test_flow_record_metadata():
    grid = pd.date_range("2020", periods=3, freq="h")
    obs = pd.Series([1, 3, 1], grid)
    obs.attrs.update(units="CFS", pathname="//Outlet/FLOW-OBSERVED///RUN:Current/")
    sim = obs.copy()
    with pytest.raises(ValueError, match="FLOW pathname"):
        HmsCalibration.evaluate_candidates({"a": sim}, obs, expected_index=grid)
    sim.attrs.update(pathname="//Outlet/FLOW///RUN:Current/", units="M3/S")
    with pytest.raises(ValueError, match="units"):
        HmsCalibration.evaluate_candidates({"a": sim}, obs, expected_index=grid)
    sim.attrs.update(units="CFS", type="PER-AVER")
    with pytest.raises(ValueError, match="instantaneous"):
        HmsCalibration.evaluate_candidates({"a": sim}, obs, expected_index=grid)
    sim.attrs["type"] = "INST-VAL"
    row = HmsCalibration.evaluate_candidates({"a": sim}, obs, expected_index=grid).iloc[0]
    assert row.simulated_pathname == sim.attrs["pathname"]
    assert row.observed_units == row.simulated_units == "CFS"
