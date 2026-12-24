"""Evaluate simulated flow at elements with observed hydrograph gages."""

from pathlib import Path
from typing import Union

import numpy as np
import pandas as pd

from ._parsing import HmsFileParser
from .Decorators import log_call
from .dss import HmsDss
from .dss.catalog import parse_pathname
from .dss.core import DssCore


def _flow(catalog, dss_file, run, element, kind):
    matches = [
        path
        for path, parts in catalog
        if parts["B"] == element.upper()
        and parts["C"] == kind
        and parts["F"] == "RUN:" + run.upper()
    ]
    if len(matches) != 1:
        raise ValueError(
            f"Expected one {kind} record for {element} in {run}, found {len(matches)}"
        )
    frame = HmsDss.read_timeseries(dss_file, matches[0])
    values = frame["value"]
    return values.where(DssCore._valid_value_mask(values)), str(
        frame.attrs.get("units") or ""
    ).strip().upper()


class HmsCalibration:
    """Compare flow hydrographs using the same timestamps for every metric."""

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
    def fit_statistics(simulated: pd.Series, observed: pd.Series) -> dict[str, float]:
        """Compare finite flow pairs at exact common timestamps.

        Args:
            simulated: Simulated flow with a unique DatetimeIndex.
            observed: Observed flow with matching units and time convention.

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
        valid = pairs.astype(float).replace([np.inf, -np.inf], np.nan).dropna()
        if valid.empty:
            raise ValueError("No finite flow pairs at common timestamps")
        s, o = valid["sim"], valid["obs"]
        error = s - o
        spread = ((o - o.mean()) ** 2).sum()
        ratio = (error**2).sum() / spread if spread else np.nan
        return {
            "n_compared": len(valid),
            "n_unpaired": len(pairs) - len(valid),
            "nse": 1 - ratio,
            "rsr": np.sqrt(ratio),
            "rmse": np.sqrt((error**2).mean()),
            "mae": error.abs().mean(),
            "pbias_pct": 100 * error.sum() / o.sum() if o.sum() else np.nan,
            "peak_sim": s.max(),
            "peak_obs": o.max(),
            "peak_error_pct": 100 * (s.max() - o.max()) / o.max()
            if o.max()
            else np.nan,
            "peak_timing_error_min": (s.idxmax() - o.idxmax()).total_seconds() / 60,
        }

    @staticmethod
    @log_call
    def evaluate_run(
        basin_file: Union[str, Path],
        dss_file: Union[str, Path],
        run_name: str,
        *,
        start: str | None = None,
        end: str | None = None,
    ) -> pd.DataFrame:
        """Evaluate a run at every assigned observed hydrograph gage.

        Args:
            basin_file: Basin model used for the run.
            dss_file: Run output with FLOW and FLOW-OBSERVED records.
            run_name: Simulation run name without the RUN prefix.
            start: Optional inclusive first timestamp.
            end: Optional inclusive last timestamp.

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
                sim.loc[start:end], obs.loc[start:end]
            )
            rows.append(dict(element=element, gage=gage, units=units, **stats))
        return pd.DataFrame(rows)
