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
record for the element with matching units. The gage name comes from the
basin file. The comparison uses the observed series saved with the run.
Recompute the run after changing gage assignments.

Pass `start` and `end` to restrict the comparison to an inclusive window.
For other data sources, pass two flow Series with datetime indexes to
`HmsCalibration.fit_statistics(simulated, observed)`. All metrics use the same
finite pairs at matching timestamps, including the peaks. Check `n_unpaired`
for excluded timestamps in the union of the two series. Positive percent
bias means overprediction. Positive timing error means a late simulated peak.
An undefined ratio returns NaN.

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
print(summary["converged"], summary["variables"], summary["best_retained"])
```

The project version selects the trial format. HMS 4.13 stores the scoring
window in the objective function. HMS 4.14 uses a separate objective target.
Use the matching HMS installation to compute the trial. Windows discovery
also checks `%LOCALAPPDATA%/Programs/HEC/HEC-HMS/<version>` for portable builds.

Trial creation supports one flow target, peak-weighted RMS
error and instance-zero variables. Use a new trial name for each search.
To inspect an existing result, call
`HmsOptimization.read_results(folder / "results" / "OPT_Fit.results")`.

A completed search can reach its iteration limit before convergence.
`reported_objective` is the HMS summary value. `best_retained` describes the
best point in the saved simplex, which may omit earlier evaluations.
The API leaves parameter selection to the caller. Verify any selected values
in a separate simulation before evaluating a validation period.


## Related Topics

- [API Reference: HmsResults](../api/hms_results.md) - Complete method documentation
- [DSS Operations](dss_operations.md) - Working with DSS files
- [Clone Workflows](clone_workflows.md) - QAQC comparison patterns
- [Execution](execution.md) - Running simulations

---

*For complete API documentation, see [HmsResults API Reference](../api/hms_results.md)*
