"""Run paired Castro searches and replay each retained point in a new sample."""

import argparse
import json
from pathlib import Path

import pandas as pd

from hms_commander import (
    HmsCalibration,
    HmsDss,
    HmsExamples,
    HmsJython,
    HmsOptimization,
)
from hms_commander._parsing import HmsFileParser

if __package__:
    from ._calibration_study import calibration_study, preserve_basin_inventory
else:
    from _calibration_study import calibration_study, preserve_basin_inventory

VERSIONS = ("4.13", "4.14")


def replay(folder, home, summary):
    """Apply this example's two constant rates to a fresh, uncomputed copy."""
    basin = folder / "Castro_1.basin"
    content = HmsFileParser.read_file(basin)
    values = summary["best_retained"]["values"]
    for variable, value in zip(summary["variables"], values, strict=True):
        if not variable["in_bounds"]:
            raise ValueError("Retained point outside the trial bounds")
        match, _, body, _ = HmsFileParser.find_block(
            content, "Subbasin", variable["element"]
        )
        body, changed = HmsFileParser.update_parameter(
            body, "Constant Loss Rate", value
        )
        if not changed:
            raise ValueError("Missing constant loss rate")
        content = HmsFileParser.replace_block(content, match, body)
    HmsFileParser.write_file(basin, content)
    dss = folder / "Current.dss"
    dss.rename(folder / "shipped.dss")
    script = HmsJython.generate_compute_script(folder, "Current", save_project=False)
    with preserve_basin_inventory(basin):
        ok, out, err = HmsJython.execute_script(script, home)
        if not ok or not dss.is_file():
            raise RuntimeError((out, err))
    grid = pd.date_range("1973-01-16 03:00", periods=120, freq="5min")
    stats = HmsCalibration.evaluate_run(basin, dss, "Current", expected_index=grid)
    row = stats.iloc[0]
    if (
        row.coverage != 1
        or abs(row.peak_weighted_rmse - summary["best_retained"]["objective"]) > 0.001
    ):
        raise ValueError("Incomplete replay or score disagreement above 0.001 cfs")
    flows = {
        path.split("/")[2]: HmsDss.read_timeseries(dss, path)["value"]
        for path in HmsDss.get_catalog(dss)
        if path.upper().endswith("/RUN:CURRENT/")
        and path.split("/")[3].upper() == "FLOW"
    }
    frame = pd.DataFrame(flows).sort_index(axis=1)
    if (
        frame.shape != (120, 9)
        or not frame.index.equals(grid)
        or frame.isna().any().any()
    ):
        raise ValueError("Incomplete Castro output")
    return stats, frame


def run_case(root, version, minimum, cap):
    """Keep trial inputs, evaluation curves, replay hydrographs and diagnostics."""
    home = HmsExamples.get_install_path(version)
    root.mkdir(parents=True, exist_ok=False)
    project = HmsExamples.extract_project("castro", version=version, output_path=root)
    params = [
        ("Subbasin-3", "Loss Rate", "Constant Loss Rate", 0.14, 0.05, 0.30),
        ("Subbasin-4", "Loss Rate", "Constant Loss Rate", 0.14, minimum, 0.40),
    ]
    trial = HmsOptimization.create_trial(
        project / "castro.hms",
        "Current",
        "Fit",
        "Outlet",
        params,
        gmt_offset_ms=-28800000,
        max_iterations=cap,
    )
    (root / "definition.txt").write_bytes(trial.read_bytes())
    with preserve_basin_inventory(project / "Castro_1.basin"):
        summary = HmsOptimization.compute_trial(project / "castro.hms", "Fit", home)
    (root / "summary.json").write_text(json.dumps(summary, indent=2, allow_nan=False))
    history = HmsOptimization.get_history(
        project / "results/OPT_Fit.results", project / "Fit.dss"
    )
    history.to_csv(root / "history.csv", index=False)
    if not summary["converged"]:
        raise RuntimeError(f"Search stopped without convergence in {root}")
    if not summary["eligible_for_replay"]:
        raise RuntimeError(f"Check saved search rank and retained bounds in {root}")
    fresh = HmsExamples.extract_project(
        "castro", version=version, output_path=root, suffix="replay"
    )
    stats, flow = replay(fresh, home, summary)
    flow.to_csv(root / "flow.csv")
    stats.to_csv(root / "fit.csv", index=False)
    row = stats.iloc[0].to_dict()
    row.update(
        version=version,
        minimum=minimum,
        iterations=summary["iterations"],
        evaluations=summary["evaluations"],
        retained=summary["best_retained"]["objective"],
        rate3=summary["best_retained"]["values"][0],
        rate4=summary["best_retained"]["values"][1],
    )
    return row, flow


def experiment(output):
    """Change only the lower bound and compare identical versions of each case."""
    rows = []
    bounds = (0.04, 0.01)
    design = {
        "project": "castro", "run": "Current", "lower_bounds_in_hr": bounds,
        "maximum_iterations": 500, "purpose": "retained point replay",
    }
    with calibration_study(output, __file__, VERSIONS, design):
        for minimum in bounds:
            cases = [
                run_case(
                    output / f"{version}-{minimum}", version, minimum,
                    design["maximum_iterations"],
                )
                for version in VERSIONS
            ]
            rows.extend(row for row, _ in cases)
            pd.DataFrame(rows).to_csv(output / "comparison.csv", index=False)
            pd.testing.assert_frame_equal(cases[0][1], cases[1][1], check_exact=True)
            for key in ("iterations", "evaluations", "rate3", "rate4", "retained"):
                if cases[0][0][key] != cases[1][0][key]:
                    raise ValueError(f"Cross-version difference in {key}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "output", type=Path, help="New directory for both versions and both bounds"
    )
    experiment(parser.parse_args().output.resolve())
