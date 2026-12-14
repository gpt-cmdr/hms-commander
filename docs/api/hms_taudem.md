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
then the `TAUDEM_FAST_EXE` environment variable, then `search_paths`, then the
installed `taudem-fast` package, then `PATH`. Each step result records `engine` and `engine_reason`, and the
manifest's `environment` records the preflight plan (`engines`, `engine_reasons`,
and the taudem-fast path, source and version; it inspects the initial DEM for
`pitremove`, while intermediate rasters are checked as each step runs). The INFO
log names the engine of each step.

For `run_standard_delineation`, `auto` runs PitRemove, D8FlowDir, AreaD8 and
Threshold on taudem-fast. MoveOutletsToStreams, StreamNet with the snapped
outlets (`-o`) and GridNet run on C++ TauDEM. On taudem-fast, `mpi_processes`
starts no MPI launcher. A `streamnet` call without outlets receives
`--emulate-ranks mpi_processes`, so its link numbering matches
`mpiexec -n mpi_processes streamnet`.

`dinfflowdir` and `dinfdistdown` have public step wrappers like the D8 tools.
`dinfflowdir` runs on taudem-fast in `auto` mode; `dinfdistdown` is C++ only.
Height Above Nearest Drainage (HAND) is `dinfdistdown(..., stat_method="min",
dist_method="v")`; the defaults are TauDEM's own (`ave`, `h`). Invalid method
tokens, blank `weight_path`, `weight_path` combined with `dist_method="v"`
(TauDEM ignores `-wg` for vertical distance), or non-boolean
`edge_contamination` raise before launch.

taudem-fast uses every core unless told otherwise. Pass `threads=N` to a step
or to `run_standard_delineation` to set `RAYON_NUM_THREADS=N` for each
taudem-fast process, or `threads="mpi_processes"` to use the `mpi_processes`
count. Any `RAYON_NUM_THREADS` already present in `env` or the environment
(matched case-insensitively on Windows, including an explicit empty string in
`env`) wins and is never overwritten. The default, `threads=None`, sets nothing.
Each taudem-fast step records `threads` and `threads_source`.

In `auto` mode, before choosing taudem-fast, each existing raster input is
checked with `HmsTauDEM.taudem_fast_input_incompatibility`. It validates the
TIFF/BigTIFF header, first directory, compression (none, LZW or Deflate),
embedded GeoTIFF transform tags (`ModelTransformationTag` or
`ModelPixelScaleTag` + `ModelTiepointTag`), `GDAL_GEOREF_SOURCES` precedence,
and any `.aux.xml` PAM `GeoTransform` override (case-insensitively). Missing
internal tags (`.tfw`/`.tiffw`/`.wld` world files) and `.aux.xml` PAM overrides
fall back to C++ TauDEM, whose GDAL reader honors them. `GDAL_GEOREF_SOURCES`
overrides that exclude or precede `INTERNAL` fail clearly before launch rather
than silently writing the embedded grid, because neither `taudem-fast` nor
older bundled C++ TauDEM/GDAL builds honor `GDAL_GEOREF_SOURCES`.
taudem-fast 0.1.2 and earlier exit 0 on a GeoTIFF georeferenced by a `.tfw`
and write outputs on the wrong grid
([TauDEM-fast#14](https://github.com/gpt-cmdr/TauDEM-fast/issues/14)). The
step's `engine_reason` and the run report's `step_engines` say why.
`engine="taudem-fast"` skips the fallback and logs a warning;
`resolve_engine(..., check_inputs=False)` disables the check.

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

### Speed, and how it compares with WhiteboxTools

Fill, flow direction and flow accumulation (PitRemove → D8FlowDir → AreaD8) on
real LiDAR terrains, outputs written:

| Terrain | Cells | C++ TauDEM | WhiteboxTools 2.4 | taudem-fast | TauDEM stream cells within 3 cells of a WhiteboxTools stream |
|---|---:|---:|---:|---:|---:|
| Spring Creek, IL | 56 M | 280 s | 7.5 s | 2.1 s | 90% |
| HEC-RAS 7.0 template mosaic | 83 M | 1,036 s | 18.3 s | 3.9 s | 87% |
| Muncie (HEC-RAS example), 73% flat | 36 M | 1,951 s | 17.5 s | 1.8 s | 36% |
| Lake Maurepas (FEMA eBFE) | 608 M | not finished in 3 h | 370 s | 35 s | 58% |

C++ TauDEM ran on a 6-core Linux server at its fastest MPI rank count. There
taudem-fast took 2.5, 4.6, 1.9 and 31 s. WhiteboxTools and the taudem-fast
column ran on an 8-core Windows workstation.

**The output does not change.** taudem-fast's rasters match C++ TauDEM's on
every cell of these terrains. The speed comes from doing TauDEM's own steps in a
cheaper order, not from approximating them. Almost all of the C++ time is flat
routing (Garbrecht and Martz): the C++ code rescans every flat cell once per
step of the longest drainage path across a flat, about 68 billion cell visits on
Muncie. The values it builds are distances from where each flat drains, so
taudem-fast computes the same values in one breadth-first pass that visits each
cell once. On Muncie that step takes 0.7 s instead of 32 minutes. Filling has a
single correct answer, so taudem-fast's parallel Priority-Flood gives the same
elevations, and accumulation adds each cell's upstream areas in TauDEM's order,
so the float32 values match. See
[Where the speed comes from](https://github.com/gpt-cmdr/TauDEM-fast/blob/main/docs/why-its-fast.md).

**WhiteboxTools is fast but gives different answers.** WhiteboxTools, also written
in Rust, was 3.6 to 10.5 times slower than taudem-fast and differs from TauDEM:

- **Edges:** its `FillDepressions` raises flats and depressions that touch the
  raster edge or nodata, which TauDEM drains. On Muncie it raised 13% of cells,
  by up to 35 ft.
- **Flats:** its `--fix_flats` slope builds up across wide flats. It raised
  parts of Lake Maurepas by up to 9.6 ft.
- **Ties:** it breaks ties between equally steep neighbours differently.

On steep terrain the stream networks are close. On flat floodplain and coastal
terrain, where most HEC-RAS and HEC-HMS models are built, they are not. See the
[WhiteboxTools comparison](https://github.com/gpt-cmdr/TauDEM-fast/blob/main/bench/results/whitebox-2026-12.md).

### Install taudem-fast

On Windows x64 and Linux x86_64, `pip install hms-commander` also installs the
[`taudem-fast`](https://pypi.org/project/taudem-fast/) package, which carries the
release executable; `HmsTauDEM` finds it with no `PATH` setup. On other
platforms, build it from [TauDEM-fast](https://github.com/gpt-cmdr/TauDEM-fast)
and put it on `PATH` or set `TAUDEM_FAST_EXE`. HMS Commander does not install
C++ TauDEM. Both engines are GPL-3 programs that run as separate processes;
the `taudem-fast` package is located from its install record, never imported.

::: hms_commander.HmsTauDEM
    options:
      show_source: true
      heading_level: 2
      show_root_heading: true
      show_root_toc_entry: false
      members_order: source
