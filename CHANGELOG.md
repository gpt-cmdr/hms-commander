# Changelog

All notable changes to hms-commander will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.8.0] - 2026-12-27

### ⚠️ Behaviour change: the native DSS engine is the default backend

- **With `HmsDss.backend` and `HMS_COMMANDER_DSS_BACKEND` unset, DSS reads and writes now
  use the native engine `ras-commander-fast-dss`** whenever it imports, instead of HEC
  Monolith (Java). Java is the default only where the engine is not installed or fails to
  load. The first DSS call logs the backend in use once at INFO on the
  `hms_commander.dss` logger. `HmsDss`, `DssCore`, `HmsDssGrid`, `HmsResults`, the DSS
  metadata in `HmsPrj` and `HmsAorc.convert_to_dss_grid` all follow it.
- **To keep Java:** set `HmsDss.backend = "java"` before the first DSS call, or set the
  environment variable `HMS_COMMANDER_DSS_BACKEND=java`. Install the Java backend's
  dependencies with `pip install "hms-commander[dss]"` (pyjnius and ras-commander; Java 8
  or later). `native` and `shadow` can still be forced the same way; an explicit `native`
  without the engine raises `ImportError` and never falls back to Java.
- **What can change in your results** (details in the native backend guide's
  "Differences from the Java backend"):
  - missing values read back as NaN instead of HEC's -901, -902 or -3.4028e38 markers
    (time series and grid cells);
  - the native writers refuse, before writing, input that Monolith would truncate or
    alter: DSS6 units or types longer than 8 characters, non-ASCII pathnames, infinity in
    paired data;
  - `get_catalog` of a file that is not a DSS file raises instead of returning `[]`.
- **`ras-commander-fast-dss` is now a core dependency** (it was in the `dss` extra), with
  the same ranges: `>=0.1.2,<0.4` on CPython for Windows AMD64 and Linux x86_64/aarch64,
  and `>=0.3.0,<0.4` on CPython for macOS arm64/x86_64. The `dss` extra now holds the
  Java backend's dependencies only. The engine requires only numpy and pandas, with no
  version pins.

### Changed

- `length_2d_ft` in the rivers GeoJSON of `HmsGeo` is null when the length cannot be determined, with the
  reason in the new property `length_2d_ft_note` and in a warning. Other rivers in the file keep their
  length. This applies when the CRS is unknown, does not state a position on the earth or is in radians,
  when a point cannot be transformed to a finite position on the earth, when the longitude of a river in
  longitude/latitude jumps by more than 180° between two points, and when pyproj
  (`pip install "hms-commander[gis]"`) is missing, also for models in feet, because the unit of the CRS is
  then not known. Map units were written before.
- A river with fewer than two points, or with a coordinate or height that is missing, not a number or not
  finite, stays in the rivers GeoJSON with its properties, but with a null geometry, a null length and the
  reason. Before, such a river stopped the export, was written as an invalid line of length 0, or put `NaN`
  into the file, which other programs then could not read at all. As before, the export writes straight
  into its target, so a disk that fills up meanwhile leaves an incomplete file. Two exports to the same file at the
  same time can also damage it, as before: run them one after the other.
- `HmsGrid.map_aorc_to_subbasins` reads the axes, their units and the grid mapping of the
  rainfall variable only. It raises `ValueError`, where it used to write a cell file, if
  - `variable` is not given and the file does not have exactly one variable with two or
    more axes. Cell bounds do not count, but a static grid such as elevation does;
  - the rainfall does not have exactly one longitude and one latitude, each a dimension
    with coordinates. They are known by their names (`longitude`, `lon` or `x`, and
    `latitude`, `lat` or `y`) or by their `standard_name`. Coordinates that only another
    variable names do not count;
  - an axis has units other than degrees, or degrees in another direction (such as
    `degrees_west`), or its `standard_name` or `axis` attribute states another axis;
  - an axis named `x` or `y` has no units and the rainfall has no grid mapping;
  - the grid mapping is projected or rotated, does not count degrees east and north from
    Greenwich, or cannot be read.
- `HmsGrid.map_grid_to_subbasins` raises `ValueError` if a real number in the pair
  `grid_origin` is not whole, and if a subbasin has latitudes beyond 90 degrees and
  `cell_size_km` is not given.
- `HmsAorc.convert_to_dss_grid` without `target_crs` raises `ValueError`, before it writes
  anything, if latitudes or longitudes descend in a file with another order of the axes than
  (time, latitude, longitude) or, with a single time, (latitude, longitude). Sort the
  coordinates and the rainfall together into ascending order. Then make the DSS file and the
  cell file again from the sorted file.
- **`HmsBasinBuilder.export_taudem_hms_spec` writes its GeoJSON layers in WGS 84 longitude/latitude.** They had the
  coordinates of the watershed grid. `taudem_hms_spec.json` and the CSV files still have those. One datum operation of
  PROJ moves all layers of a package. How accurate it is depends on the datum, the place and the datum grids that PROJ
  has. Only corners are converted. The middle of a straight edge of 10 km from west to east in UTM is then about 1 m
  off at 30° N, 2 m at 48° N and 14 m at 82° N.
- Derived outlets are written in WGS 84 if the CRS of the boundary contains a datum shift (`TOWGS84`), and in GeoJSON
  also if it has no EPSG code. Otherwise they keep the CRS of the boundary, as before.
- **Verifications, CRS audits and their figures need `fallback_crs` if the watershed grid or boundary has no CRS, or
  only a local one (`LOCAL_CS`), and the reference boundary has a real one.** Without it they raise `ValueError` and
  leave an earlier report as it is. 0.7.0 read such a watershed in the CRS of the reference boundary. That was right
  if it was in that CRS. If not, the boundaries normally did not overlap, and the area was right only by chance, if
  the watershed was in meters. Pass the CRS of the watershed as `fallback_crs`, or save it in the file. This applies
  to `verify_boundary`, `verify_taudem_run`, `audit_crs_alignment`, `create_crs_alignment_figure`,
  `create_verification_figures` and `create_taudem_run_figures`.
- In these methods, `fallback_crs` now also applies to the watershed. Before, it only applied to the reference
  boundary. Check calls that pass it already. If it is the CRS of the watershed, it also applies to outlets, streams,
  a DEM and a gauge without a CRS.
- **Some other inputs that 0.7.0 used now raise `ValueError` too:**
  - An x or y that is infinite or not a number, and longitudes or latitudes beyond 400. The usual case is GeoJSON in
    UTM or State Plane without a `crs` member. GDAL reads it as longitude/latitude, also if you pass `fallback_crs`.
    Some GeoPackages without a CRS are read in the same way. Save the file with its CRS. The check is coarse: a
    handoff package with a latitude of 91° is still written.
  - Outlets, streams, a DEM or a gauge without a CRS, or with only a local one, if the reference boundary and the
    watershed are in different CRSs. The file could be in either of them. Save it with its CRS. If that is the CRS of
    the watershed, you can also pass it as `fallback_crs`. CRSs that give the same coordinates, such as one UTM zone
    in NAD83 and WGS 84, count as one here.
  - A file with a local CRS in another unit than the CRS that would replace it, also in `HmsBasinBuilder`. If the
    local CRS of a grid states no unit, GDAL reports meters. For data in feet, save the file with its real CRS.
  - A watershed grid (`w.tif`) in degrees in `HmsBasinBuilder`, also beside an outlet in a projected CRS. Run TauDEM
    again with a DEM in a projected CRS.
  - A local CRS where positions on the earth are needed: in a handoff package, in GeoJSON output, and in
    `HmsBasinBuilder` if `w.tif` has one, another file has a real CRS and none has an EPSG code. Save the file with
    its real CRS. To derive an outlet, you can also pass it as `fallback_crs`.
  - A position in a handoff package that cannot be converted to longitude/latitude, for example because x or y is
    infinite or not a number.
  - A line or an outline in a handoff package that crosses the date line. In longitude/latitude it would go around the
    earth.
  - Data that no single datum operation of PROJ covers, if PROJ would use different ones for their parts. An example
    is NAD27 data from 35° to 53° N. Convert the files to NAD83 or WGS 84 first.
  - An `area_sqmi` or `area_sqkm` of a subbasin that is not finite and positive, in `export_taudem_hms_spec`,
    `write_basin_scaffold`, `write_sqlite_geometry` and `bootstrap_taudem_project`. These methods check these two
    fields and the CRS before they create or replace a file or folder. The export does not check `area_m2`, and it
    does not notice a missing field.

### Fixed

- **`write_timeseries` on the Java backend silently moved values** when the times did not
  follow HEC-DSS's placement for the pathname's E part: a missing hour, hourly times under
  `15MIN`, month-end days under `1MON`, 29 February then 28 February under `1YEAR`, and
  similar calendar cases. HEC-DSS stores a regular series by position from its first time.
  Both backends now raise `ValueError` before writing. Minute, hour and day intervals are
  checked for a constant step; calendar intervals (week, month, semi-month, tri-month,
  year) against HEC's own placement, through the engine on a temporary file (skipped with
  a warning without the engine). Single values are checked too. Valid calendar series,
  such as a yearly series from 29 February continuing on 1 March, are written as before.
  Some DSS6 day-of-month offset series that HEC's DSS6 library would keep are refused by
  this conservative check, and no DSS version change helps them; the error says so.
- **Native reads of a record of another kind** (`read_timeseries` or `read_grid` on a
  paired-data or time-series pathname) raised the engine's `DssUnsupportedRecordError`
  (a `RuntimeError`); they now raise `ValueError`, as the Java backend does.
- **`length_2d_ft` in the rivers GeoJSON of `HmsGeo.extract_all_gis()` and `HmsGeo.create_geojson_rivers()` was
  the length in map units (0.1.0 to 0.7.0).** Models in feet, such as those in State Plane feet, keep their
  values: the length on the map in the model's own feet, without a correction for the scale of the map
  projection. In every other CRS the property is now the length on the ground in feet of 0.3048 m.
  In a CRS in meters, such as UTM, it was in meters: 3.28 times too small. In longitude/latitude it was in
  degrees, and 0 for rivers shorter than 0.005° (about 1,800 ft from north to south). Export the files of
  such models again, with `crs_epsg` set to the CRS that the model is in; the export does not convert
  coordinates. Multiplying the old lengths gives lengths on the map, not on the ground. A null length is
  missing, not 0: `length_2d_ft_note` states why. HEC-HMS models and results are not affected.
- The geospatial guide and the `.geo` file page called a method that does not exist
  (`HmsGeo.export_all_geojson`; it is `extract_all_gis`), named two Texas State Plane zones wrongly, and
  passed `crs_epsg="EPSG:4326"` to convert an export for web maps. `crs_epsg` only states the CRS the model
  is in. The `HmsGeo` docstrings said that it had a default; it is required.
- **Cell areas from `HmsGrid` are areas on the ground.** `map_grid_to_subbasins` and
  `map_aorc_to_subbasins` write the area of each cell inside a subbasin on the WGS 84
  ellipsoid, in km² with 4 decimals. Versions 0.2.0 to 0.7.0 gave every whole cell of a
  grid the same area, for the middle latitude of the grid, with 2 decimals. In a small AORC
  window (41.0 to 41.2 degrees north) that was 0.64 instead of 0.647 to 0.649 km². The error
  grows with the height of the grid: for cells of 0.01 degrees from 26 to 48 degrees north,
  areas were 12 % too small in the south and 18 % too large in the north. Areas with
  `cell_size_km` stay nominal.
  - *Make again:* cell files that these functions wrote without `cell_size_km`, now with
    the `grid_origin` of the DSS record, then the HEC-HMS runs that use them. Compare the
    total area of each subbasin's cells with its area in the basin model.
- **Rainfall files with another order of the axes.** `HmsAorc.convert_to_dss_grid` puts each
  value into the row of its latitude, the column of its longitude and the record of its
  time, for any order of the axes (descending axes: see above). Versions 0.2.0 to 0.7.0 took
  every file as (time, latitude, longitude) or, with a single time, (latitude, longitude). If
  the lengths of the axes happened to match, they wrote rainfall of other cells and hours
  without an error. Examples are square grids with the longitudes first, and (longitude,
  latitude, time) with as many times as longitudes. Otherwise they raised `ValueError`.
  - *Make again:* every DSS file made from a rainfall file with another order of the axes
    than these two, also if only the time is in another place and if all coordinates ascend.
    Use the source file and a new DSS file name, then make the matching cell files and runs.
    Compare the rainfall of a known off-diagonal cell at a known hour with the source.
- **Longitudes from 0 to 360 degrees.** `map_aorc_to_subbasins` finds the cells of a
  subbasin at -95 degrees in a file with longitudes from 0 to 360, and of one at 265
  degrees in a file from -180 to 180. This needs all subbasins of the call to lie beyond the
  same edge of the grid. Otherwise give subbasins and rainfall the same longitudes. One call
  per subbasin also helps, but only if no subbasin crosses an edge of the grid. Versions
  0.2.0 to 0.7.0 left such subbasins out of the cell file without an error.
  - *Make again:* cell files that lack subbasins.
- **Cell numbers are whole numbers of any size.** With a `grid_origin` of floats, versions
  0.2.0 to 0.7.0 wrote numbers such as `601.0`, which `read_hrapcells` cannot read. NumPy
  integers wrapped around beyond 64 bits.
  - *Make again:* cell files with such numbers.
- `examples/aorc_integration_example.py` gives its cell files the cell numbers of its DSS
  grid. It used arbitrary numbers, which do not match the DSS grid.
- **Areas, lengths and distances of `HmsWatershedVerification` were in map units, under names such as
  `taudem_basin_area_m2` (0.3.0 to 0.7.0).** They now have the unit in their name. They are measured on the ellipsoid
  of the CRS that the report names as `verification_crs`, without a datum shift. If that is only a local CRS, its unit
  is converted to meters. This includes CRS audits, derived outlets (also through `HmsTerrain`) and distances in
  figures. With a reference boundary in State Plane feet, areas were 10.76 times and lengths 3.28 times too large. In
  Web Mercator at 30° N they were 1.34 and 1.16 times too large. In longitude/latitude they were in degrees. In UTM
  and in State Plane meters, areas change by up to 0.2 % and lengths by up to 0.1 % inside the zone. In EPSG:5070,
  lengths change by up to 1.4 % in the conterminous US. In tests, the new lengths were right to 0.1 % up to 500 km
  from the first point of the data, and to 0.4 % up to 1,000 km.
- **Boundaries in different CRSs did not match along long straight edges (0.3.0 to 0.7.0).** Only the corners were
  converted. Two equal strips, 100 km long and 1 km wide, one in UTM and one in longitude/latitude, overlapped by
  80 %. Points are now added to long edges first.
- **Parts of NAD27 data could be shifted against each other beside data in another datum (0.3.0 to 0.7.0).** PROJ
  chooses a datum operation for each point. In a test in Ontario, this shifted two halves of a watershed by 18 m
  against each other, and its area was 29,897 m² instead of 32,424 m². A report, basin file or handoff package now
  uses one operation for all layers that share a CRS.
- **A file in a CRS without an EPSG code was read in the CRS of another file, without converting its coordinates
  (0.3.0 to 0.7.0).** Such CRSs are custom projections, some CRSs with an Esri code, and CRSs with a height system or
  a datum shift. If the two CRSs differed, boundaries did not overlap, and basin files could get wrong areas, `Lag`
  and `Muskingum K`. With `w.tif` in a custom CRS in feet and the outlet in UTM, areas were 10.76 times too large.
  `HmsBasinBuilder` now uses the CRS of `w.tif`, unless that is only a local one.
- **Handoff packages and derived outlets were in the wrong place if their CRS was a custom projection or contained a
  datum shift (0.3.0 to 0.7.0).** GeoJSON files held projected coordinates that programs read as degrees, or the datum
  shift was lost.

### Added

- The native-engine CI job runs the test suite on the default backend, checks that it
  resolves to native, and also runs on macOS.
- `HmsGrid.map_aorc_to_subbasins` takes `grid_origin`, the cell numbers of the DSS grid (as
  `map_grid_to_subbasins` does), and `variable`, the name of the rainfall variable.

### Known errors

These errors are also in 0.2.0 to 0.7.0.

- **The position of longitude/latitude DSS records.** A record can lie up to one cell too
  far east and north. HEC-HMS finds rainfall by cell numbers, not by position. Make the cell
  file and the record from the same ascending coordinates, and give the record's
  `lower_left_cell` as `grid_origin`. A cell file that was numbered independently or remapped
  by position can pick another cell's rainfall even if every number is in range. Compare the
  rainfall of a known off-diagonal cell with the source.
- **The cell size of longitude/latitude DSS records** is the mean of the first longitude
  interval and the first latitude interval. With single-precision or rounded coordinates,
  cells are therefore off by more on a map the farther they are from the first cell. These
  are measured examples, not limits, for the last column of single-precision coordinates
  every 0.01 degrees:
  - 256 columns from 265.005, latitudes from 30.395 to the north: 0.129 cell
  - 256 columns from 265.015, latitudes from 35.005 to the north: 0.285 cell
  - 7,000 columns from 230.005, latitudes from 20.005 to the north: 1.841 cells
  - 7,000 columns from 230.005, latitudes from 54.995 to the south: 2.509 cells

  Uneven intervals and cells that are not square are written without an error. Rainfall
  found by the record's cell numbers is not affected.
- **Cell numbers without `grid_origin`** start at an arbitrary (600, 300) and do not match
  the DSS record. There is no warning. `map_aorc_to_subbasins` always wrote such numbers
  before.
- If latitudes or longitudes descend in a (time, latitude, longitude) or (latitude,
  longitude) file, a DSS record stores them in reverse, so its map is upside down or
  mirrored. The cell numbers of a cell file from the same coordinates still find the right
  rainfall.
- **`convert_to_dss_grid` needs longitudes in degrees east and latitudes in degrees north.** It
  does not check units or the grid mapping. The file must have only one data variable. If
  writing fails midway, grids already written can stay in the DSS file.
- **The first two longitudes and latitudes of a grid set the width and height of all its cells
  in `HmsGrid`.** If other intervals differ from the first, as with rounded or
  single-precision coordinates, neighboring cells leave gaps or overlap by the difference.
  For centers every 1/24 degree with 4 decimals this is 0.0001 degrees, or 0.24 % of a cell.
  The areas then do not add up exactly to the area of the subbasin, and a narrow part of it
  can be lost or counted twice. Cell bounds in the file are ignored.
- `HmsGrid` ignores a grid mapping or coordinates that are named but not in the file. If the
  rainfall names several grid mappings, only the first counts, and contradictions within one
  can remain unnoticed. Longitudes and latitudes on another datum are not converted to
  WGS 84. Travel lengths use one length of a degree for the whole grid. The coordinate
  system and the names of the subbasins are not checked. A subbasin outside the grid, or its
  part beyond the edge of the grid (such as west of Greenwich on a grid from 0 to 360), gets
  no cells, without an error. The argument `method` of `map_aorc_to_subbasins` has no effect.

### If you used `HmsWatershedVerification` or `HmsBasinBuilder` in 0.3.0 to 0.7.0

- Run verifications, CRS audits, figures and derived outlets again, unless all files were in one CRS in meters that
  has an EPSG code and is not Web Mercator. Also run them again in such a CRS if it matters to you that areas in UTM
  change by up to 0.2 %, or lengths in EPSG:5070 by up to 1.4 %.
- Build specs, handoff packages, basin files and projects again from the original files if `w.tif`, `net.shp` or an
  outlet is in a CRS without an EPSG code or with a datum shift. One such file is enough. If `w.tif` is in
  longitude/latitude or Web Mercator, run TauDEM again first, with a DEM in UTM, State Plane or a similar projection.
- Dividing old values by 10.76 or 3.28 gives approximate values on the map, not on the ground, and only if all files
  were in one CRS in feet.
- `Lag` is at least 5 minutes and `Muskingum K` at least 1 hour. They can look right while the areas are wrong.
- How much simulated flows change was not measured.

### Known errors of `HmsWatershedVerification` and `HmsBasinBuilder`

0.7.0 has these errors too. In the first case it could give the right area by chance. Now this area is wrong as well.

- **GDAL reads GeoJSON as longitude/latitude if it names no CRS or an unknown one, gives it as a link, or states it in
  a feature instead of at the top.** Coordinates in meters or feet then pass as degrees if they are small. For a
  square of 1 m² with EPSG:3857 in its feature, 0.7.0 reported 1 m². Now it is 12,304,814,950 m². `fallback_crs` does
  not help. Look at `geopandas.read_file(path).crs`, and save the file with its CRS if it is not right.
- `HmsBasinBuilder` reads a `w.tif` with only a local CRS in the CRS of an outlet or of `net.shp`.
  `derive_taudem_boundary_outlet` without `fallback_crs` reads a watershed without a CRS in that of the seed outlet or
  of the streams. `derive_boundary_outlet` reads streams and a seed outlet without a CRS in that of the boundary. Only
  the unit of a local CRS is checked. If the CRS is another one, positions are wrong.
- Without datum grids, NAD27 is converted by average shifts. PROJ states an accuracy of 5 to 20 m for most of them.
  All layers of a watershed move together, but they can be this far from data in NAD83 or WGS 84.
- GDAL does not keep a datum shift that a file adds to a CRS that GDAL knows. This applies to input files and to the
  `.sqlite` file of the basin builder.
- With only the snapped outlet, `snap_distance_m` is its attribute `Dist_moved`: in TauDEM a number of grid cells.
- Coordinates in reports have three decimals. In longitude/latitude, they and derived outlets can be 75 m off.
- Longitude/latitude data on both sides of 180° are compared as if the two sides were far apart. Overlaps and the
  lengths of streams that cross 180° can be wrong.
- Basin files get areas and lengths from the map. With `w.tif` in Web Mercator, they are too large.
- Areas in basin files have six decimals. Subbasins below about 1.3 m² (English units) or 0.5 m² (SI) get 0.0.
- Figure axes are labeled in meters, whatever the unit is. Rasters in another CRS than the reference boundary are
  drawn in the wrong place. With a reference boundary in longitude/latitude, the line from an outlet to a boundary
  ends at the point that is nearest in degrees. The distance next to it is the shortest one on the ground.
- `write_basin_scaffold`, `write_sqlite_geometry` and `bootstrap_taudem_project` do not check all coordinates and
  names.
- If writing fails, for example on a full disk, an incomplete file, package or project folder remains. A project
  folder also remains if a new name cannot be used as a file name or is already in the template, or if
  `bootstrap_taudem_atlas14_project` cannot get its storm data. Remove the folder before you try again.

## [0.7.0] - 2026-12-19

### Added

- `HmsTauDEM.dinfflowdir` and `HmsTauDEM.dinfdistdown` step wrappers. `dinfflowdir`
  runs on taudem-fast in `auto` mode; `dinfdistdown` (HAND: `stat_method="min",
  dist_method="v"`) runs on C++ TauDEM.
- `threads=` on HmsTauDEM steps and `run_standard_delineation`: a positive integer, or
  `"mpi_processes"` to use the MPI process count, sets `RAYON_NUM_THREADS` for
  taudem-fast processes. A caller's own `RAYON_NUM_THREADS` wins. The default (`None`)
  sets nothing, as before.
- The TauDEM run report lists each step's engine and reason under `step_engines`.
- `HmsBasinBuilder.compute_safe_muskingum_steps(k_hours, x, dt_minutes)` chooses a
  Muskingum sub-reach count `N` in `[1, 100]` (HEC-HMS 4.13's permitted range) with
  `2KX/dt <= N <= 2K(1-X)/dt`, the range in which all three routing weights are
  non-negative. Using exact rational arithmetic, it returns the integer nearest `K/dt`
  in that bounded range, and logs a warning and returns `min(100, max(1, round(K/dt)))`
  when no integer lies in it.
- `write_basin_scaffold` and `bootstrap_taudem_project` take
  `time_interval_minutes`. When given, each reach's `Muskingum Steps` comes from
  `compute_safe_muskingum_steps` (instead of a fixed 5), the cloned control's
  `Time Interval` is synced to `time_interval_minutes`, and one warning lists the
  subbasins whose SCS lag is less than `dt / 0.29`. `bootstrap_taudem_atlas14_project`
  forwards its `time_interval_minutes` (default `5` minutes). When `write_basin_scaffold`
  or `bootstrap_taudem_project` omits `time_interval_minutes`, `Muskingum Steps` stays
  `5` and the template control interval is preserved. With the fixed 5, a 4-hour reach
  at a 5-minute step had `C1 = -14.2/81.8`, so a dry start routed a rising inflow to a
  negative outflow.
- `HmsArf.compute_kcda_cdas` (and `build_kcda_arf_table`) return `cda` (model area
  units), `area_unit` (`"sq mi"` for English, `"km2"` for Metric, from the basin's
  `Unit System:`), `cda_sqmi` and `cda_ac`.
- `CITATION.cff`, a Contributor Covenant 2.1 `CODE_OF_CONDUCT.md`, and a `Tests`
  workflow that runs the offline test suite on Ubuntu and Windows with Python 3.11
  and 3.12.

### Changed

- **The `dss` extra (and so `all`) accepts `ras-commander-fast-dss` 0.2 and 0.3.** The range
  is now `>=0.1.2,<0.4` (was `>=0.1.2,<0.2`) on CPython for Windows AMD64 and Linux
  x86_64/aarch64. The DSS tests pass on 0.1.2 and 0.3.0. Java stays the default backend.
  - **macOS:** the extra now installs the engine on CPython for macOS arm64 and x86_64, with
    the range `>=0.3.0,<0.4`. 0.1.2 and 0.2.0 have no macOS wheels, so the separate floor
    keeps pip from building an older source distribution. The hms-commander tests have not
    been run on macOS.
  - A new install gets 0.3.0. Compared with 0.1.2, native writes of weekly to yearly series
    are refused with `ValueError` when HEC-DSS would read a value back at another time; DSS6
    weekly to yearly series with a time offset read at HEC's times; a native read of a record
    of another kind raises an error that is also a `ValueError`, as on Java; and creating a
    file on a file system with neither hard links nor an atomic no-replace rename (such as
    FAT or exFAT) raises `OSError`. See "Differences between engine versions" in `docs/user_guide/dss_native_backend.md`.

### Removed

- **Breaking:** `HmsArf.compute_kcda_cdas` and `build_kcda_arf_table` no longer return
  `cda_acres`. It held the basin's area units (square miles or square kilometers), not
  acres. Use `cda` for the same values, or `cda_ac` for acres.

### Fixed

- `HmsTauDEM` `auto` mode no longer runs taudem-fast on raster inputs it misreads.
  `taudem_fast_input_incompatibility` checks each existing input's TIFF header: not a
  TIFF, compression other than none/LZW/Deflate, georeferencing outside the GeoTIFF
  tags (for example a `.tfw` world file) or an `.aux.xml` geotransform sends the step
  to C++ TauDEM, with the reason in `engine_reason`. taudem-fast 0.1.2 and earlier
  exit 0 on a `.tfw`-georeferenced GeoTIFF and write outputs on the wrong grid
  (gpt-cmdr/TauDEM-fast#14). `resolve_engine(check_inputs=False)` turns the check off.
- `HmsArf.apply_arf(arf_table=...)` scales every global `Depth:` line by the mean ARF
  when no `Subbasin:` block anywhere in the met file carries `Depth:` lines (such as
  Frequency Based Hypothetical met files with empty `Subbasin:` blocks) and preserves
  the line break before `End:` in per-subbasin updates. Previously, the global fallback
  was unreachable when empty `Subbasin:` blocks existed (`depths_modified == 0`).
  Only table subbasins that are in the met file count toward the mean, and a call that
  changes no depths logs a warning.
- `HmsArf.lookup_arf_from_dar` is continuous at the first positive curve point: when
  the first knot area is positive, the curve is anchored at `(0, 1.0)` and interpolated
  linearly to its first point (explicit zero-area knots are preserved as given).
  Results change at or below the first positive curve area when its ARF is below 1.0.
- `[0.3.1]` entries that named `HmsDss.write_timeseries` are marked as corrections:
  that release did not include it, and it was added in 0.5.0. The
  `write_timeseries` examples in `docs/data_formats/` use its `times`/`values`
  arguments, and the `create_dss_pathname` example in `docs/user_guide/dss_operations.md`
  uses `data_type`.
- `FrequencyStorm.generate_hyetograph` and `generate_from_ddf` changed the nested
  depth-duration values when `peak_position_pct` was not 67. The peak shift dropped blocks
  at one end of the storm, filled the other end with a constant, and rescaled. Every
  sub-duration maximum of the 24-hour, 5-minute storm was 1.3 to 1.8 percent low at 25, 33
  and 50 percent, and 1.2 percent high at 75 percent. The blocks are now rearranged around
  the new peak with the HMS alternating-block order. Storms at the default 67 percent do not
  change.

## [0.6.1] - 2026-12-03

### Changed

- **taudem-fast installs with hms-commander.** On Windows x64 and Linux x86_64,
  `pip install hms-commander` installs the
  [`taudem-fast`](https://pypi.org/project/taudem-fast/) package
  (`taudem-fast>=0.1.1,<0.2`), which carries the release executable, so
  `HmsTauDEM`'s default `engine="auto"` runs on taudem-fast with no download or
  `PATH` setup. It is found after `taudem_fast_path`, `TAUDEM_FAST_EXE` and
  `search_paths` and before `PATH`, from the package's install record; the GPL
  package is never imported. The source is reported as `"taudem-fast package"`.

## [0.6.0] - 2026-12-03

### Changed

- **`HmsTauDEM` runs the ported TauDEM tools on taudem-fast by default.**
  - Every step chooses an engine. With `engine="auto"` (the default, or the
    `TAUDEM_ENGINE` environment variable), a step runs on
    [taudem-fast](https://github.com/gpt-cmdr/TauDEM-fast) when the binary is found
    and supports the tool and its options. Otherwise it runs on C++ TauDEM.
    `engine="taudem"` keeps the previous all-C++ behavior; `engine="taudem-fast"`
    fails a step taudem-fast cannot run.
  - taudem-fast is found through `taudem_fast_path`, `TAUDEM_FAST_EXE`,
    `search_paths` or `PATH` (`HmsTauDEM.find_taudem_fast`). It needs no MPI. On
    taudem-fast, an outlet-free `streamnet` gets `--emulate-ranks mpi_processes`
    for the C++ link numbering.
  - In `run_standard_delineation`, PitRemove, D8FlowDir, AreaD8 and Threshold run
    on taudem-fast. MoveOutletsToStreams, StreamNet with outlets and GridNet stay
    on C++ TauDEM. Step results add `engine` and `engine_reason`.
    `validate_environment` adds `engines`, `engine_reasons` and the taudem-fast
    path, source and version. It requires `mpiexec` only for C++ steps.
  - New helpers: `normalize_engine`, `find_taudem_fast`, `taudem_fast_version`,
    `taudem_fast_unsupported` and `resolve_engine`.
  - On the Logan test DEM, `auto` and all-C++ runs wrote identical rasters and
    StreamNet tables. `tests/test_taudem_fast_parity.py` repeats the comparison when
    `TAUDEM_PARITY_DEM` is set.

### ⚠️ Breaking changes

- **hms-commander now requires Python 3.11.5 or later** (`requires-python = ">=3.11.5"`).
  Python 3.10 is end-of-life, and pip will not install this release on it. Users on 3.10
  can stay on hms-commander 0.5.0.
  - The floor is 3.11.5, not 3.11.0, because the patched soupsieve releases (3.0.2 and
    later) require it. The patched Pillow (13.0.0) and tornado (6.6) releases require
    Python 3.11.
  - The development `uv.lock` no longer keeps a Python 3.10 branch. That branch held
    Pillow 12.3.0, tornado 6.5.10 and soupsieve 2.10, which were the subject of every open
    Dependabot alert on the lock.
  - The Python 3.10 classifier, the 3.10 CI job, the `py310` black target and an
    `importlib.resources` fallback for Python 3.8 were removed.
  - No behaviour changes on Python 3.11.5 and later.

### Fixed

- **A script that used `HmsHuc` or `HmsGaugeStudy` could hang at interpreter exit.**
  pygeohydro runs its requests on async-retriever's event-loop thread. In
  async-retriever 0.19.3, the atexit cleanup's `stop()` can wait for ever when that
  thread ends at the wrong moment.
  - Once an `HmsHuc` query has started that thread, hms-commander registers an exit hook
    that runs before async-retriever's cleanup. It replaces only that `stop()` with a
    bounded one and waits for nothing itself. async-retriever's cleanup keeps its own lock
    and singleton handling, so a loop thread published at the last moment also gets the
    bounded stop.
  - The bounded stop lets tasks already on the loop finish for up to 20 s, cancels what
    is still running and gives it 2 s for its cleanup, then stops and joins the thread:
    30 s in total by default. Work that ignores cancellation, timers not yet due, and a
    loop thread stuck in blocking code are abandoned at exit, so a caller that needs a
    result must wait for it before the interpreter exits.
  - It acts only when the installed async-retriever is 0.19.3, its `_utils.py` is
    byte-identical to the published 0.19.3 wheel, and the methods are still the ones
    defined there. A patched, source-stripped or other release is left alone, with the
    reason logged at DEBUG.
  - Not covered: async-retriever's cleanup still takes its lock with no time limit. A
    thread that held that lock for ever would block exit, as it does without the guard.
  - It never raises an `Exception`.

  A dependency constraint was considered instead. No current HyRiver release accepts an
  async-retriever without the loop thread: pygeohydro 0.19.3+ and pynhd 0.19.3+ require
  `async-retriever>=0.19.3`. Excluding 0.19.3 resolves only to pygeohydro 0.19.0 and
  pynhd 0.19.0, and pynhd 0.19.0's `NLDI` client fails against the current USGS service.
  There is no async-retriever release after 0.19.3.

  The test session's handling of the loop thread (added with the native CI) now calls the
  same code.

## [0.5.0] - 2026-11-14

### ⚠️ Behaviour changes (read before upgrading)

Java (HEC Monolith) remains the default DSS backend; the native engine is used only when selected or by the engine-only wrappers.

**`HmsCmdr` compute methods (#50).** `compute_run()`, `compute_parallel()`, `compute_batch()` and `compute_with_parameters()`:

- **Return `False` for runs that cannot be verified from the run's own outputs**, including runs HEC-HMS aborted (which returned `True` before) and runs missing from a `.run` file or with no `Log File:` or `DSS File:`. Recheck results from runs reported as successful without an explicit `hms_exe_path`.
- **Raise `RuntimeError` when no installed HEC-HMS suits the project's `.hms` `Version:`**, such as when only older versions are installed. Without `hms_exe_path` they no longer fall back to the first installation found. Pass `hms_exe_path` to run anyway.
- **Select the HEC-HMS version the project declares** (exact or equal, then a newer patch, then the nearest newer minor). Versions now compare numerically; 4.10 no longer sorts before 4.13. `HmsJython.find_hms_executable(version=...)` returns `None` instead of an older version.
- **Raise `TimeoutError`** when a run's log or DSS files are still locked by another compute after `timeout`. `timeout` is now one budget for waiting and running.
- **Leave `<file>.hms-commander-lock` files** beside each run's log and DSS files and in copied or worker folders. They are kept on purpose; do not delete them while a compute may be running.
- **Move an existing run log aside** to `<log name>.hms-commander-prev-<32 hex>` during a compute; it is deleted or restored afterwards.
- **`compute_batch()` runs that share a `Log File:` run in separate HEC-HMS sessions**, one per run, in order.
- **`compute_parallel()` gives each task a free worker folder** (it could overwrite a folder still in use).

**DSS (#46 and related fixes).**

- `write_paired_data()` raises `RuntimeError` on a library error instead of returning `False`, and calls that give all four units and types store float64 input as float64 (PDD) unless `value_type="float"`.
- Java `write_timeseries()` raises `RuntimeError` when the library refuses a write.
- PER-CUM and PER-AVER AORC grids are stamped as periods (D = T - 1h, E = T). Earlier AORC DSS grids give no rain in HEC-HMS: regenerate them and do not merge old and new files.
- `HmsAorc.download()` keeps the requested hours; a date-only `end_time` now means 00:00 of that date.
- HEC Monolith messages no longer reach stdout, which could corrupt DSS files; failure lines are logged at WARNING.
- The `dss` extra now installs `ras-commander-fast-dss>=0.1.2,<0.2` on CPython for Windows AMD64 and Linux x86_64/aarch64 (not macOS).

**Compatibility:** `hms-commander-mcp` 0.1.1 requires `hms-commander>=0.4.0,<0.5`, so it does not install with 0.5.0 until it widens that range.

The sections below give the full detail.

### Added

- `HmsArfTexas`: Texas 1-day areal-reduction factors per Asquith (1999), USGS WRIR 99-4267 (Austin, Dallas, Houston; 1-day, T >= 2 yr, 0-50 mi radius).
  Reproduces WRIR Table 7 as printed by default; `dallas_intercept_correction=True` uses 0.6880 for the Dallas 24-27 mi ARF intercept (printed 0.6800). With `extrapolate=True`, an ARF or S2 outside (0, 1] raises `ValueError` from `circular_arf`, `noncircular_arf` and `depth_distance` (and so `scale_depth`/`scale_hyetograph`). Radius 0 or a tiny radius returns the r = 0 limit (1.0). The Dallas correction makes the ARF approximately continuous at r = 24 mi (residual about 0.0003) and applies over 24 <= r < 27 mi.
  Circular radius/area and scaling depth inputs must be finite and nonnegative; noncircular cell areas must also be positive and otherwise raise `ValueError`. Invalid numeric inputs, including bools, strings, and values outside the float64 range, raise `ValueError`.
- **TexasStorm** (`TexasStorm.generate_hyetograph`) for Texas dimensionless hyetographs: empirical curves (USGS SIR 2004-5075, Supplements 4-5), triangular and L-gamma models (TxDOT 0-4194-4; HDM 2019 Eq. 4-26 to 4-28).
  - `nonmonotone="raise"` (default) or `"running_max"` for the eight published empirical columns that decrease with time; `running_max` records the number of adjusted ordinates and the maximum adjustment (up to 1.09 percent points) in the provenance.
  - `total_depth_inches`, `duration_hours` and `drainage_area_sqmi` must be finite and positive.
  - The 160 mi2 warning applies to the empirical method only (SIR 2004-5075; HDM p. 4-77).
  - Docs state the HDM recommendation (`quartile="all"`, `duration_class="0-72"`), the HDM Table 4-16 8.70 vs SIR 6.37 value at 2.5 percent, the added (0, 0) and (100, 100) end points, and that `nws_hourly` durations of 12-13 hr, 24-25 hr and under 5 hr are unsupported.
- `BalancedFrequencyStorm` - HEC-HMS Frequency Storm (balanced/alternating-block) hyetograph generator validated against HEC-HMS 4.13 output. Existing `FrequencyStorm` is unchanged.
- `HmsDss.read_timeseries()` accepts optional `start_date` and `end_date`, passed to `DssCore.read_timeseries()`.
- **Native DSS backend.** `HmsDss.backend` (or the environment variable `HMS_COMMANDER_DSS_BACKEND`) selects `"java"` (HEC Monolith, the default), `"native"` (the optional `ras_commander_fast_dss` engine, no Java) or `"shadow"` (as in ras-commander: reads return the native result and are compared with Java, grids return Java's grid; writes run on Java and are repeated natively on a temporary copy; differences are logged and the comparison never raises). It applies to `DssCore`, `HmsDss`, `HmsDssGrid` and the readers built on them. The engine is optional: [`ras-commander-fast-dss`](https://pypi.org/project/ras-commander-fast-dss/) (0.1.2 or later) on PyPI (source: [gpt-cmdr/ras-commander-fast-dss](https://github.com/gpt-cmdr/ras-commander-fast-dss)), installed with `pip install ras-commander-fast-dss` or `pip install "hms-commander[dss]"`. Every engine import is guarded, so a missing or broken wheel does not affect the Java backend. The native backend page links the ras-commander Native Rust Engines page for the engine itself and has a brief Attributions section (HEC references and the pydsstools cross-check).
  - Native reads: catalog, time series (same inclusive window filter as Java; HEC missing values as NaN), peak values, paired data, grids (gated on the engine's `grid_srs_monolith_parity` feature) and file version.
  - Native writes (gated on the engine's writer API): time series, paired data, Atlas 14 temporal curves and `HmsDssGrid` specified grids. A closed gate raises `hms_commander.dss.DssCapabilityError`; there is no Java fallback. A failed native write removes a new file only when that write created it: if another process creates the file first, the engine's exclusive create refuses with `FileExistsError` and the other file is kept (`tests/test_dss_native_write_ownership.py`).
  - New methods: `DssCore`/`HmsDss.read_grid()`, `get_file_version()` and `write_timeseries()` (regular intervals, both backends); `HmsDss.get_backend()`, `get_capabilities()` and `get_shadow_summary()`.
  - On DSS6, the native paired-data writer refuses unit or type strings longer than 8 characters (HEC Monolith truncates them silently), and `import_atlas14_temporal()` stores the Y type `CUMULATI`, the value Monolith stores there for `CUMULATIVE`, on both backends. See `docs/user_guide/dss_native_backend.md`.
- **Engine wrappers (ras-commander-fast-dss 0.1.1 and later).** Thin wrappers that pass their arguments to the engine and return its result unchanged. They run on the engine whatever `HmsDss.backend` is (there is no Java route), raise `ImportError` without it and `DssCapabilityError` when the installed version lacks the operation. `HmsDss.get_capabilities()` lists them.
  - `HmsDss.repair(src, dest)`: the DSS7 copy-out recovery. A partial recovery is still published; check `complete` and `not_copied`.
  - `HmsDss.read_paired_data_all()`: every curve of a paired-data record, with labels and stored precision (the engine's `PairedData`). `read_paired_data()` keeps the HMS dict with the first curve.
  - `HmsDss.read_profile()`, `write_profile()` (DSS7 regular profiles), `read_location()`, `read_associated_location()` and `write_location()`.
  - `HmsDssGrid` engine tools, the engine's `gridded` namespace: `import_gridded`, `import_arrays`, `import_zarr`, `list_variables`, `zarr_variables`, `read_zarr`, `calculate`, `calculate_raster`, `sanitize`, `clip`, `normalize`, `shift_times`, `resample_times`, `time_steps`, `series_info`, `read_window`, `read_nearest`, `read_min_max`, `grid_to_point`, `zonal_statistics`, `zone_masks` and `get_features`.
  - `sync=` on the writers (`HmsDss`/`DssCore.write_timeseries`, `write_paired_data`, `write_multiple_paired_data`, `HmsDss.import_atlas14_temporal`, `write_profile`, `write_location`, `HmsDssGrid.write_grid_timeseries` and the engine tools that write). The value is the engine's flush policy and is passed through unchanged. Unstated (`None`), nothing is sent and the installed engine's own default applies; hms-commander does not define that default, which can change between engine releases. The `java` backend does not use it. `get_capabilities().attrs["native_write_sync_available"]` reports the `write_sync_policy` feature. With engine 0.1.2 the value is one of its three modes: `"end"` (its default; `True` means the same, one flush at the end of each write call), `"step"` (a flush at every flush point, which `True` meant up to 0.1.1) and `"none"` (`False`). A named mode needs the engine's `write_sync_modes` feature (`DssCapabilityError` before any file is touched). A stated value also reaches the engine's `create()` for a new file, and `HmsDss.repair()` and `HmsDssGrid.grid_to_point()` take `sync=` with engine 0.1.2.
- **Grid cell lattices in `HmsGrid`.** `get_cell_polygons()` places a grid cell file's cells (hrapcells format) on the map, on HEC's HRAP lattice (`HmsGrid.HRAP_WKT`, 4762.5 m), the SHG lattice (`HmsGrid.SHG_CRS`, EPSG:5070) or any CRS with a cell size. `remap_cell_file()` moves a cell file to another lattice (for example the tenk sample's HRAP cells to 2 km SHG cells): each source cell's area in its subbasin is spread over the target cells it overlaps, in proportion to the overlap in an equal-area projection, so each subbasin keeps its area; boundary cells are approximate because a cell file does not say where in a partly covered cell the subbasin lies. `check_cells_on_grid()` checks a cell file against a grid from `HmsDss.read_grid`: cells outside the record, cells on a missing value, and each subbasin's area-weighted value, which is what HEC-HMS reports as `PRECIP-INC`. Tests: `tests/test_hms_grid_lattice.py` (the tenk HRAP cell areas match the HRAP projection; remapping keeps each subbasin's area).
- **Example notebooks for the native engine.** `06_results_dss` (now "DSS Results, Native Records, and Recovery") adds windows, DSS6/DSS7 writes, every curve of a public four-curve frequency record (HEC-DSSVue `sample7.dss`), `repair` and the `sync` modes. `14a`-`14c` add a second case: the tenk storm of January 1996 from AORC on the SHG lattice, through `HmsAorc` and the engine's NetCDF reader, the cell file moved to SHG and checked, and an HEC-HMS 4.13 run whose `PRECIP-INC` equals the grids' area-weighted depths. The new `23_native_gridded_import_and_grid_tools` imports MRMS (1, 6 and 24 hours), AORC and SNODAS over the tenk basin and uses every grid tool and zonal statistic. Runs and runtimes are in `docs/development/dss-native-notebook-qualification.md`. 14c's control run now names HEC-HMS 4.13 and reads the run's outcome from its log: it had run under the auto-detected HEC-HMS 4.10, which aborted the 4.13 project while `HmsCmdr.compute_run` returned `True`, so the notebook showed the results file shipped with the sample.
- **AORC grids on the SHG lattice.** `HmsAorc.convert_to_dss_grid()` and `HmsDssGrid.write_grid_timeseries()` take `target_crs="SHG"`, with `cell_size` (metres, default 2000), `resample_method` (`"bilinear"`, `"average"` or `"near"`) and `envelope` (SHG metres). The WGS84 cells are warped by the native engine's gridded importer and stored as Albers grid records with the same period D and E parts as the WGS84 route. The default, `target_crs=None`, is unchanged: WGS84 grids through the selected backend.
  - The route needs `ras-commander-fast-dss` with the `gridded_import` feature on every backend; HEC Monolith has no warp, so there is no Java route and no shadow comparison. A missing engine raises `ImportError`, an engine without the feature `DssCapabilityError`. Arguments are checked first, and a refused call leaves no file. `HmsDss.get_capabilities()` lists the route and reports `native_gridded_import_available`.
  - Acceptance: a `local_hms` test moves the tenk sample's cells onto the SHG lattice and runs it through `HmsCmdr` on HEC-HMS 4.4.1 to 4.13 (ten versions; 4.9 with DSS6). Each subbasin's PRECIP-INC equals the area-weighted depth of its cells in the stored grid, with no `WARNING 40503`. A one-off run on real AORC data (January 1996, HEC-HMS 4.13) gave subbasin totals equal to the grid totals. The cells must already be SHG cell indices at the same cell size; they are not created or checked.

### Changed

- The `dss` extra (and so `all`) requests the optional native DSS engine `ras-commander-fast-dss>=0.1.2,<0.2`, under a marker that matches its published wheels (CPython on Windows AMD64 and Linux x86_64/aarch64); pip never builds the Rust source distribution. 0.1.1 and 0.1.2 have no macOS wheels, so macOS is outside the marker; macOS users can build the engine from its sdist.
  - 0.1.2 changes engine behaviour that hms-commander users can see: the default write flush is now once per write call (`sync="end"`; `"step"` is the earlier per-step flush, `"none"` no flush); the gridded importer uses every core by default, and its records (cell values, grid metadata and pathnames) match those of `threads=1`, although the file bytes can differ because DSS stores each record's write time; and a `DssFile` session holds one native handle, so close it before renaming, replacing or deleting its file (on Windows `os.replace` onto a held file fails). hms-commander's own writers use the engine's module-level functions and hold no session. It adds Stage IV GRIB1, PRISM and SNODAS sources and loose GeoTIFFs with a nodata-only `.aux.xml` to `HmsDssGrid.import_gridded`, and makes kilometre-to-metre conversion match HEC-Vortex exactly. DSS6 irregular-pattern time series now need an explicit engine opt-in; hms-commander's time-series writers write regular intervals only, so they do not expose it.
  - 0.1.1 brought the engine's DSS7 crash-recovery fixes (scoped to process death, not power loss), `repair(src, dest)` (a copy-out recovery for damaged DSS7 files; callers check `complete`) and an opt-in `sync=False` on its writers (wrapped by `HmsDss.repair` and the writers' `sync=` argument, above). `tests/test_dss_extra_marker.py` checks the floor and the marker. It is not a core dependency, and Java stays the default backend. The engine's install and capability-gate messages now give `pip install` guidance.
- The Java-path DSS tests (`tests/test_dss_java_fixes.py`, `tests/test_aorc_period_stamps.py::_run_aorc`) pin their backend, so they pass under any `HMS_COMMANDER_DSS_BACKEND`.
- `HmsDss`/`DssCore.write_paired_data()` takes the arguments of `ras_commander.RasDss.write_paired_data`: `x_type`, `y_type`, any number of curves, `labels`, `x_precision`, `y_precision`, `value_type`, `dss_version`, `create_if_missing`, and a DataFrame or Series in place of the arrays. Existing calls keep working: positions are unchanged, `x_label`/`y_label` still work, and an array call that omits any unit or type stores the earlier default for each omitted field (`HOURS`, `FRACTION`, `TIME`, `CUMULATIVE`) as a float32 record, as before, with a `DeprecationWarning`, on every backend. Two behaviours change for existing callers: a library error now raises `RuntimeError` instead of returning `False`; and calls that give all four units and types store float64 input as float64 (PDD) unless `value_type="float"`. The return value stays `True` where `RasDss` returns `None`.

### Fixed

- **`HmsCmdr.compute_run()` returned `True` for runs that HEC-HMS aborted, and could choose an HEC-HMS version older than the project.** The HEC-HMS process exits normally after an abort, so the old check passed. Without `hms_exe_path`, the first installation found was used; folder names were compared as text, so 4.10 came before 4.13. On the HEC-HMS 4.13 `tenk` sample, 4.10 logged `ERROR 20137` and `WARNING 15303: Aborted run` but still created the results DSS. `compute_run()` returned `True`, and callers read the sample's shipped results or stale ones. Recheck results from runs that were reported as successful without an explicit `hms_exe_path`.
  - `compute_run()`, `compute_parallel()`, `compute_batch()` and `compute_with_parameters()` now return `True` only when the run's own outputs show that it computed.
    - Before HEC-HMS starts, the run's `Log File:` and `DSS File:` are read from the `.run` files and locked. An existing run log is moved aside to `<log name>.hms-commander-prev-<32 hex>`, a name unique to the call; an existing file is never replaced (hard link and delete, a no-replace rename, or an exclusive create and copy; never a check then rename). The backup is deleted when the run writes a new log, or moved back when it writes none. The results DSS file's size, modification time and SHA-256 (files up to 512 MB) are recorded.
    - After the run, the script must not have reported an error.
    - A run log must exist, so it was written by this run, even if its bytes equal the earlier log's. It must have a section for this run (`NOTE 15301 ... "<run>"`). That section must have `NOTE 15302`, no `ERROR` line and no `WARNING 15303`.
    - The results DSS file must be new or changed.
    - Nothing is compared with the clock, so clock skew on a file server does not matter, and an unchanged DSS file fails however recent its time. A DSS file over 512 MB is compared by size and modification time only, and a rewrite that keeps every byte, the size and the time is not detected; such runs are reported as failed.
    - Another run's result in a shared log is never credited to the target run. HEC-HMS 4.13 rewrites a run log for every run it computes, so `compute_batch()` now computes runs that share a `Log File:` one HEC-HMS session per run, in the given order and in the same project folder, and verifies each before the next starts. Its `timeout` covers all of those sessions. Runs with their own logs still share one session.
    - A run that is not in a `.run` file, or has no `Log File:` or `DSS File:`, cannot be verified and returns `False`.
    - **Concurrent computes:** each compute locks its run's log and DSS files, and a copied `dest_folder` or `compute_parallel()` worker folder, across threads and processes, from before launch until verification ends. So two overlapping computes can no longer both return `True` from outputs only one of them wrote. Runs with their own files are not held up. `timeout` is one budget for waiting and running: HEC-HMS gets only the time left after a wait, `compute_batch()` shares one budget across all its waits and sessions, and `TimeoutError` (naming the holder) is raised when the files are still held or no time is left. A nested compute on the same files in one thread raises `RuntimeError`. Locks are operating-system locks on `<file>.hms-commander-lock` files. These files are kept, never deleted, so that two processes can never hold one lock on POSIX. A crashed holder's lock is released by the operating system and taken over with a warning.
    - **Interrupted computes:** a backup left by a killed compute is moved back, with a warning, when the run log is missing and it is the only backup. Otherwise backups are kept and listed in a warning. A backup is never used as evidence.
    - `compute_parallel()` now hands each running task a free worker folder. Previously run `i` used `worker_(i % max_workers)`, so a later run could copy over a worker folder that an earlier run was still computing in. `compute_with_parameters()`'s default destination name now includes microseconds.
    - On failure the reason and the log lines are logged at ERROR level. The return types are unchanged.
  - **New `RuntimeError`:** without `hms_exe_path`, all four methods now raise `RuntimeError` instead of running when no installation suits the project's `.hms` `Version:` line. That happens when only older versions (including an older patch) are installed, or when the `Version:` is not a comparable version and no installation has that exact name. The error names the project version and the installed versions. To run anyway, pass `hms_exe_path` explicitly; a warning is logged if it is older than the project.
  - **Version selection:**
    - The selection order is: the exact or an equal version (4.4.0 for 4.4); then a newer patch of the same major.minor; then the newest release of the nearest newer major.minor. Each fallback logs a warning.
    - Versions compare numerically, and a pre-release sorts before its release: 4.13-beta < 4.13-beta2 < 4.13-beta10 < 4.13-rc2 < 4.13-rc10 < 4.13 < 4.13.1. A pre-release suffix is `alpha`/`a`, `beta`/`b` or `rc` with an optional number, compared as a number. Any other suffix (for example `4.13-rc1-hotfix`) is ambiguous: a project with such a `Version:` raises the `RuntimeError` above unless an installation has that exact name. The runtime version check reads a suffixed install folder such as `4.13-beta` as 4.13.
    - `HmsJython.find_hms_executable(version=...)` follows the same order and returns `None` instead of an older version. Without a version, it returns the newest installation in that order. It also has a new `include_defaults` argument.
  - **Evidence:**
    - Test fixtures: real run logs from HEC-HMS 4.10 (aborted) and 4.13 (finished) on `tenk`, and from 4.13 on `castro` (`Future` finished, and `Future` aborted with its gage data removed). The shipped sample `.run` files are fixtures too.
    - `local_hms` tests compute `tenk` with each version and over its shipped results. They also run `castro` as a batch with separate logs and with a shared log (both runs `True`), and with a shared log where `Future` has an invalid subbasin area (`ERROR 42282`, `WARNING 15303`; `Current` `True`, `Future` `False`).
    - `NOTE 15301` and `NOTE 15302` quote the run's name in every shipped sample run log in HEC-HMS 4.4.1 to 4.13.
    - The run-log check was not tested with HEC-HMS 3.x.

- Example `105_guide_calibration_validation`: the River Bend roughness runs had a 180 s `HmsCmdr.compute_run` timeout, which the HEC-HMS 4.13 "Minimum Facility" run can exceed (161 s standalone), so the notebook failed on every DSS backend. The timeout is now 900 s, and the committed outputs were re-executed.
- Archived notebook `original_notebooks/01_multi_version_execution`: its fallback flow selection took the first pathname with `FLOW` in it, which is HEC-HMS's unit-hydrograph pattern record (`FLOW-UNIT GRAPH`, `TS-PATTERN`). On the native backend that record reads with stamps in year 3000 and was reported as a peak flow. It now selects total flow as `HmsResults.get_peak_flows()` does. The archived notebook's committed outputs were not refreshed.
- **AORC DSS grids written by earlier versions give no rain in HEC-HMS; regenerate them.** `HmsDssGrid.write_grid_timeseries()` wrote PER-CUM grids with equal D and E parts, and HEC-HMS treats those cells as missing. Subbasin precipitation is 0, the log has `WARNING 40503` for every subbasin and hour, and the run still reports success. In a one-burst test on the tenk sample (HEC-HMS 4.9, 4.11, 4.12 and 4.13), the Tenkiller peak was 620 cfs, the initial baseflow, against 79,546 cfs with period stamps. It is not a timing shift. Regenerate any AORC DSS file from an earlier version, recheck calibrations and results built on it, and look for `WARNING 40503` in the run log. Do not merge old and new files, because the same hour has two pathnames.
  - PER-CUM and PER-AVER `timestamps` are now period end times, with a new `interval_minutes` argument (default: the stamps' uniform spacing; required for one grid or stamps with gaps), or one more time than there are grids, as boundaries. An AORC stamp T is the end of its hour, so `HmsAorc.convert_to_dss_grid()` writes D = T - 1h and E = T (T = 2020-05-02 00:00 gives `/01MAY2020:2300/01MAY2020:2400/`), on the `java`, `native` and `shadow` backends. A period with no length and an unknown data type now raise `ValueError` on every backend, before anything is written; an unknown type was previously stored as PER-CUM. So do a time that is not a whole minute and a time-zone-aware time other than UTC, which earlier versions stored at its local clock time. A UTC time is still stored at its UTC clock time.
  - Evidence and limits: the figures above come from a synthetic burst on an HRAP-index grid. A new `local_hms` test runs a generated AORC-shaped WGS84 grid through `convert_to_dss_grid()` and `HmsCmdr` on HEC-HMS 4.4.1 to 4.13, with the expected depth and timing; it is also synthetic. HEC-HMS 4.0 to 4.3 were not tested, because `HmsCmdr` does not support them. The runs use File-Specified discretization and check cell lookup and timing, not geographic placement; structured discretization was not run. Versions before 4.10 are tested with an existing DSS6 file: HEC-HMS 4.9 read no DSS7 grid, with either stamp form (`ERROR 12520`, no rain, success reported), and DSS7 was not tried on 4.4.1 to 4.8. The writer does not create a DSS6 file; it keeps the version of an existing one. A real AORC subset (January 1996; 4.11 to 4.13, and 4.9 with DSS6) matched the expected hourly subbasin depths in a one-off run.
  - Known gap: a cell file must use the writer's indexes, round(coordinate / cell size). `HmsGrid.map_aorc_to_subbasins()` and `map_grid_to_subbasins()` without `grid_origin` start at 600, 300, so those cells miss the grid and HEC-HMS 4.13 still gives `WARNING 40503` and no rain. Pass `grid_origin` to `map_grid_to_subbasins()`.
- `read_timeseries()` on the Java backend raises `ValueError` for a pathname that holds another record kind, such as paired data. `get_peak_value()` and `read_paired_data()` return None for the wrong kind, as the shadow backend already did. Each of these crashed the Python process (JVM access violation) when it read a field of the wrong container class.
- The native paired-data writers stored NaN as a HEC missing marker (-901 on DSS6, -3.4028e38 on DSS7) where HEC Monolith stores NaN. Both backends now store NaN, and the native writers refuse infinity before writing.
- `HmsAorc.download()` keeps the hours the caller asks for. It cut every request to whole calendar days, so `"2020-05-01 06:00"` to `"2020-05-01 09:00"` returned all 24 stamps of 1 May. The file records `time_semantics` and `accumulation_interval_hours`. A date with no time now means 00:00, as a stamp: a date-only `end_time` no longer includes that day's other hours, so a request for all of 15 May rain is `"2020-05-15 01:00"` to `"2020-05-16 00:00"`.
- HEC Monolith's DSS library no longer writes messages to stdout. It held a stdout handle from its first message; when a process redirected file descriptor 1 (pytest's capture does this around every test), Windows could reuse that handle value for the next DSS file, and later messages were written into the file, so reads returned altered values and writes failed (`zgtrec6` error 50). Java DSS calls now connect the library's message unit to a private temporary file before the first DSS file opens (`HecDataManager.setMessageFile`, level `DssCore.hec_message_level`, default 1) and log its failure lines at WARNING as `HEC-DSS library reported: ...`.
- `write_timeseries()` on the Java backend raises `RuntimeError` when the library refuses the write. HEC Monolith returned normally from a DSS6 write to a read-only file, and the only report was a console message.
- DSS reads, writes and catalog calls (`DssCore`, the `HmsDss`/`HmsResults` methods built on it, and `HmsDssGrid.write_grid_timeseries()`) close the DSS file before returning, including when they raise. Through pyjnius, HEC Monolith's `HecDss.done()` only lowers a file-cache reference count, so the native file and its DSS locks stayed held for about 6 seconds, or longer if another object held the file. During that time HEC-HMS and other tools could not write the file, and on Windows it could not be renamed or deleted. hms-commander now calls `HecDSSFileAccess.close(path, True)` with the full long absolute path it opened (Windows 8.3 short names are expanded first). A failed close is logged at DEBUG and does not replace the original error.
- DSS time-series stamps (`DssCore.read_timeseries`, `DssCore.get_peak_value` and the `HmsDss`/`HmsResults` readers built on them) use the container's base date and time granularity. Second-granularity records, such as 15-second data, previously came back in January 1900. `attrs['interval']` is in minutes, with a float below one minute (0.25 for 15 seconds).
- `DssCore.get_peak_value()` excludes HEC missing values (-901, -902, -3.4028e38) and NaN from `peak_flow`, `min_value` and `mean_value`; ties return the first maximum.
- `DssCore.read_timeseries()` applies its documented `start_date`/`end_date` window (inclusive); the arguments were ignored.
- `write_paired_data()`, `write_multiple_paired_data()` and `import_atlas14_temporal()` write records again. With pyjnius 1.7.0 and 1.9.0 (both tested), `HecDss.put()` resolved to the wrong overload and nothing was written. Writes now confirm each record is in the file catalog and raise `RuntimeError` when it is not.
- Paired-data writers raise `ValueError` for pathnames without exactly six parts, and for duplicate pathnames in one batch. heclib silently dropped the extra part.
- `import_atlas14_temporal()` writes each probability to its own record, `//{region}/{QUARTILE}/{duration}HR//{probability}/`. The previous eight-slash pathname put every probability of a quartile on one record.
- `HmsResults.get_volume_summary()` and `get_hydrograph_statistics()` compute acre-feet as the trapezoidal integral of CFS over hours times 3600/43560. The previous formula multiplied by the time step twice, and it failed on NumPy 2 (`np.trapz` removed), where the summary was empty.
- `HmsResults.get_precipitation_summary()` and `HmsDss.get_total_precipitation()` total the interval depth (`PRECIP-INC`, legacy `PRECIP`) once per element and run. They previously summed every `PRECIP*` record, including cumulative `PRECIP-CUM`.
- `HmsDss.get_peak_flows()` reads total flow (`FLOW`) only; it could report `FLOW-CUMULATIVE` volumes as peak flows.

## [0.4.0] - 2026-10-04

### Added

- **Read-only text sections** (`HmsText.parse_sections`) parse named sections from caller-supplied `.hms`, `.basin`, `.met`, `.control`, `.run` and `.gage` text without opening files or initializing a project. The hms-commander-mcp server uses this API (#32).
- **DataFrame schemas** (`hms_commander.schemas`) declare the column contracts of the eight `HmsPrj` project DataFrames (#22).
- **ScienceBase example projects** (`HmsExamples.list_sciencebase_projects`, `extract_sciencebase_project`) with cached, SHA-256-verified downloads and provenance records (#16).
- Frequency-storm met reading reports `subbasin_depths`, an explicit keyword-only subbasin selector, storm type, unit system and depth-area reduction method (#31).
- Shared HMS Commander workflows and a generated skills-only plugin (#30, #32).

### Changed

- `clone_basin`, `clone_met` and `clone_control` return `Path` and use the same explicit project or global fallback. Project registry blocks use canonical `Filename:` casing (#18).

### Fixed

- HMS text block parsing is linear. USACE CWMS basins that end with `Zone Configuration` sections previously took over 60 seconds; an empty-header block no longer absorbs the next block (#34).
- `HmsResults.get_precipitation_timeseries()` prefers interval rainfall (`PRECIP-INC`) and rejects cumulative or diagnostic quantities instead of returning the first `PRECIP*` match (#33).
- Blank optional frequency-storm settings return `None` instead of raising `ValueError` (#31).
- Cloned meteorologic registrations use HMS `Precipitation:` blocks (#20).
- DSS time-series value handling used by notebooks 05 and 06; workstation-specific notebook paths removed (#21).

## [0.3.1] - 2026-05-07

### Added

- *Correction:* this list previously named `HmsDss.write_timeseries` (CLB-507). 0.3.1 did not include it; `HmsDss.write_timeseries` was added in 0.5.0.
- **HMS Output Parsing** (`HmsOutput`, `HmsMessage`, `ComputeResult`) for structured parsing of HMS compute log output.
- **TauDEM Integration** (`HmsTauDEM`, `HmsTerrain`) for direct TauDEM execution wrappers with command manifests and run reports.
- **Watershed Verification** (`HmsWatershedVerification`) for boundary handoff outlet selection, figures, and CRS audit support.
- **Round-Trip Validation** (`HmsRoundTripValidator`) for TauDEM-to-HMS basin assembly and parser-of-record validation.
- **Gauge Study Packaging** (`HmsGaugeStudy`, `HmsGaugeData`) for gauge-first study packaging and workspace reports.
- **Areal Reduction Factors** (`HmsArf`) ARF computation pipeline with NOAA Atlas 14 point-to-area conversion.
- **Modified Puls Routing** (`HmsBasin.set_modified_puls_routing`) for configuring Modified Puls routing on reaches.
- **Batch Parameter Management** for `HmsBasin` and `HmsMet` -- bulk update loss, transform, and precipitation parameters across subbasins.
- **HmsSqlite Enhancements** -- flowpath extraction and statistics methods for grid database layers.
- **ScsTypeStorm** (`ScsTypeStorm.generate_hyetograph`) for SCS Type I, IA, II, III storm distributions with bundled `.npy` pattern data.
- Atlas 14 point-frequency storm bootstrap for TauDEM-derived HMS projects.
- Spring Creek TauDEM-to-HMS Atlas 14 example notebook and committed test fixtures.
- Comprehensive pytest suite with 265+ tests across 9 modules.
- CLB Engineering branding banner on project init with doc links in logs.
- LLM-forward contribution guidelines and GitHub issue/PR templates.
- Example notebooks 22-27: HMS guide series covering basic setup, met methods, GIS/terrain, basin methods, calibration, and advanced analysis.
- Cloud-native export integration guide and example notebooks for hms2cng.

### Fixed

- `HmsJython` `SaveProject` and `Compute` calls corrected to match HMS Jython API signatures.
- *Correction:* this list previously named `HmsDss.write_timeseries` QAQC fixes (CLB-507); that method was not in 0.3.1 (see Added).
- `HmsArf.apply_arf` global depth bug fix.
- Phantom API references removed from docs and examples (CLB-340).
- Normalized Atlas 14 manual metric depth overrides before writing HMS frequency-storm depths.
- Aligned `Atlas14Storm.generate_hyetograph_from_ari()` with the DataFrame return contract.
- Tightened storm-generation tests so old ndarray-compatible behavior cannot silently return.

### ⚠️ BREAKING CHANGES

#### Precipitation Methods Return DataFrame

**BREAKING**: `Atlas14Storm.generate_hyetograph()`, `FrequencyStorm.generate_hyetograph()`, and `ScsTypeStorm.generate_hyetograph()` now return `pd.DataFrame` instead of `np.ndarray`.

**What Changed**:
- **Return Type**: `np.ndarray` → `pd.DataFrame`
- **New Columns**: `['hour', 'incremental_depth', 'cumulative_depth']`
- **FrequencyStorm Parameter**: `total_depth` → `total_depth_inches` (for API consistency)

**Why This Change**:
- Standardizes API across hms-commander and ras-commander
- Enables direct integration with HEC-RAS unsteady file writing
- Includes time axis (previously required manual calculation)
- More user-friendly for data analysis and visualization

**Migration Guide**:

| Old Code | New Code |
|----------|----------|
| `hyeto.sum()` | `hyeto['cumulative_depth'].iloc[-1]` |
| `hyeto.max()` | `hyeto['incremental_depth'].max()` |
| `len(hyeto)` | `len(hyeto)` (unchanged) |
| `plt.plot(range(len(hyeto)), hyeto)` | `plt.plot(hyeto['hour'], hyeto['incremental_depth'])` |
| `FrequencyStorm.generate_hyetograph(total_depth=13.2)` | `FrequencyStorm.generate_hyetograph(total_depth_inches=13.2)` |

**HMS Equivalence Preserved**:
Temporal distributions remain exactly HMS-compliant. Only the return wrapper changed. All validation tests continue to pass at 10^-6 precision.

**Files Modified**:
- `hms_commander/Atlas14Storm.py`
- `hms_commander/FrequencyStorm.py`
- `hms_commander/ScsTypeStorm.py`
- `tests/test_atlas14_multiduration.py`
- `tests/test_scs_type.py`

**Related**: Cross-repo API standardization with ras-commander for integrated HMS→RAS workflows.

---

## [0.2.1] - 2026-04-01

### Added

- HmsSqlite for SQLite grid database operations.
- Upstream network analysis primitives.
- Batch parameter management for HmsBasin and HmsMet.
- Quick Wins QW7-QW8: ARF application and Modified Puls import.
- Comprehensive pytest suite with 265 tests.

### Fixed

- Java detection and HMS date parsing in notebook execution.
- All example notebooks re-executed with current API.

---

## [0.1.0] - Initial Release

### Added
- Initial public release of hms-commander
- Static class API for HMS file operations
- Multi-version HMS execution support (3.x and 4.x)
- DSS operations via standalone HEC Monolith integration
- Atlas 14 storm generation
- SCS Type storm generation
- Frequency storm generation (TP-40/Hydro-35)
- HCFCD M3 model integration
- Example notebooks demonstrating all features
- Comprehensive test suite
