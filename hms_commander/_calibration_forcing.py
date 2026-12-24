"""Check interval precipitation recorded in two HEC-HMS simulation runs."""

import math
import re
from collections.abc import Sequence
from numbers import Real
from pathlib import Path
from typing import Union

import numpy as np
import pandas as pd

from ._parsing import HmsFileParser
from .Decorators import log_call
from .dss import DssCore, HmsDss
from .dss.catalog import parse_pathname
from .HmsUtils import HmsUtils


def _no_canopy(basin_file):
    """Find subbasins with exactly one explicit Canopy: None setting."""
    blocks = HmsFileParser.find_all_blocks(
        HmsFileParser.read_file(basin_file), r"(?m:^Subbasin)"
    )
    methods = {}
    for block, name, attrs in blocks:
        # The parser keeps the last value of repeated keys. Conflicting
        # declarations cannot establish that interception was disabled.
        declarations = re.findall(r"(?im)^[ \t]*Canopy[ \t]*:", block.group())
        method = attrs.get("Canopy", "") if len(declarations) == 1 else ""
        methods.setdefault(name.upper(), []).append(method.upper())
    return {name for name, values in methods.items() if values == ["NONE"]}


def _records(dss_file, run_name):
    # Each DSS D part holds one block of the same regular series. A read
    # through HmsDss returns all blocks for a given A/B/C/E/F identity.
    records = {}
    for path in HmsDss.get_catalog(dss_file):
        if not (path.startswith("/") and path.endswith("/") and path.count("/") == 7):
            continue
        parts = parse_pathname(path.upper())
        if (
            parts["F"] != "RUN:" + run_name.upper()
            or parts["D"] in {"TABLE", "TS-PATTERN"}
            or parts["C"] not in {"PRECIP-INC", "PRECIP", "EXCESS-CANOPY"}
        ):
            continue
        key = parts["A"], parts["C"], parts["E"]
        records.setdefault(parts["B"], {}).setdefault(key, path)
    return records


def _select(records, element, no_canopy):
    choices = records.get(element, {})
    direct = [key for key in choices if key[1] != "EXCESS-CANOPY"]
    if not direct and choices and element not in no_canopy:
        raise ValueError("EXCESS-CANOPY requires Canopy: None in both basin files")
    keys = direct or list(choices)
    if len(keys) != 1:
        raise ValueError(
            f"Expected one interval precipitation record, found {len(keys)}"
        )
    basin, quantity, interval = keys[0]
    return (basin, quantity), interval, choices[keys[0]]


def _read_prefix(dss_file, path, interval, grid, step):
    if (
        not re.fullmatch(r"[1-9]\d*(?:MIN(?:UTE)?|HOUR|DAY)S?", interval)
        or HmsUtils.parse_time_interval(interval) != step
    ):
        raise ValueError(f"Unexpected DSS interval {interval!r}")
    frame = HmsDss.read_timeseries(dss_file, path)
    attrs = frame.attrs
    if str(attrs.get("pathname")).upper() != path.upper():
        raise ValueError("Returned DSS pathname differs from the selected record")
    if str(attrs.get("type")).strip().upper() != "PER-CUM":
        raise ValueError("Expected PER-CUM interval depths")
    minutes = attrs.get("interval")
    if not isinstance(minutes, Real) or isinstance(minutes, bool) or minutes != step:
        raise ValueError(f"Expected a record interval of {step} minutes")
    units = str(attrs.get("units")).strip().upper()
    if units not in {"IN", "MM"}:
        raise ValueError(f"Missing or unsupported depth units {units!r}")

    # Validate against the requested grid before subtracting arrays. An
    # inner join could discard a missing increment in either or both runs.
    index = frame.index
    if (
        not isinstance(index, pd.DatetimeIndex)
        or index.tz is not None
        or index.hasnans
        or not index.is_monotonic_increasing
        or not index.is_unique
        or len(index) < len(grid)
        or not (index[: len(grid)] == grid).all()
    ):
        raise ValueError("Interval ends do not match the expected prefix")
    if list(frame.columns).count("value") != 1:
        raise ValueError("Expected a single precipitation value column")
    values = frame["value"].iloc[: len(grid)].to_numpy(dtype=float, na_value=np.nan)
    invalid = ~DssCore._valid_value_mask(values) | (values < 0)
    if invalid.any():
        raise ValueError(f"Missing or invalid depth at {grid[invalid][0]}")
    return values, units


@log_call
def compare_precipitation(
    reference_dss_file: Union[str, Path],
    candidate_dss_file: Union[str, Path],
    run_name: str,
    *,
    element_names: Sequence[str],
    expected_index: pd.DatetimeIndex,
    atol: float,
    candidate_run_name: str | None = None,
    reference_basin_file: Union[str, Path, None] = None,
    candidate_basin_file: Union[str, Path, None] = None,
) -> pd.DataFrame:
    """Compare precipitation increments from the first interval through a cutoff.

    Read one interval precipitation series per requested element and run.
    Both series must have the same DSS A and C parts, matching depth units
    and regular PER-CUM intervals. The first interval ends must exactly
    match the supplied grid. Later depths are ignored. No timestamps are
    shifted or imputed.

    Args:
        reference_dss_file: Reference simulation run DSS output.
        candidate_dss_file: Replay or alternative simulation run DSS output.
        run_name: Reference run name without the RUN: prefix.
        element_names: Nonempty list of distinct element names to verify.
        expected_index: At least two increasing interval ends in model time
            without a time zone. Use a constant whole-minute step and
            exclude the initial state.
        atol: Nonnegative finite absolute tolerance per increment in the
            reported depth units (IN or MM). Relative tolerance is zero.
        candidate_run_name: Second run name. Defaults to run_name.
        reference_basin_file: Optional basin model used in the reference run.
        candidate_basin_file: Optional basin model used in the second run.
            Supply both for rainfall-only runs that store EXCESS-CANOPY
            instead of PRECIP-INC or legacy PRECIP. That proxy requires
            an explicit Canopy: None for the element in both models.

    Returns:
        One row per element with reference_pathname, candidate_pathname,
        units, start, end, atol, n_expected and n_compared. The depth
        statistics are reference_total, candidate_total and max_abs_difference.
        The count n_different and timestamp first_difference identify
        increments exceeding atol. Only complete matches within tolerance
        have eligible=True. The reason column explains each failure. Missing
        or invalid records have n_compared=0 and undefined statistics.
        both_dry flags two all-zero records.
        The comparison cannot detect missing inputs that HEC-HMS replaced
        with zero during the simulation.

    Raises:
        ValueError: Invalid grid, names, tolerance or incomplete basin pair.
        FileNotFoundError: A supplied file does not exist.

    Example:
        >>> from hms_commander import HmsCalibration
        >>> import pandas as pd
        >>> grid = pd.date_range("1973-01-16 03:05", periods=71, freq="5min")
        >>> result = HmsCalibration.compare_precipitation(
        ...     "short/Current.dss", "full/Current.dss", "Current",
        ...     element_names=["Subbasin-1"], expected_index=grid, atol=1e-8,
        ...     reference_basin_file="short/Castro_1.basin",
        ...     candidate_basin_file="full/Castro_1.basin",
        ... )
    """
    if (
        not isinstance(expected_index, pd.DatetimeIndex)
        or len(expected_index) < 2
        or expected_index.tz is not None
        or expected_index.hasnans
        or not expected_index.is_unique
        or not expected_index.is_monotonic_increasing
        or expected_index.to_series().diff().nunique() != 1
    ):
        raise ValueError("Expected a regular increasing grid of naive interval ends")
    step, remainder = divmod(
        expected_index[1] - expected_index[0], pd.Timedelta(minutes=1)
    )
    if remainder:
        raise ValueError("The grid interval must be a whole number of minutes")
    if (
        isinstance(atol, bool)
        or not isinstance(atol, Real)
        or not math.isfinite(atol)
        or atol < 0
    ):
        raise ValueError("atol must be finite and nonnegative")
    if candidate_run_name is None:
        candidate_run_name = run_name
    if any(
        not isinstance(n, str) or not n.strip() for n in (run_name, candidate_run_name)
    ):
        raise ValueError("Provide both run names")
    if (
        not isinstance(element_names, Sequence)
        or isinstance(element_names, str)
        or not element_names
        or any(not isinstance(n, str) or not n.strip() for n in element_names)
        or len({n.upper() for n in element_names}) != len(element_names)
    ):
        raise ValueError("Provide distinct, nonempty element names")
    if (reference_basin_file is None) != (candidate_basin_file is None):
        raise ValueError("Supply both basin files or neither")
    no_canopy = set()
    if reference_basin_file is not None:
        no_canopy = _no_canopy(reference_basin_file) & _no_canopy(candidate_basin_file)

    reference, candidate = Path(reference_dss_file), Path(candidate_dss_file)
    if run_name.upper() == candidate_run_name.upper() and (
        reference.resolve() == candidate.resolve()
        or (reference.exists() and candidate.exists() and reference.samefile(candidate))
    ):
        raise ValueError("Choose distinct DSS files or run names")
    runs = (
        ("reference", reference, _records(reference, run_name)),
        ("candidate", candidate, _records(candidate, candidate_run_name)),
    )
    rows = []
    for element in element_names:
        row = dict(
            element=element,
            start=expected_index[0],
            end=expected_index[-1],
            n_expected=len(expected_index),
            atol=atol,
            eligible=False,
            reference_pathname=None,
            candidate_pathname=None,
            units=None,
            n_compared=0,
            both_dry=False,
            reference_total=np.nan,
            candidate_total=np.nan,
            max_abs_difference=np.nan,
            n_different=pd.NA,
            first_difference=pd.NaT,
        )
        rows.append(row)
        series = []
        for side, dss_file, records in runs:
            try:
                identity, interval, path = _select(records, element.upper(), no_canopy)
                row[f"{side}_pathname"] = path
                values, units = _read_prefix(
                    dss_file, path, interval, expected_index, step
                )
            except ValueError as exc:
                row["reason"] = f"{side}: {exc}"
                break
            series.append((identity, values, units))
        else:
            (identity, left, unit), (other_identity, right, other_unit) = series
            if identity != other_identity:
                row["reason"] = "Different DSS A or C parts"
                continue
            if unit != other_unit:
                row["reason"] = f"Incompatible depth units {unit} and {other_unit}"
                continue
            difference = np.abs(right - left)
            changed = expected_index[difference > atol]
            row.update(
                units=unit,
                n_compared=len(left),
                both_dry=bool(not left.any() and not right.any()),
                reference_total=left.sum(),
                candidate_total=right.sum(),
                max_abs_difference=difference.max(),
                n_different=len(changed),
                eligible=changed.empty,
                first_difference=pd.NaT if changed.empty else changed[0],
                reason="" if changed.empty else "Depth difference exceeds atol",
            )
    return pd.DataFrame(rows)
