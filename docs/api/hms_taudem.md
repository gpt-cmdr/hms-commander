# HmsTauDEM

Direct TauDEM CLI discovery, execution, and command-manifest helpers.

## Engines

Each TauDEM step runs on one of two engines, chosen per tool:

- **taudem-fast** ([gpt-cmdr/TauDEM-fast](https://github.com/gpt-cmdr/TauDEM-fast)),
  a Rust port of `pitremove`, `d8flowdir`, `aread8`, `threshold`, `streamnet`,
  `dinfflowdir` and `areadinf`. It runs each tool in one multithreaded process
  without MPI, and its outputs match C++ TauDEM for these tools. It does not
  port every option: `aread8 -o`/`-wg`, `areadinf -o`, `d8flowdir -sfdr` and
  `streamnet -o` (outlet-restricted runs) remain C++ only.
- **C++ TauDEM 5**, optionally under `mpiexec`. Every other tool, including
  `moveoutletstostrm`, `gridnet`, `peukerdouglas`, `dropanalysis`,
  `d8hdisttostrm`, `gagewatershed` and `connectdown`, runs only here.

`engine="auto"` (the default) runs a step on taudem-fast when the binary is
found and supports the tool and every option passed to it. Otherwise the step
runs on C++ TauDEM. `engine="taudem"` uses C++ TauDEM for every step.
`engine="taudem-fast"` fails any step that taudem-fast cannot run and never
falls back. The `TAUDEM_ENGINE` environment variable sets the default engine.

taudem-fast is found through the `taudem_fast_path` argument (file or folder),
then the `TAUDEM_FAST_EXE` environment variable, then `search_paths`, then
`PATH`. Each step result records `engine` and `engine_reason`, and the
manifest's `environment` records `engines`, `engine_reasons` and the
taudem-fast path, source and version. The INFO log names the engine of each
step.

For `run_standard_delineation`, `auto` runs PitRemove, D8FlowDir, AreaD8 and
Threshold on taudem-fast. MoveOutletsToStreams, StreamNet with the snapped
outlets (`-o`) and GridNet run on C++ TauDEM. On taudem-fast, `mpi_processes`
starts no MPI launcher. A `streamnet` call without outlets receives
`--emulate-ranks mpi_processes`, so its link numbering matches
`mpiexec -n mpi_processes streamnet`.

On the Logan DEM from [TauDEM's test data](https://github.com/dtarb/TauDEM-Test-Data),
taudem-fast 0.1.0 and C++ TauDEM wrote identical filled DEM, D8 direction,
slope, contributing-area and stream rasters. A standard delineation in `auto`
mode wrote the same `ord.tif`, `w.tif`, `tree.dat` and `coord.dat` as an
all-C++ run (`tests/test_taudem_fast_parity.py`, opt-in through
`TAUDEM_PARITY_DEM` and `TAUDEM_PARITY_OUTLETS`).

```python
from hms_commander import HmsTauDEM

HmsTauDEM.resolve_engine("aread8", ["-p", "p.tif", "-ad8", "ad8.tif"])["engine"]
# 'taudem-fast' when installed, else 'taudem'
result = HmsTauDEM.run_standard_delineation(
    "study", "dem.tif", "outlets.shp", threshold_value=5000,
)
{step["step"]: step["engine"] for step in result["steps"]}
```

### Install taudem-fast

Download the Windows x64 ZIP or Linux x64 (static musl) tarball and
`SHA256SUMS` from [TauDEM-fast releases](https://github.com/gpt-cmdr/TauDEM-fast/releases).
Check the archive with `Get-FileHash -Algorithm SHA256 <archive>` (PowerShell)
or `sha256sum -c SHA256SUMS --ignore-missing` (Linux), extract it, and put the
folder on `PATH` or set `TAUDEM_FAST_EXE` to the executable or its folder.
`taudem-fast --version` confirms the install. HMS Commander does not install
taudem-fast or C++ TauDEM; both are GPL-3 programs that run as separate
processes.

::: hms_commander.HmsTauDEM
    options:
      show_source: true
      heading_level: 2
      show_root_heading: true
      show_root_toc_entry: false
      members_order: source
