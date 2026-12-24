"""Evaluate simulated flow at elements with observed hydrograph gages."""

from collections.abc import Mapping
from pathlib import Path
from typing import Union

import numpy as np
import pandas as pd

from ._calibration_forcing import compare_precipitation as _compare_precipitation
from ._parsing import HmsFileParser
from .Decorators import log_call
from .dss import HmsDss
from .dss.catalog import parse_pathname
from .dss.core import DssCore


_FIT_METRICS = ("nse", "rsr", "rmse", "mae", "pbias_pct", "mkge", "peak_weighted_rmse")
_EVENT_METRICS = ("volume_error_pct", "peak_error_pct", "peak_timing_error_min")


def _flow(catalog, dss_file, run, element, kind):
    # D identifies a storage block. A single read returns the whole regular series.
    matches = {
        tuple(parts[k] for k in "ABCEF"): path
        for path, parts in catalog
        if parts["B"] == element.upper()
        and parts["C"] == kind
        and parts["F"] == "RUN:" + run.upper()
    }
    if len(matches) != 1:
        raise ValueError(
            f"Expected one {kind} record for {element} in {run}, found {len(matches)}"
        )
    frame = HmsDss.read_timeseries(dss_file, next(iter(matches.values())))
    values = frame["value"]
    return values.where(DssCore._valid_value_mask(values)), str(
        frame.attrs.get("units") or ""
    ).strip().upper()


def _on_grid(flow, grid):
    if (
        not isinstance(flow, pd.Series)
        or not isinstance(flow.index, pd.DatetimeIndex)
        or not flow.index.is_unique
        or flow.index.hasnans
        or flow.index.tz != grid.tz
    ):
        raise ValueError("Flow series require unique timestamps in the grid time zone")
    aligned = flow.reindex(grid).astype(float)
    # Slice extras by the same inclusive bounds as the aligned flow.
    extra = flow.index.difference(grid).sort_values().to_series()
    return aligned.where(DssCore._valid_value_mask(aligned)), extra


def _flow_metadata(series, expected):
    units = str(series.attrs.get("units") or "").strip().upper()
    kind = str(series.attrs.get("type") or "").strip().upper()
    path = series.attrs.get("pathname")
    if kind and kind != "INST-VAL":
        raise ValueError("Expected instantaneous flow (INST-VAL)")
    if path and parse_pathname(path)["C"].upper() != expected:
        raise ValueError(f"Expected {expected} pathname")
    return units, path


def _candidate_scores(sim, obs, extra_simulated, extra_observed):
    grid = obs.index
    missing_obs, missing_sim = obs.isna(), sim.isna()
    missing_required = tuple(grid[missing_sim & ~missing_obs])
    if (missing_sim | missing_obs).all():
        # Keep failed submissions in the comparison even when no pairs survive.
        stats = dict.fromkeys(_FIT_METRICS + _EVENT_METRICS, np.nan)
        stats.update(
            n_compared=0,
            n_simulated=sim.count(),
            n_observed=obs.count(),
            n_unpaired=len(grid),
            coverage=0.0,
            observed_peak_paired=False,
            simulated_peak_paired=False,
            peak_obs=np.nan,
            peak_sim=np.nan,
            mkge_r=np.nan,
            mkge_beta=np.nan,
            mkge_gamma=np.nan,
        )
    else:
        stats = HmsCalibration.fit_statistics(sim, obs, expected_index=grid)

    # A candidate may never shrink the set of required observations.
    supported = (
        stats["n_observed"] > 0
        and not missing_required
        and not extra_simulated
        and not extra_observed
    )
    complete = stats["n_compared"] == len(grid)
    # A boundary maximum may be a limb of a crest outside this window.
    interior = complete and all(
        flow.max() > max(0, flow.iloc[0], flow.iloc[-1]) for flow in (obs, sim)
    )
    for metric in _FIT_METRICS + _EVENT_METRICS:
        eligible = supported and np.isfinite(stats[metric])
        if metric in _EVENT_METRICS:
            eligible = eligible and complete
        if metric in ("peak_error_pct", "peak_timing_error_min"):
            eligible = eligible and interior
        if metric == "peak_timing_error_min":
            # A flat or tied maximum has no unique peak time.
            eligible = (
                eligible
                and len(grid) > 1
                and all(
                    flow.max() > 0 and (flow == flow.max()).sum() == 1
                    for flow in (obs, sim)
                )
            )
        stats[f"eligible_{metric}"] = bool(eligible)

    return dict(
        start=grid[0],
        end=grid[-1],
        n_expected=len(grid),
        missing_observed=tuple(grid[missing_obs]),
        missing_simulated=tuple(grid[missing_sim]),
        missing_required=missing_required,
        extra_observed=extra_observed,
        extra_simulated=extra_simulated,
        n_zero_observed=(obs == 0).sum(),
        n_zero_simulated=(sim == 0).sum(),
        observed_peak_time=obs.idxmax() if stats["n_observed"] else pd.NaT,
        simulated_peak_time=sim.idxmax() if stats["n_simulated"] else pd.NaT,
        window_complete=complete,
        interior_peaks=bool(interior),
        nse_for_ranking=stats["nse"] if stats["eligible_nse"] else np.nan,
        **stats,
    )


class HmsCalibration:
    """Compare flow hydrographs using the same timestamps for every metric."""

    compare_precipitation = staticmethod(_compare_precipitation)

    @staticmethod
    @log_call
    def get_observed_gages(basin_file: Union[str, Path]) -> dict[str, str]:
        """Read observed hydrograph assignments.

        Args:
            basin_file: Path to the basin model.

        Returns:
            Element names mapped to observed flow gage names.
        """
        content = HmsFileParser.read_file(basin_file)
        gages = {}
        for kind in (
            "Subbasin",
            "Reach",
            "Junction",
            "Reservoir",
            "Source",
            "Sink",
            "Diversion",
        ):
            for name, attrs in HmsFileParser.parse_blocks(
                content, "(?m)^" + kind
            ).items():
                if gage := attrs.get("Observed Hydrograph Gage"):
                    gages[name] = gage
        return gages

    @staticmethod
    @log_call
    def fit_statistics(
        simulated: pd.Series,
        observed: pd.Series,
        *,
        expected_index: pd.DatetimeIndex | None = None,
    ) -> dict[str, float | bool]:
        """Compare finite flow pairs at exact common timestamps.

        Args:
            simulated: Simulated flow with a unique DatetimeIndex.
            observed: Observed instantaneous flow in the same units.
            expected_index: Optional complete grid, including shared gaps.

        Returns:
            Counts, fit metrics and peak errors. Positive errors mean high or late
            simulations. Undefined ratios are NaN. Ties use the earliest peak.
        """
        for series in (simulated, observed):
            if (
                not isinstance(series.index, pd.DatetimeIndex)
                or not series.index.is_unique
                or series.index.hasnans
            ):
                raise ValueError("Flow series require unique, valid datetime indexes")
        if simulated.index.tz != observed.index.tz:
            raise ValueError("Flow series must use the same time zone")
        pairs = pd.concat(
            [simulated, observed], axis=1, keys=["sim", "obs"]
        ).sort_index()
        if expected_index is not None:
            if (
                not isinstance(expected_index, pd.DatetimeIndex)
                or expected_index.hasnans
                or not expected_index.is_unique
                or expected_index.tz != pairs.index.tz
                or not pairs.index.isin(expected_index).all()
            ):
                raise ValueError(
                    "Expected grid must contain every timestamp and use the same time zone"
                )
            pairs = pairs.reindex(expected_index).sort_index()
        pairs = pairs.astype(float).replace([np.inf, -np.inf], np.nan)
        valid = pairs.dropna()
        if valid.empty:
            raise ValueError("No finite flow pairs at common timestamps")
        s, o = valid["sim"], valid["obs"]
        error = s - o
        spread = ((o - o.mean()) ** 2).sum()
        varying = o.max() > o.min() and spread > 0
        ratio = (error**2).sum() / spread if varying else np.nan
        r = s.corr(o) if varying and s.max() > s.min() else np.nan
        beta = s.mean() / o.mean() if o.mean() > 0 else np.nan
        gamma = s.std() / o.std() / beta if varying and beta > 0 else np.nan
        weighted = (
            np.sqrt((error**2 * (o + o.mean()) / (2 * o.mean())).mean())
            if o.min() >= 0 and o.mean() > 0
            else np.nan
        )
        # Integrate instantaneous flow only on a complete regular grid.
        volume = np.nan
        if (
            len(valid) == len(pairs)
            and len(valid) >= 2
            and valid.index.to_series().diff().dropna().nunique() == 1
        ):
            denominator = o.iloc[:-1].sum() + o.iloc[1:].sum()
            if denominator > 0:
                volume = (
                    100 * (error.iloc[:-1].sum() + error.iloc[1:].sum()) / denominator
                )
        return {
            "n_compared": len(valid),
            "n_simulated": int(pairs.sim.count()),
            "n_observed": int(pairs.obs.count()),
            "coverage": len(valid) / len(pairs),
            "observed_peak_paired": pairs.obs.idxmax() in valid.index,
            "simulated_peak_paired": pairs.sim.idxmax() in valid.index,
            "volume_error_pct": volume,
            "peak_weighted_rmse": weighted,
            "mkge_r": r,
            "mkge_beta": beta,
            "mkge_gamma": gamma,
            "mkge": 1 - np.sqrt((r - 1) ** 2 + (beta - 1) ** 2 + (gamma - 1) ** 2),
            "n_unpaired": len(pairs) - len(valid),
            "nse": 1 - ratio,
            "rsr": np.sqrt(ratio),
            "rmse": np.sqrt((error**2).mean()),
            "mae": error.abs().mean(),
            "pbias_pct": 100 * error.sum() / o.sum() if o.sum() > 0 else np.nan,
            "peak_sim": s.max(),
            "peak_obs": o.max(),
            "peak_error_pct": 100 * (s.max() - o.max()) / o.max()
            if o.max() > 0
            else np.nan,
            "peak_timing_error_min": (s.idxmax() - o.idxmax()).total_seconds() / 60,
        }

    @staticmethod
    @log_call
    def evaluate_candidates(
        candidates: Mapping[str, pd.Series],
        observed: pd.Series,
        *,
        expected_index: pd.DatetimeIndex,
        event_windows: Mapping[str, tuple[str | pd.Timestamp, str | pd.Timestamp]]
        | None = None,
    ) -> pd.DataFrame:
        """Compare candidate hydrographs on one fixed observation grid.

        Args:
            candidates: Names mapped to simulated instantaneous flow series
                with unique datetime indexes.
            observed: One observed series in the same units and time zone.
                Verify the units and sampling convention before calling.
            expected_index: Complete, increasing, regularly spaced timestamps
                specified independently of the flow records.
            event_windows: Optional names mapped to inclusive (start, end)
                timestamps on the grid. Specify one window per crest in advance.

        Returns:
            One row per ``candidate`` and ``window``, including the whole grid
            (``full``). Each row gives ``start``, ``end``, ``n_expected`` and
            zero counts (``n_zero_observed`` and ``n_zero_simulated``).
            Raw ``fit_statistics`` columns use available pairs. Rank by
            ``nse_for_ranking`` or filter on ``eligible_<metric>`` first.
            Each fit metric must be finite and cover every valid observation
            in its window. Ineligible NSE values are NaN in ``nse_for_ranking``.
            Peak and volume errors also require complete grid coverage
            (``window_complete``). Both peaks must be positive and
            interior for peak metrics. Timing also requires unique maxima.
            Reported units and pathnames come from optional Series metadata.
            Conflicting units, DSS types or flow roles raise ValueError.

            ``missing_observed`` and ``missing_simulated`` list absent timestamps,
            nonfinite values and HEC-DSS missing values on the expected grid.
            ``missing_required`` lists gaps in predictions at valid observations.
            ``extra_observed`` and ``extra_simulated`` list off-grid timestamps,
            which exclude the row from ranking. Named windows consider only
            timestamps within their bounds. ``observed_peak_time`` and
            ``simulated_peak_time`` use each series independently, earliest first.

        Raises:
            ValueError: Invalid grid, flow index, candidate set or event window.

        Example:
            >>> import pandas as pd
            >>> from hms_commander import HmsCalibration
            >>> grid = pd.date_range("2020-01-01", periods=3, freq="h")
            >>> obs = pd.Series([1, 9, 2], index=grid)
            >>> result = HmsCalibration.evaluate_candidates(
            ...     {"base": obs, "gap": obs.drop(grid[1])}, obs, expected_index=grid
            ... )
            >>> result["eligible_nse"].tolist()
            [True, False]
        """
        if (
            not isinstance(expected_index, pd.DatetimeIndex)
            or expected_index.empty
            or expected_index.hasnans
            or not expected_index.is_unique
            or not expected_index.is_monotonic_increasing
            or expected_index.to_series().diff().nunique() > 1
        ):
            raise ValueError("Expected grid must be nonempty, increasing and regular")
        if not isinstance(candidates, Mapping) or not candidates:
            raise ValueError("Provide a mapping of at least one named candidate")

        windows = {"full": slice(None)}
        for name, bounds in (event_windows or {}).items():
            start, end = map(pd.Timestamp, bounds)
            if (
                name == "full"
                or start not in expected_index
                or end not in expected_index
                or start > end
            ):
                raise ValueError(
                    "Use a window name other than 'full' and ordered endpoints on the grid"
                )
            windows[name] = slice(start, end)

        obs, extra_obs = _on_grid(observed, expected_index)
        rows = []
        obs_units, obs_path = _flow_metadata(observed, "FLOW-OBSERVED")
        known_units = {obs_units} if obs_units else set()
        for candidate, series in candidates.items():
            sim, extra_sim = _on_grid(series, expected_index)
            units, path = _flow_metadata(series, "FLOW")
            if units:
                known_units.add(units)
            if len(known_units) > 1:
                raise ValueError("Incompatible flow units across hydrographs")
            for window, period in windows.items():
                scores = _candidate_scores(
                    sim.loc[period],
                    obs.loc[period],
                    tuple(extra_sim.loc[period]),
                    tuple(extra_obs.loc[period]),
                )
                rows.append(dict(
                    candidate=candidate, window=window, observed_units=obs_units,
                    simulated_units=units, observed_pathname=obs_path,
                    simulated_pathname=path, **scores,
                ))
        return pd.DataFrame(rows)

    @staticmethod
    @log_call
    def evaluate_run(
        basin_file: Union[str, Path],
        dss_file: Union[str, Path],
        run_name: str,
        *,
        start: str | None = None,
        end: str | None = None,
        expected_index: pd.DatetimeIndex | None = None,
    ) -> pd.DataFrame:
        """Evaluate a run at every assigned observed hydrograph gage.

        Args:
            basin_file: Basin model used for the run.
            dss_file: Run output with FLOW and FLOW-OBSERVED records.
            run_name: Simulation run name without the RUN prefix.
            start: Optional inclusive first timestamp.
            end: Optional inclusive last timestamp.
            expected_index: Complete grid for the selected window.

        Returns:
            One row per assignment with element, gage, units and fit statistics.

        Raises:
            ValueError: Missing assignments, ambiguous records or incompatible units.
        """
        gages = HmsCalibration.get_observed_gages(basin_file)
        if not gages:
            raise ValueError("No observed hydrograph gages assigned in the basin")
        catalog = [(p, parse_pathname(p.upper())) for p in HmsDss.get_catalog(dss_file)]
        rows = []
        for element, gage in gages.items():
            sim, units = _flow(catalog, dss_file, run_name, element, "FLOW")
            obs, other = _flow(catalog, dss_file, run_name, element, "FLOW-OBSERVED")
            if not units or units != other:
                raise ValueError(
                    f"Missing or incompatible flow units for {element}: {units!r}, {other!r}"
                )
            stats = HmsCalibration.fit_statistics(
                sim.loc[start:end], obs.loc[start:end], expected_index=expected_index
            )
            rows.append(dict(element=element, gage=gage, units=units, **stats))
        return pd.DataFrame(rows)
