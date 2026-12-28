# Clone Workflows

Non-destructive clone operations for QAQC and model comparison workflows.

## Overview

Clone operations are central to HMS Commander's LLM Forward approach. They enable non-destructive model modifications with side-by-side GUI comparison.

## LLM Forward Clone Principles

Clone operations follow these principles:

✅ **Non-Destructive** - Original models preserved
✅ **GUI Verifiable** - Side-by-side comparison in HEC-HMS
✅ **Traceable** - Modification metadata in descriptions
✅ **QAQC-able** - Separate outputs for validation
✅ **Professional** - Client-ready comparison reports

### Non-Destructive Clone Pattern

```mermaid
graph LR
    A[Original_Basin.basin] --> |clone_basin| B[Updated_Basin.basin]
    C[Original_Met.met] --> |clone_met| D[Updated_Met.met]
    E[Baseline_Run] --> |clone_run| F[Updated_Run]

    A -.-> |preserved unchanged| A
    C -.-> |preserved unchanged| C

    B --> |modify parameters| G[CN=85, IA=0.3]
    D --> |update precipitation| H[Atlas 14 depths]

    F --> |references| B
    F --> |references| D
    F --> |separate output| I[updated_results.dss]

    style A fill:#ccffcc
    style C fill:#ccffcc
    style B fill:#ffcccc
    style D fill:#ffcccc
    style I fill:#ccccff
```

## Quick Examples

### Clone Basin for Parameter Study

```python
from hms_commander import HmsBasin

# Create modified basin
HmsBasin.clone_basin(
    template_basin="Original_Basin",
    new_name="Calibrated_Basin",
    description="Calibrated parameters from 2020 storm event"
)

# Now modify parameters in the clone
HmsBasin.set_loss_parameters(
    "Calibrated_Basin.basin",
    "Subbasin1",
    curve_number=85
)
```

### Clone Met Model for Atlas 14

```python
from hms_commander import HmsMet

# Clone and update precipitation
HmsMet.clone_met(
    template_met="TP40_Met",
    new_name="Atlas14_Met",
    description="Updated with NOAA Atlas 14 precipitation depths"
)

# Update depths in clone
atlas14_depths = [2.5, 3.1, 3.8, 4.5, 5.2, 6.0]
HmsMet.update_tp40_to_atlas14("Atlas14_Met.met", atlas14_depths)
```

### Clone Run for QAQC Comparison

```python
from hms_commander import HmsRun

# Create comparison run with separate output
HmsRun.clone_run(
    source_run="Baseline_Run",
    new_run_name="Updated_Run",
    new_basin="Calibrated_Basin",
    new_met="Atlas14_Met",
    output_dss="updated_results.dss",
    description="Calibrated basin + Atlas 14 precipitation"
)
```

## Complete QAQC Workflow

Initialize a working project with the names below and project-relative log
and DSS paths. Keep a dedicated copy for each run so the comparison reads
the verified outputs. Parallel worker folders can be reused for later runs.

```python
from pathlib import Path
from tempfile import mkdtemp
from hms_commander import HmsBasin, HmsCmdr, HmsMet, HmsResults, HmsRun

basin = HmsBasin.clone_basin(template_basin="Existing_Basin", new_name="Test_Basin")
HmsBasin.set_loss_parameters(basin, "Sub1", curve_number=80)
HmsMet.clone_met(template_met="Existing_Met", new_name="Test_Met")
HmsRun.clone_run(
    source_run="Baseline",
    new_run_name="Test",
    new_basin="Test_Basin",
    new_met="Test_Met",
    output_dss="test_results.dss",
)

root = Path(mkdtemp(prefix="hms-comparison-"))
print(f"Project copies and results retained in {root}")
outputs = []
for name in ("Baseline", "Test"):
    folder = root / name
    config = HmsRun.get_dss_config(name)
    for field in ("log_file", "dss_file"):
        path = Path(config[field])
        if path.anchor or ".." in path.parts or not path.parts:
            raise ValueError(f"Use a relative {field} inside the project for {name}")
    if not HmsCmdr.compute_run(name, dest_folder=folder):
        raise RuntimeError(f"Verification failed for {name}. Check {folder}")
    outputs.append(folder / config["dss_file"])

comparison = HmsResults.compare_runs(dss_files=outputs, element_name="Outlet")
expected = {f"{path.stem}_{name}" for path, name in zip(outputs, ("Baseline", "Test"))}
if {key.casefold() for key in comparison.columns} != {key.casefold() for key in expected}:
    raise ValueError("Expected one outlet flow series per run. Check the DSS records.")
print(comparison)
```

### Workflow Sequence

```mermaid
sequenceDiagram
    participant Engineer
    participant HmsCmdr
    participant HMS_GUI
    participant HmsResults

    Engineer->>HmsCmdr: clone_basin("Original", "Updated")
    HmsCmdr-->>Engineer: Updated_Basin created

    Engineer->>HmsCmdr: modify Updated_Basin parameters
    Engineer->>HmsCmdr: clone_run("Baseline", "Comparison")

    Engineer->>HmsCmdr: compute_run for each dedicated copy
    HmsCmdr->>HmsCmdr: Verify each run and its project files
    HmsCmdr-->>Engineer: Continue only if both succeeded

    Engineer->>HMS_GUI: Open HEC-HMS
    HMS_GUI-->>Engineer: View side-by-side models

    Engineer->>HmsResults: compare_runs using both verified copies
    HmsResults-->>Engineer: Outlet flow time series

    Engineer->>Engineer: Review and approve

    Note over Engineer,HmsResults: Non-destructive: Original preserved
```

## GUI Verification

After cloning, both models appear in HEC-HMS:

```
Components Manager:
├── Basin Models
│   ├── Original_Basin         (preserved)
│   └── Calibrated_Basin       (modified)
├── Meteorologic Models
│   ├── TP40_Met              (preserved)
│   └── Atlas14_Met           (modified)
└── Simulation Runs
    ├── Baseline_Run          (original)
    └── Updated_Run           (comparison)
```

**Verification Steps:**
1. Open HEC-HMS GUI
2. View both basin models side-by-side
3. Compare parameters visually
4. Run both simulations
5. Compare hydrographs in results viewer

## Clone Utilities

All clone operations use `HmsUtils.clone_file()`:

```python
from hms_commander import HmsUtils

# Core clone utility
HmsUtils.clone_file(
    template_path="original.basin",
    new_path="modified.basin",
    modify_func=lambda content: content.replace("CN: 75", "CN: 85")
)

# Register in project file
HmsUtils.update_project_file(
    hms_file="project.hms",
    entry_type="Basin",
    entry_name="modified"
)
```

### Non-Destructive Project Registration

Clone workflows preserve existing model files. If the destination clone file
already exists, `HmsUtils.clone_file()` raises `FileExistsError` instead of
overwriting it. Use a new scenario name, or intentionally remove the old clone
outside the clone workflow before running the operation again.

When a clone method is called with an initialized `HmsPrj` object, or when the
global `hms` project object is initialized and no explicit project is supplied,
the new component is registered in the `.hms` project file after the clone is
created. HMS Commander writes structured HMS registry blocks for Basin,
meteorologic, and Control entries so the cloned component is visible in the
HEC-HMS GUI and in refreshed project dataframes. The clone APIs use the
`Met`/`Meteorology` terminology, while the `.hms` project file stores
meteorologic registrations under the HMS-native `Precipitation:` block header.

For compatibility with older project files, existing flat registry lines such
as `Basin File:`, `Met File:`, and `Control File:` are treated as already
registered. HMS Commander will not append a duplicate structured block for the
same clone name.

## Common Clone Patterns

### 1. Parameter Sensitivity Study

```python
# Clone for multiple CN values
for cn in [70, 75, 80, 85, 90]:
    HmsBasin.clone_basin(
        template_basin="Base",
        new_name=f"CN_{cn}"
    )
    HmsBasin.set_loss_parameters(f"CN_{cn}.basin", "Sub1", curve_number=cn)
```

### 2. Calibration Iterations

```python
# Clone for calibration attempts
HmsBasin.clone_basin(
    template_basin="PreCalibration",
    new_name="Calibration_v1"
)
```

### 3. Storm Event Comparison

```python
# Clone control for different events
for event in ["2018_Storm", "2019_Storm", "2020_Storm"]:
    HmsControl.clone_control(
        template_control="Base_Control",
        new_name=event
    )
```

## Best Practices

1. **Use descriptive names** - `Atlas14_Updated` not `Model_Copy_2`
2. **Add descriptions** - Document what changed and why
3. **Separate outputs** - Use different DSS files for each run
4. **Preserve originals** - Never modify template files
5. **Version control** - Commit clones to track progression

## Related Topics

- [API Reference: HmsBasin](../api/hms_basin.md) - `clone_basin()`
- [API Reference: HmsMet](../api/hms_met.md) - `clone_met()`
- [API Reference: HmsRun](../api/hms_run.md) - `clone_run()`
- [API Reference: HmsUtils](../api/hms_utils.md) - `clone_file()`
- [Results Analysis](results_analysis.md) - Comparing results

---

*For the LLM Forward approach philosophy, see [CLB Engineering's LLM Forward Approach](../llm_dev/contributing.md)*
