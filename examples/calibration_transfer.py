"""Compare a fixed parameter grid across catchments and across time on HMS samples."""

import argparse
from pathlib import Path

import pandas as pd

from hms_commander import HmsCalibration, HmsExamples, HmsJython
from hms_commander._parsing import HmsFileParser

if __package__:
    from ._calibration_study import calibration_study
else:
    from _calibration_study import calibration_study

# Project, run, file, expected grid. All rates are in inches per hour.
PROJECTS = {
    "castro": (
        "Current",
        "Castro_1.basin",
        "Current.dss",
        "1973-01-16 03:00",
        120,
        "5min",
    ),
    "tenk": (
        "Jan 96 storm",
        "Tenk_1.basin",
        "Jan_96_storm.dss",
        "1996-01-17",
        120,
        "h",
    ),
    "tifton": (
        "1970 simulation",
        "Tifton.basin",
        "1970_simulation.dss",
        "1970-01-01 01:00",
        4321,
        "h",
    ),
}
RATES = (0.04, 0.14, 0.24)
FRACTIONS = (0.60, 0.70, 0.90)


def compute(root, version, project, value):
    """Run one treatment in a new copy. None retains the sample settings."""
    run, basin_name, dss_name, start, count, step = PROJECTS[project]
    grid = pd.date_range(start, periods=count, freq=step)
    work = root / f"{project}-{value}"
    work.mkdir()
    folder = HmsExamples.extract_project(project, version=version, output_path=work)
    basin = folder / basin_name
    if value is not None:
        text = HmsFileParser.read_file(basin)
        for name, attrs in HmsFileParser.parse_blocks(text, "(?m)^Subbasin").items():
            if project == "tifton":
                key = "Soil Tension Capacity"
                setting = value * float(attrs["Soil Storage Capacity"])
            else:
                key, setting = "Constant Loss Rate", value
            match, _, body, _ = HmsFileParser.find_block(text, "Subbasin", name)
            body, changed = HmsFileParser.update_parameter(body, key, setting)
            if not changed:
                raise ValueError(f"Missing {key} on {name}")
            text = HmsFileParser.replace_block(text, match, body)
        HmsFileParser.write_file(basin, text)
    dss = folder / dss_name
    dss.rename(folder / "shipped.dss")
    script = HmsJython.generate_compute_script(folder, run, save_project=False)
    ok, out, err = HmsJython.execute_script(
        script, HmsExamples.get_install_path(version)
    )
    if not ok or not dss.is_file():
        raise RuntimeError((out, err))
    if not basin.is_file() or not basin.stat().st_size:
        raise RuntimeError(f"HMS left a missing or empty basin file: {basin}")
    return basin, dss, run, grid


def score(case, grid):
    """Preserve unpaired observations and reject incomplete simulations."""
    frame = HmsCalibration.evaluate_run(
        *case[:3], start=grid[0], end=grid[-1], expected_index=grid
    )
    if not frame.n_simulated.eq(len(grid)).all() or frame.nse.isna().any():
        raise ValueError("Incomplete simulation or undefined NSE")
    return frame


def compare(root, version):
    """Choose parameters using only the donor or development period."""
    design = {
        "projects": PROJECTS,
        "transfers": [["castro", "tenk"], ["tenk", "castro"]],
        "constant_rates_in_hr": RATES,
        "tifton_candidates": ["sample", *FRACTIONS],
        "tifton_test_start": "1970-04-01",
        "selection": "maximum mean station NSE",
    }
    with calibration_study(root, __file__, [version], design):
        _run_folds(root, version, design)


def _run_folds(root, version, design):
    rows = []
    for donor, target in [*design["transfers"], ("tifton", "tifton")]:
        temporal = donor == target
        scores = {}
        cases = {}
        # Evaluate the unmodified sample first so an exact tie retains it.
        for setting in (None, *FRACTIONS) if temporal else RATES:
            case = compute(root, version, donor, setting)
            cases[setting] = case
            grid = case[-1]
            development = grid[grid < design["tifton_test_start"]] if temporal else grid
            stats = score(case, development)
            scores[setting] = stats.nse.mean()
            rows.append(
                stats.assign(
                    project=donor, donor=donor, phase="selection", setting=setting,
                    is_sample=setting is None,
                )
            )
        chosen = max(scores, key=scores.get)
        # Freeze both choices before reading the evaluation window.
        comparisons = [("sample", None), ("selected", chosen)]
        if temporal:
            comparisons.append(("grid_only", max(FRACTIONS, key=scores.get)))
        for phase, value in comparisons:
            if temporal:
                case = cases[value]
            elif value is not None:
                child = root / f"transfer-from-{donor}"
                child.mkdir()
                case = compute(child, version, target, value)
            else:
                case = compute(root, version, target, None)
            grid = case[-1]
            validation = grid[grid >= design["tifton_test_start"]] if temporal else grid
            rows.append(
                score(case, validation).assign(
                    project=target, donor=donor, phase=phase, setting=value,
                    is_sample=value is None,
                )
            )
        pd.concat(rows, ignore_index=True).to_csv(root / "scores.csv", index=False)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--version", choices=["4.13", "4.14"], default="4.14")
    args = parser.parse_args()
    compare(args.output.resolve(), args.version)
