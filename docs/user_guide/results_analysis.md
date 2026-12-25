# Results Analysis

Extract peak flows, volumes, hydrograph statistics, and compare multiple runs.

## Overview

The `HmsResults` class provides methods for analyzing HEC-HMS simulation results stored in DSS files.

## Quick Examples

### Get Peak Flows

```python
from hms_commander import HmsResults

# Extract peak flow summary
peaks = HmsResults.get_peak_flows("results.dss")
print(peaks)
```

### Get Volume Summary

```python
# Get volumes in acre-feet
volumes = HmsResults.get_volume_summary("results.dss")
print(volumes)
```

Volumes integrate the total-flow record (C-part `FLOW`) with the trapezoidal rule over
the stored stamps and convert CFS-hours to acre-feet (1 CFS-hour = 3600/43560 acre-feet).
Flow is assumed to be in CFS.

### Get Hydrograph Time Series

```python
# Extract outflow hydrograph
hydrograph = HmsResults.get_outflow_timeseries(
    dss_file="results.dss",
    element="Outlet"
)
print(hydrograph)  # pandas DataFrame
```

### Compare Multiple Runs

```python
# Side-by-side comparison
comparison = HmsResults.compare_runs(
    dss_files=["baseline.dss", "calibrated.dss"],
    element="Outlet"
)
print(comparison)
```

### Hydrograph Statistics

```python
# Get detailed statistics
stats = HmsResults.get_hydrograph_statistics(
    dss_file="results.dss",
    element_name="Outlet"
)
print(f"Peak: {stats['peak_flow']} CFS")
print(f"Time to peak: {stats['time_to_peak_hours']} hours")
print(f"Total volume: {stats['total_volume_af']} ac-ft")
```

## Precipitation Analysis

```python
# Get precipitation summary (interval depth, one row per subbasin and run)
precip = HmsResults.get_precipitation_summary("results.dss")
print(precip)

# Extract precipitation time series
precip_ts = HmsResults.get_precipitation_timeseries(
    dss_file="results.dss",
    element="Subbasin1"
)
```

## Export Results

```python
# Export all results to CSV files
HmsResults.export_results_to_csv(
    dss_file="results.dss",
    output_folder="results_csv"
)
# Creates: peaks.csv, volumes.csv, hydrographs/*.csv
```

## Multi-Run Comparison Workflow

```python
# Compare baseline vs. calibrated
runs = {
    "Baseline": "baseline.dss",
    "Calibrated": "calibrated.dss",
    "Atlas14": "atlas14.dss"
}

for name, dss_file in runs.items():
    peaks = HmsResults.get_peak_flows(dss_file)
    print(f"\n{name}:")
    print(peaks)
```

## Typical Analysis Workflow

```python
# 1. Check simulation completed
peaks = HmsResults.get_peak_flows("results.dss")
if peaks.empty:
    print("No results found - check simulation")
else:
    # 2. Extract key metrics
    outlet_peak = peaks.loc[peaks['element'] == 'Outlet', 'peak_flow'].values[0]

    # 3. Get detailed hydrograph
    hydrograph = HmsResults.get_outflow_timeseries("results.dss", "Outlet")

    # 4. Plot (using matplotlib)
    import matplotlib.pyplot as plt
    hydrograph.plot(x='datetime', y='flow')
    plt.title(f'Outlet Hydrograph - Peak: {outlet_peak:.1f} CFS')
    plt.show()
```

## Key Operations

- **Peak flows** - `get_peak_flows()` - Summary table
- **Volumes** - `get_volume_summary()` - Total volumes
- **Time series** - `get_outflow_timeseries()`, `get_precipitation_timeseries()`
- **Statistics** - `get_hydrograph_statistics()` - Comprehensive metrics
- **Comparison** - `compare_runs()` - Multi-run analysis
- **Export** - `export_results_to_csv()` - CSV output

## Compare simulated and observed flows

Use the basin model that produced the run DSS file. The following example
reads the Castro sample results distributed with HEC-HMS 4.13 or 4.14.
Set `version` to the installation that will compute the trial. Use a fresh
sample folder for each version.

```python
from hms_commander import HmsCalibration, HmsExamples, HmsOptimization

version = "4.14"  # or "4.13"
folder = HmsExamples.extract_project("castro", version=version, suffix=version, overwrite=False)
basin = folder / "Castro_1.basin"
gages = HmsCalibration.get_observed_gages(basin)
stats = HmsCalibration.evaluate_run(basin, folder / "Current.dss", "Current")
print(stats[["element", "gage", "n_compared", "nse", "peak_timing_error_min"]])
```

For each assigned gage, the run must contain one FLOW and one FLOW-OBSERVED
series for the element with matching units. Multiple DSS date blocks can represent one series. Different locations or intervals remain ambiguous. The gage name comes from the
basin file. The comparison uses the observed series saved with the run.
Recompute the run after changing gage assignments.

Pass `start` and `end` to restrict the comparison to an inclusive window.
For other data sources, pass two flow Series with datetime indexes to
`HmsCalibration.fit_statistics(simulated, observed)`. Scores use finite pairs at matching timestamps. Positive timing error means a late
simulated peak. Positive percent bias means overprediction for positive observed
totals. Undefined ratios return NaN.

- Pass an inclusive `expected_index` (a pandas DatetimeIndex) to either function
  to count gaps absent from both series. Without a grid, `coverage` uses the
  union of available timestamps. Check `n_unpaired`, `observed_peak_paired`
  and `simulated_peak_paired` before interpreting paired peaks. An omitted
  observed peak can leave a perfect NSE on the remaining timestamps.
- `volume_error_pct` integrates instantaneous flows by the trapezoidal rule
  on a complete regular grid. Missing pairs or nonpositive observed volume
  give NaN. Supply the actual run grid to detect shared gaps.
- `mkge` is one minus the Euclidean distance of correlation (`mkge_r`),
  mean ratio (`mkge_beta`) and coefficient-of-variation ratio (`mkge_gamma`)
  from (1, 1, 1). Ratios use simulated over observed. Use positive means
  and nonconstant series for this metric.
- `peak_weighted_rmse` weights each squared error by half of one plus the
  observed flow divided by its mean. This diagnostic requires nonnegative
  observations and a positive observed mean. For the method definitions see
  [HEC-HMS goodness-of-fit indices](https://www.hec.usace.army.mil/confluence/hmsdocs/hmstrm/optimization/goodness-of-fit-indices).

## Compare candidates on the same observations

Choose the control grid and crest windows before inspecting the candidate
scores. Supply instantaneous flow Series with identical units and time zones.
Read the original and calibrated Castro runs from separate directories.

```python
import pandas as pd
from hms_commander import HmsCalibration, HmsDss

def outlet(folder, kind):
    path = f"//OUTLET/{kind}/16JAN1973/5MIN/RUN:CURRENT/"
    return HmsDss.read_timeseries(f"{folder}/Current.dss", path)["value"]

observed = outlet("original", "FLOW-OBSERVED")
original = outlet("original", "FLOW")
calibrated = outlet("calibrated", "FLOW")
grid = pd.date_range("1973-01-16 03:00", periods=120, freq="5min")
scores = HmsCalibration.evaluate_candidates(
    {"original": original, "calibrated": calibrated},
    observed,
    expected_index=grid,
    event_windows={
        "first": ("1973-01-16 06:30", "1973-01-16 08:00"),
        "second": ("1973-01-16 09:10", "1973-01-16 10:00"),
    },
)
print(scores[["candidate", "window", "nse_for_ranking", "window_complete", "interior_peaks"]])
```

Inspect the `full` row and each event. Raw NSE uses available pairs.
A missing prediction at a valid observation disqualifies that window from
NSE ranking. Missing observations shared by the candidates can still
leave an eligible NSE. Inspect `missing_observed` and coverage before
accepting the observation record. Peak and volume comparisons need
complete windows. Peak scores require both maxima to be positive and
strictly above both endpoints. A rising or receding limb can otherwise
look like a crest. Peak timing also requires unique maxima. Verify units
and flow roles yourself when the Series lack DSS metadata.

## Check rainfall before comparing calibration and validation periods

A longer control window can change how HMS distributes storm totals over
earlier intervals. Compare the increments HMS wrote for the same subbasins
in the short and extended simulations. Use interval ends, skipping the
initial state. Here the short Castro run ends at 08:55.

```python
rain = HmsCalibration.compare_precipitation(
    "short/Current.dss", "full/Current.dss", "Current",
    element_names=[f"Subbasin-{i}" for i in range(1, 5)],
    expected_index=pd.date_range("1973-01-16 03:05", periods=71, freq="5min"),
    atol=1e-8,
    reference_basin_file="short/Castro_1.basin",
    candidate_basin_file="full/Castro_1.basin",
)
print(rain[["element", "reference_total", "candidate_total", "both_dry",
            "eligible", "reason", "first_difference"]])
```

Two dry records can agree without testing storm behavior. Check `both_dry`.
The tolerance is absolute per increment in the reported depth units.
For rainfall-only simulations with no canopy, supplying both basin files
allows the check to use canopy excess when direct precipitation is absent.
Investigate missing or changed increments before interpreting validation
scores. Matching depths cannot identify missing input values HMS already
replaced with zero. Review both run logs.

## Compute a Simplex optimization trial

Use a fresh working copy. HEC-HMS can rewrite project files during computation.
This example uses the Castro Current run, its full control window, and Pacific
standard time (UTC−8). Each tuple specifies the element, method category,
parameter, initial value, lower bound and upper bound.

```python
project = folder / "castro.hms"
variables = [
    ("Subbasin-3", "Loss Rate", "Constant Loss Rate", 0.14, 0.05, 0.30),
    ("Subbasin-4", "Loss Rate", "Constant Loss Rate", 0.14, 0.04, 0.40),
]
HmsOptimization.create_trial(
    project, "Current", "Fit", "Outlet", variables,
    gmt_offset_ms=-28800000, max_iterations=30,
)
summary = HmsOptimization.compute_trial(
    project, "Fit", HmsExamples.get_install_path(version)
)
print(summary["converged"], summary["geometry"]["rank"])
if summary["eligible_for_replay"]:
    print(summary["best_retained"])
```

For two variables, compare each starting fraction
`(initial - minimum) / (maximum - minimum)`. Equal fractions trigger a
warning because the starting point and the two opposite bound corners
lie on one line. HMS Commander preserves the supplied values. Choose a
different fraction for one variable within physically justified bounds.

`compute_trial` reads the saved DSS history by default. A trial is
`eligible_for_replay` only if HMS reports convergence, the saved vectors
span all free dimensions and the best retained vector is in bounds.
Check `n_outside_bounds` separately for excursions during the search.
For XML-only results, pass `check_geometry=False`. Both `geometry` and
`eligible_for_replay` then return `None`.

The project version selects the trial format. HMS 4.13 stores the scoring
window in the objective function. HMS 4.14 uses a separate objective target.
Use the matching HMS installation to compute the trial. For a portable build,
set `HEC_HMS_HOME` to the trusted installation directory before starting Python.
Use a separate working copy per job. Trial computation locks the log, DSS and
results files and requires fresh, standard destinations (`Fit.log`, `Fit.dss`
and `results/OPT_Fit.results` for Fit). Resolve zero precipitation depth entries
in the working copy before opening it. HMS 4.x can clear those values on save,
so the trial stops before launch and leaves the precipitation unchanged.

Trial creation accepts existing basin parameter keys in Loss Rate, Transform, Baseflow or Channel Route. It supports one flow target, peak-weighted RMS
error and instance-zero variables. Use a new trial name for each search.
To inspect an existing result, call
`HmsOptimization.read_results(folder / "results" / "OPT_Fit.results")`.

A completed search can reach its iteration limit before convergence.
Treat `reported_objective` as the raw HMS summary. It may describe a different
evaluation from the variables' `final` values. The trial DSS flow can also
represent the last evaluation. In Castro tests on both versions, the 30-iteration
summary was 222.59 while the best retained point scored about 54.98.
Use `best_retained["values"]` in variable order only after checking convergence
and constraints (each variable must have `in_bounds=True`). Missing bounds or a missing retained point leave both bound flags unset. Replay that point in a separate simulation before ranking trials.
A retained value within 1% of the allowed span of either bound sets
`near_bound`. This flag calls for sensitivity testing.

```python
history = HmsOptimization.get_history(
    folder / "results" / "OPT_Fit.results", folder / "Fit.dss"
)
print(history.groupby("record").size())
```

Keep each curve's DSS ordinates. Objective and variable curves can differ in
length. Their row numbers cannot establish a common evaluation identity.

### Check the dimension of the saved search

```python
geometry = HmsOptimization.check_simplex_geometry(
    folder / "results" / "OPT_Fit.results", history
)
print(geometry["converged"], geometry["start_rank"], geometry["rank"])
print(geometry["singular_value_ratio"], geometry["start_area"],
      geometry["retained_matches"])
```

Use the XML and DSS history from the same trial. Some HMS histories omit a
retained vertex. The check requires a majority of retained vertices to match
or checks the final vector if the XML has no vertices. A match cannot prove
file provenance. For single-precision histories the rank calculation accounts
for the rounding error relative to each bound span. Each parameter is scaled
by its bound span. For two free parameters, three collinear starting points
give zero triangle area. If the entire history also has rank one, the
saved vectors explored only a line even if HMS reported convergence.
Full rank alone does not establish parameter identifiability.

In a Tifton sample trial, time of concentration and storage coefficient
for subbasin 74006 each ranged from 5 to 45 hours. Starting at (20, 20)
produced a rank-one history. Changing only the second initial value to
12 hours produced a rank-two history. Both searches converged. Replaying
the second solution on the calibration period gave a peak-weighted RMS
error of 29.74 cfs. Validate on separate events before adopting the values.

## Reproduce the comparisons

From a checkout with the package installed, use new output directories.

```bash
python examples/calibration_replay.py replay-output
python examples/calibration_transfer.py transfer-output --version 4.14
```

Before the first computation, each example writes `study.json` with the
experiment settings, DSS backend, source hashes and SHA-256 hashes of the
HMS JAR, Java executable and sample archive. The example and package can
come from different checkouts. Each commit field is null when Git metadata
is unavailable. A commit alone does not identify uncommitted changes.

Check `outcome.json` for `complete` and verify `SHA256SUMS.txt` before using
the results. With GNU Coreutils, run `sha256sum -c SHA256SUMS.txt` in the
output directory. Discard incomplete studies, including any with a missing
manifest. A failed study can retain partial tables.

The examples check the recorded inputs again before reporting completion.
Source hashes include the checkout's line endings.
They fingerprint the native DSS package files, Java DSS JARs or both,
depending on the selected backend. They also reject runs that lose subbasins
or change observed gage assignments during computation. The record describes
the executed design and does not establish that evaluation observations
were kept blind.

The replay requires 4.13 and 4.14. It varies only the Subbasin-4 lower bound
(0.04 and 0.01 in/hr). It checks convergence, compares retained parameters and
nine flow series exactly across versions, and allows 0.001 cfs between each
retained objective and its independent replay. The output includes trial files,
DSS histories, scores and a SHA-256 manifest. Castro has missing precipitation
at the Fire Dept. gage that HMS fills with zero. Agreement on this event
does not establish predictive accuracy.

The transfer example runs either version. It selects a common constant loss
rate (0.04, 0.14 or 0.24 in/hr) by mean raw NSE on one donor project, then
scores the other project and its original settings. It reverses the roles
of Castro and Tenk, keeping all four Tenk gages together. Each donor receives
three searches by direct simulation. The original sample settings may already
reflect local observations. Treat this as a workflow check on two examples.

On the 4.13 and 4.14 samples, Castro selected its existing rate of 0.14 in/hr.
Applying that rate to Tenk reduced mean NSE from 0.864 to 0.453 and reduced
NSE at all four stations. For comparison, Tenk's best common rate on its own
grid gave 0.679. The first 0.185 of the difference compares the original
spatially varied rates with the best tested common rate. The remaining
0.226 compares that common rate with Castro's choice. These comparisons
use the same Tenk event. Tenk selected the upper grid limit of 0.24 in/hr,
so the search did not bracket an optimum. Transferring that rate to Castro
reduced NSE from 0.863 to 0.446.

For Tifton, the script compares the original soil tension capacity (8.5 of
9.0 inches, or 94.44% of soil storage capacity) with 60%, 70% and 90%.
It selects by January–March NSE and evaluates from April 1 with continuous
model state. In `scores.csv`, `is_sample` identifies the unmodified model,
which has a blank `setting`. The `selected` row retains the original model.
Its January–March NSE was 0.888 against 0.864 for 90%. Both the sample and
the selected case therefore scored 0.773 in April–June.

The `grid_only` row reproduces the earlier comparison that excluded the
sample. Its winner, 90%, was the upper limit of that three-point grid.
April–June NSE reached 0.826, while volume error rose from +9.7% to +15.0%
and modified KGE fell from 0.836 to 0.822. The original setting was added
to selection after inspecting those results. Use a new evaluation period
to test the revised selection rule independently.

Both examples write a SHA-256 manifest of their outputs.

## Related Topics

- [API Reference: HmsResults](../api/hms_results.md) - Complete method documentation
- [DSS Operations](dss_operations.md) - Working with DSS files
- [Clone Workflows](clone_workflows.md) - QAQC comparison patterns
- [Execution](execution.md) - Running simulations

---

*For complete API documentation, see [HmsResults API Reference](../api/hms_results.md)*
