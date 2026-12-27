"""Cells of ``HmsGrid``: areas on the ground, cell numbers, and the axes of the rainfall.

Expected areas come from the closed formula of the ellipsoid, expected cells and rainfall
from the definition of each grid. The DSS round trips use the native engine, without Java.
"""

import math
import sys
from decimal import Decimal
from fractions import Fraction
from pathlib import Path

import numpy as np
import pytest

gpd = pytest.importorskip("geopandas")
pytest.importorskip("pyproj")

from pyproj import CRS  # noqa: E402
from shapely.geometry import Polygon, box  # noqa: E402

from hms_commander import HmsAorc, HmsGrid  # noqa: E402
from hms_commander.dss import HmsDss, HmsDssGrid  # noqa: E402

pytestmark = pytest.mark.requires_gis

#: First longitude and latitude and the steps of a window of 40 x 40 cells, as published:
#: AORC from south to north, MRMS and PRISM from north to south, MRMS from 0 to 360 degrees.
GRIDS = {
    "AORC": (-130 + 4200 * 0.008333, 20 + 1200 * 0.008333, 0.008333, 0.008333),
    "MRMS": (265.005, 30.395, 0.01, -0.01),
    "PRISM": (-125 + 720 / 24, 49 + 11 / 12 - 480 / 24, 1 / 24, -1 / 24),
}
COLUMNS, ROWS = (20.3, 24.6), (7.2, 9.7)  # sides of the subbasin, counted in cells


def ground_km2(width, south, north):
    """Area of WGS 84 between two parallels, ``width`` degrees wide."""
    a, f = 6378.137, 1 / 298.257223563
    e2 = f * (2 - f)
    e = math.sqrt(e2)

    def q(latitude):
        s = math.sin(math.radians(latitude))
        return s / (1 - e2 * s * s) + math.log((1 + e * s) / (1 - e * s)) / (2 * e)

    return math.radians(width) * a * a * (1 - e2) / 2 * (q(north) - q(south))


def basin(grid):
    """The subbasin on a grid, at longitudes from -180 to 180."""
    lon, lat, dx, dy = GRIDS[grid]
    south, north = sorted(lat + dy * row for row in ROWS)
    west, east = (lon + dx * column - (360 if lon > 180 else 0) for column in COLUMNS)
    return box(west, south, east, north)


def expected(grid):
    """Column and row of each cell in the subbasin, with the area of its part inside."""
    _, lat, dx, dy = GRIDS[grid]

    def parts(first, last):
        for i in range(round(first), round(last) + 1):
            yield i, max(first, i - 0.5), min(last, i + 0.5)

    return {
        (i, j): ground_km2(dx * (e - w), *sorted((lat + dy * s, lat + dy * n)))
        for i, w, e in parts(*COLUMNS)
        for j, s, n in parts(*ROWS)
    }


def rainfall(grid="AORC", dtype="float64", lon="longitude", lat="latitude"):
    """One hour of rainfall on a grid. Each value gives its place: column + 1000 * row."""
    xr = pytest.importorskip("xarray")
    pytest.importorskip("netCDF4")
    x, y, dx, dy = GRIDS[grid]
    i = np.arange(40)
    return xr.Dataset(
        {"rain": (("time", lat, lon), np.float32([i + 1000 * i[:, None]]))},
        coords={
            "time": np.array(["2024-05-20T01"], dtype="datetime64[ns]"),
            lat: (lat, (y + dy * i).astype(dtype), {"units": "degrees_north"}),
            lon: (lon, (x + dx * i).astype(dtype), {"units": "degrees_east"}),
        },
    )


def cells_of(path, first=(600, 300)):
    """Areas of the cells of subbasin A, by column and row counted from ``first``."""
    cells = HmsGrid.read_hrapcells(path).get("A", [])
    return {(c["x"] - first[0], c["y"] - first[1]): c["area"] for c in cells}


def map_basin(tmp_path, polygon, lon, lat, **options):
    out = tmp_path / "cells"
    HmsGrid.map_grid_to_subbasins({"A": polygon}, (lon, lat), out, **options)
    return cells_of(out)


def map_rainfall(tmp_path, dataset, grid="AORC", **options):
    source, out = tmp_path / "rain.nc", tmp_path / "cells"
    dataset.to_netcdf(source)
    HmsGrid.map_aorc_to_subbasins(basin(grid), source, out, "A", **options)
    return cells_of(out)


@pytest.fixture
def convert(monkeypatch):
    """Convert a NetCDF file to DSS. The packages for downloads are not needed."""
    module = sys.modules["hms_commander.HmsAorc"]
    monkeypatch.setattr(module, "_check_aorc_dependencies", lambda: None)
    return lambda *files, **o: HmsAorc.convert_to_dss_grid(
        *files, "/A/B/PRECIP////", **o
    )


@pytest.fixture
def native(monkeypatch):
    """Write and read DSS files without Java."""
    engine = pytest.importorskip("ras_commander_fast_dss")
    if "grid_srs_monolith_parity" not in getattr(engine, "FEATURES", ()):
        pytest.skip("the installed engine does not read grids for hms-commander")
    monkeypatch.delenv("HMS_COMMANDER_DSS_BACKEND", raising=False)
    monkeypatch.setattr(HmsDss, "backend", "native")


# ---------------------------------------------------------------------------
# Areas
# ---------------------------------------------------------------------------


def test_areas_from_pole_to_pole(tmp_path):
    """Every cell used to get the area of a cell at the middle latitude of the grid."""
    lat = np.arange(-89.5, 90)
    cells = map_basin(tmp_path, box(179, -90, 181, 90), [180, 182], lat)
    areas = {(0, j): ground_km2(2, y - 0.5, y + 0.5) for j, y in enumerate(lat)}
    assert cells == pytest.approx(areas, abs=1e-4)
    # The surface of WGS 84 is 510,065,621.7 km2
    assert sum(cells.values()) == pytest.approx(510065621.7 / 180, abs=0.01)


def test_area_below_a_slanted_edge_and_around_a_hole(tmp_path):
    y = np.linspace(60, 61, 2001)
    strips = [ground_km2(61 - (s + n) / 2, s, n) for s, n in zip(y, y[1:])]
    triangle = Polygon([(0, 60), (1, 60), (1, 61)])
    cells = map_basin(tmp_path, triangle, [0.5, 1.5], [60.5, 61.5])
    assert cells == pytest.approx({(0, 0): sum(strips)}, abs=1e-3)

    ring = box(0, 60, 1, 61).difference(box(0.25, 60.25, 0.75, 60.75))
    area = ground_km2(1, 60, 61) - ground_km2(0.5, 60.25, 60.75)
    cells = map_basin(tmp_path, ring, [0.5, 1.5], [60.5, 61.5])
    assert cells == pytest.approx({(0, 0): area}, abs=1e-4)


@pytest.mark.parametrize("first", [0, 1], ids=["0.0417 first", "0.0416 first"])
def test_narrow_subbasin_on_the_first_boundary_of_rounded_centers(tmp_path, first):
    """An average width would lose it in a gap or count it twice."""
    lon = np.round(-120 + np.arange(first, first + 3) / 24, 4)
    edge, half = (lon[0] + lon[1]) / 2, 0.0000234
    polygon = box(edge - half, 29.98, edge + half, 30.02)
    cells = map_basin(tmp_path, polygon, lon, [30, 30 + 1 / 24])
    area = ground_km2(half, 29.98, 30.02)
    assert cells == pytest.approx({(0, 0): area, (1, 0): area}, abs=1e-4)


def test_cells_are_as_wide_as_the_first_interval(tmp_path):
    cells = map_basin(tmp_path, box(0, 0, 1, 1), [0.5], [0.5])  # no interval: 0.01
    assert cells == pytest.approx({(0, 0): ground_km2(0.01, 0, 0.01)}, abs=0.005)
    area = ground_km2(1, 0, 1)
    jump = [178.5, 179.5, -179.5, -178.5]
    cells = map_basin(tmp_path, box(-180, 0, -179, 1), jump, [0.5, 1.5])
    assert cells == pytest.approx({(2, 0): area}, rel=1e-3)
    uneven = [0.5, 1.5, 3.5]
    cells = map_basin(tmp_path, box(1, 1, 4, 4), uneven, uneven)
    south, north = ground_km2(1, 1, 2), ground_km2(1, 3, 4)
    areas = {(1, 1): south, (2, 1): south, (1, 2): north, (2, 2): north}
    assert cells == pytest.approx(areas, rel=2e-3)


@pytest.mark.parametrize("south", [500_000, -500_000])
def test_ground_areas_need_degrees_and_nominal_areas_do_not(tmp_path, south):
    x, y = 500 + 1000 * np.arange(3), south + 500 + 1000 * np.arange(3)
    polygon = box(0, south, 1250, south + 1000)
    cells = map_basin(tmp_path, polygon, x, y, cell_size_km=2)
    assert cells == pytest.approx({(0, 0): 4, (1, 0): 1})
    before = (tmp_path / "cells").read_bytes()
    with pytest.raises(ValueError, match="'A' has latitudes beyond 90 degrees"):
        map_basin(tmp_path, polygon, x, y)
    assert (tmp_path / "cells").read_bytes() == before


# ---------------------------------------------------------------------------
# Cell numbers
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "x", [600.0, 2**53 + 1, 2**63 - 1, np.int64(2**63 - 1), -(2**63) - 1], ids=repr
)
def test_cell_numbers_are_exact(tmp_path, x):
    out = tmp_path / "cells"
    HmsGrid.map_grid_to_subbasins(
        {"A": box(1, 0, 2, 1)}, ([0.5, 1.5], [0.5, 1.5]), out, grid_origin=(x, 7)
    )
    cell = out.read_text().splitlines()[3]
    assert cell.split()[1:3] == [str(int(x) + 1), "7"]


@pytest.mark.parametrize(
    "x",
    [
        0.5,
        math.nan,
        math.inf,
        Decimal("1.99999999999999999"),
        Fraction(2**54 - 1, 2**54),
    ],
    ids=repr,
)
def test_grid_origin_is_whole_numbers(tmp_path, x):
    for origin in [(x, 0), (0, x)]:
        with pytest.raises(ValueError, match="grid_origin must be whole numbers"):
            map_basin(tmp_path, box(0, 0, 1, 1), [0.5], [0.5], grid_origin=origin)


@pytest.mark.parametrize("order", ["latitude longitude", "longitude latitude"])
@pytest.mark.parametrize("dtype", ["float64", "float32"])
@pytest.mark.parametrize("grid", GRIDS)
def test_cells_find_the_rainfall_of_their_place(
    tmp_path, native, convert, grid, dtype, order
):
    """With the longitudes first, cell (i, j) used to find the rainfall of (j, i)."""
    dataset = rainfall(grid, dtype).transpose("time", *order.split())
    values = {(i, j): i + 1000 * j for i, j in expected(grid)}
    if order == "longitude latitude" and GRIDS[grid][3] < 0:
        dataset = dataset.sortby("latitude")  # as the converter asks for
        values = {(i, 39 - j): value for (i, j), value in values.items()}
    cells = map_rainfall(tmp_path, dataset, grid)
    dss = convert(tmp_path / "rain.nc", tmp_path / "rain.dss")
    data = HmsDss.read_grid(dss, HmsDss.get_catalog(dss)[0])["data"]
    assert {(i, j): data[j, i] for i, j in cells} == values


DOWN = {"latitude": slice(None, None, -1)}


@pytest.mark.parametrize(
    "first, target_crs, rows",
    [
        ("time", None, {}),
        ("time", None, DOWN),
        ("longitude", None, {}),
        ("longitude", None, {"latitude": [0]}),  # a single latitude does not descend
        ("time", "SHG", DOWN),
        ("longitude", "SHG", DOWN),
    ],
)
def test_converter_puts_the_longitudes_last(
    tmp_path, monkeypatch, convert, first, target_crs, rows
):
    written = {}
    monkeypatch.setattr(
        HmsDssGrid, "write_grid_timeseries", lambda **o: written.update(o)
    )
    dataset = rainfall().isel(longitude=slice(30)).isel(rows)  # not square
    dataset.transpose(first, "latitude", ...).to_netcdf(tmp_path / "rain.nc")
    convert(tmp_path / "rain.nc", tmp_path / "rain.dss", target_crs=target_crs)
    assert np.array_equal(written["grid_data"], dataset.rain)


@pytest.mark.parametrize("axis", ["latitude", "longitude"])
@pytest.mark.parametrize(
    "order", ["time longitude latitude", "latitude time longitude"]
)
def test_descending_axes_in_another_order_are_refused(
    tmp_path, native, convert, order, axis
):
    """Their record would be upside down or mirrored."""
    dataset = rainfall().isel(longitude=slice(30)).sortby(axis, ascending=False)
    dataset.transpose(*order.split()).to_netcdf(tmp_path / "rain.nc")
    with pytest.raises(ValueError, match="Sort .* into ascending order. Then make the"):
        convert(tmp_path / "rain.nc", tmp_path / "rain.dss")
    assert [path.name for path in tmp_path.iterdir()] == ["rain.nc"]


def test_printed_example_uses_the_numbers_of_the_dss_grid(
    tmp_path, native, convert, monkeypatch
):
    """Its steps must also leave the file of the user as it is."""
    example = Path(__file__).parents[1] / "examples" / "aorc_integration_example.py"
    text = example.read_text(encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    Path("precip").mkdir()
    source = Path("precip/aorc_may2020.nc")
    rainfall().to_netcdf(source)
    before = source.read_bytes()
    watersheds = {"huc12": ["1"], "name": ["A"]}
    names = {
        "HmsAorc": HmsAorc,
        "aorc_nc": source,
        "watersheds": gpd.GeoDataFrame(watersheds, geometry=[basin("AORC")]),
    }
    exec(text[text.index("# 3. Convert") : text.index("# 6. Configure")], names)
    assert source.read_bytes() == before
    dss = "precip/aorc_may2020.dss"
    first = HmsDss.read_grid(dss, HmsDss.get_catalog(dss)[0])["lower_left_cell"]
    cells = cells_of("regions/huc12_1", first)
    assert cells == pytest.approx(expected("AORC"), abs=1e-4)


# ---------------------------------------------------------------------------
# Axes of the rainfall variable
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("dtype", ["float64", "float32"])
@pytest.mark.parametrize("grid", GRIDS)
def test_ordinary_grids(tmp_path, grid, dtype):
    cells = map_rainfall(tmp_path, rainfall(grid, dtype), grid)
    lon, _, dx, _ = GRIDS[grid]
    rounding = 0  # of the edges, in cells
    if dtype == "float32":
        rounding = 3 * float(np.spacing(np.float32(abs(lon)))) / dx
    areas = expected(grid)
    assert cells == pytest.approx(areas, abs=1e-4 + rounding * max(areas.values()))


def packed(ds):
    for axis in ("latitude", "longitude"):
        ds[axis].encoding = {"dtype": "int32", "scale_factor": 1e-6, "_FillValue": -1}
    return ds


def with_bounds(ds):
    for axis in ("time", "latitude", "longitude"):
        ds[axis].attrs["bounds"] = f"{axis}_bnds"
        ds[f"{axis}_bnds"] = (axis, "nv"), np.zeros((ds.sizes[axis], 2))
    return ds


def with_units(ds, east, north, lon="longitude", lat="latitude"):
    ds = ds.rename({"longitude": lon, "latitude": lat})
    for axis, units in [(lon, east), (lat, north)]:
        ds[axis].attrs = {"units": units} if units else {}
    return ds


def with_standard_names(ds):
    for axis in ("longitude", "latitude"):
        ds[axis].attrs["standard_name"] = axis
    return ds.rename(longitude="column", latitude="row")


def with_mapping(ds, attrs, name="crs"):
    ds["rain"].attrs["grid_mapping"] = name
    return ds.assign(crs=((), 0, attrs))


PLAIN = {"grid_mapping_name": "latitude_longitude"}
SPHERE = {**PLAIN, "earth_radius": np.float32(6371200)}
WGS84 = CRS(4326).to_wkt()
BOUND = CRS("+proj=longlat +ellps=GRS80 +towgs84=1,2,3 +type=crs").to_wkt()

ORDINARY = {
    "longitude first": lambda ds: ds.transpose("time", "longitude", "latitude"),
    "packed": packed,
    "bounds": with_bounds,
    "scalar height": lambda ds: ds.assign_coords(height=2.0),
    "scalar x": lambda ds: ds.assign_coords(x=0.0),
    "variable on one axis": lambda ds: ds.assign(weight=("latitude", np.ones(40))),
    "elevation": lambda ds: ds.assign_coords(z=ds.rain[0].drop_vars("time")),
    "no units": lambda ds: with_units(ds, None, None),
    "degrees": lambda ds: with_units(ds, "degrees", "decimal degrees"),
    "degree_E": lambda ds: with_units(ds, "degree_E", "degrees N"),
    "deg": lambda ds: with_units(ds, "deg", "°N "),
    "lower case": lambda ds: ds.longitude.attrs.update(axis="x ") or ds,
    "standard names": with_standard_names,
    "x and y": lambda ds: with_units(ds, "degrees_east", "degrees_north", "x", "y"),
    "x and y, mapping": lambda ds: with_mapping(
        with_units(ds, None, None, "x", "y"), PLAIN
    ),
    "mapping with axes": lambda ds: with_mapping(ds, PLAIN, "crs: latitude longitude"),
    "mapping in WKT": lambda ds: with_mapping(ds, {"crs_wkt": WGS84}),
    "mapping with a short degree": lambda ds: with_mapping(
        ds, {"crs_wkt": WGS84.replace("0.0174532925199433", "0.0174533")}
    ),
    "mapping with height": lambda ds: with_mapping(ds, {"crs_wkt": CRS(4979).to_wkt()}),
    "mapping of a bound CRS": lambda ds: with_mapping(ds, {"spatial_ref": BOUND}),
    "mapping on a sphere": lambda ds: with_mapping(ds, SPHERE),
    "mapping not in the file": lambda ds: with_mapping(ds, PLAIN, "gone"),
}


@pytest.mark.parametrize("change", ORDINARY.values(), ids=ORDINARY)
def test_other_ordinary_files(tmp_path, change):
    cells = map_rainfall(tmp_path, change(rainfall()))
    assert cells == pytest.approx(expected("AORC"), abs=1e-4)


def test_geotiff(tmp_path):
    """xarray names its axes x and y, and keeps its grid mapping in another place."""
    rasterio = pytest.importorskip("rasterio")
    pytest.importorskip("rioxarray")
    lon, lat, dx, dy = GRIDS["PRISM"]
    corner = rasterio.transform.from_origin(lon - dx / 2, lat - dy / 2, dx, -dy)
    shape = {"width": 40, "height": 40, "count": 1, "dtype": "float32"}

    def map_tiff(crs):
        path, out = tmp_path / f"{crs}.tif", tmp_path / "cells"
        with rasterio.open(path, "w", crs=crs, transform=corner, **shape) as tiff:
            tiff.write(np.zeros((1, 40, 40), "float32"))
        HmsGrid.map_aorc_to_subbasins(basin("PRISM"), path, out, "A")
        return cells_of(out)

    assert map_tiff(4326) == pytest.approx(expected("PRISM"), abs=1e-4)
    with pytest.raises(ValueError, match="grid mapping 'spatial_ref' does not state"):
        map_tiff(32615)


@pytest.mark.parametrize(
    "lon, west, east, column",
    [
        (np.arange(0.5, 360), -95, -94, 265),
        (np.arange(-179.5, 180), 265, 266, 85),
        (np.arange(0.5, 360), 265, 266, 265),
        (np.arange(0.5, 360), 0, 0.4, 0),
        (np.arange(-179.5, 180), 179.6, 180, 359),
        (np.arange(0.5, 360), -0.4, -0.1, 359),
        (np.arange(360, dtype="uint16"), -95.4, -94.6, 265),
        (np.arange(-100, 100, dtype="int8"), 264.6, 265.4, 5),
        (np.array([265.0]), 264.996, 264.999, 0),
    ],
)
def test_longitudes_from_0_to_360_and_from_minus_180(tmp_path, lon, west, east, column):
    """A subbasin used to get no cells on a grid that counts the other way."""
    xr = pytest.importorskip("xarray")
    rain = {"rain": (("lat", "lon"), np.zeros((2, len(lon))))}
    xr.Dataset(rain, {"lon": lon, "lat": [0.5, 1.5]}).to_netcdf(tmp_path / "rain.nc")
    out = tmp_path / "cells"
    polygon = box(west, 0, east, 1)
    HmsGrid.map_aorc_to_subbasins(polygon, tmp_path / "rain.nc", out, "A")
    area = ground_km2(east - west, 0, 1)
    assert cells_of(out) == pytest.approx({(column, 0): area}, abs=1e-4)


def test_only_the_rainfall_variable_counts(tmp_path):
    """The other variable has the usual axis names, but another grid in another CRS."""
    dataset = rainfall(lon="lon", lat="lat").assign(
        snow=(("latitude", "longitude"), np.zeros((3, 3)), {"grid_mapping": "utm"}),
        utm=((), 0, {"crs_wkt": CRS(32615).to_wkt()}),
    )
    dataset = dataset.assign_coords(latitude=[29, 30, 31], longitude=[-96, -95, -94])
    for name in (None, "sleet"):
        with pytest.raises(ValueError, match=f"rain.nc .*{name!r}.* axes: rain, snow"):
            map_rainfall(tmp_path, dataset, **({"variable": name} if name else {}))
    with pytest.raises(ValueError, match="'snow' .* grid mapping 'utm'"):
        map_rainfall(tmp_path, dataset, variable="snow")
    with pytest.raises(ValueError, match="axes: none"):
        map_rainfall(tmp_path, dataset[["utm"]])
    cells = map_rainfall(tmp_path, dataset, variable="rain")
    assert cells == pytest.approx(expected("AORC"), abs=1e-4)


def test_descending_unsigned_longitudes_do_not_wrap(tmp_path):
    xr = pytest.importorskip("xarray")
    lon = np.arange(359, -1, -1, dtype="uint16")
    names = {"column": "longitude", "row": "latitude"}
    axes = {"column": lon, "row": np.array([1, 0], dtype="uint8")}
    dataset = xr.Dataset({"rain": (("row", "column"), np.zeros((2, 360)))}, axes)
    for axis, name in names.items():
        dataset[axis].attrs = {"standard_name": name, "units": "degrees"}
    dataset.to_netcdf(tmp_path / "rain.nc")
    out = tmp_path / "cells"
    polygon = box(-95.4, 0.6, -94.6, 0.9)
    HmsGrid.map_aorc_to_subbasins(polygon, tmp_path / "rain.nc", out, "A")
    lines = [line.split() for line in out.read_text().splitlines() if "GRIDCELL" in line]
    assert [(int(x) - 600, int(y) - 300) for _, x, y, *_ in lines] == [(94, 0)]
    assert float(lines[0][4]) == pytest.approx(ground_km2(0.8, 0.6, 0.9), abs=1e-4)


@pytest.mark.parametrize("options", [{}, {"cell_size_km": 111.0}], ids=["ground", "nominal"])
def test_descending_unsigned_grid_coords_do_not_wrap(tmp_path, options):
    out, polygon = tmp_path / "cells", box(264.6, 0.6, 265.4, 0.9)
    lon, lat = np.array([266, 265, 264], dtype="uint16"), np.array([1, 0], dtype="uint8")
    HmsGrid.map_grid_to_subbasins({"A": polygon}, (lon, lat), out, **options)
    lines = [line.split() for line in out.read_text().splitlines() if "GRIDCELL" in line]
    HmsGrid.map_grid_to_subbasins({"A": polygon}, (lon.astype(float), lat.astype(float)), out, **options)
    assert lines == [line.split() for line in out.read_text().splitlines() if "GRIDCELL" in line]
    assert len(lines) == 1
    expected = 111.0**2 * 0.8 * 0.3 if options else ground_km2(0.8, 0.6, 0.9)
    assert float(lines[0][4]) == pytest.approx(expected, abs=1e-2)


def assert_refused(tmp_path, dataset, message):
    (tmp_path / "cells").write_text("old")
    with pytest.raises(ValueError, match=message):
        map_rainfall(tmp_path, dataset)
    assert (tmp_path / "cells").read_text() == "old"


@pytest.mark.parametrize("owner", ["weight", "rain"])
def test_second_longitude_counts_if_the_rainfall_names_it(tmp_path, owner):
    dataset = rainfall().assign(weight=("latitude", np.ones(40)))
    values = np.broadcast_to(dataset.longitude, (40, 40))
    dataset["aux"] = ("latitude", "longitude"), values, {"standard_name": "longitude"}
    dataset[owner].attrs["coordinates"] = "latitude aux"
    if owner == "rain":
        assert_refused(tmp_path, dataset, "'rain' .* found: longitude, aux")
    else:
        cells = map_rainfall(tmp_path, dataset)
        assert cells == pytest.approx(expected("AORC"), abs=1e-4)


def one_axis_in_radians(axis):
    """WGS 84 with the unit of one axis changed; the first unit is that of the meridian."""
    unit = 'ANGLEUNIT["degree",0.0174532925199433]'
    parts = WGS84.split(unit)
    assert len(parts) == 4
    units = [unit, unit, unit]
    units[axis] = 'ANGLEUNIT["radian",1]'
    return "".join(part + unit for part, unit in zip(parts, [*units, ""]))


POLE = {
    "grid_mapping_name": "rotated_latitude_longitude",
    "grid_north_pole_latitude": 39.25,
    "grid_north_pole_longitude": -162.0,
}
OTHER_MAPPINGS = {
    "projected": {"crs_wkt": CRS(32615).to_wkt()},
    "rotated pole": {"crs_wkt": CRS.from_cf(POLE).to_wkt()},
    "contradictory": {**POLE, "crs_wkt": WGS84},
    "other meridian": {**PLAIN, "longitude_of_prime_meridian": 2.337},
    "west": {"crs_wkt": CRS("+proj=longlat +axis=wnu +type=crs").to_wkt()},
    "south": {"crs_wkt": CRS("+proj=longlat +axis=esu +type=crs").to_wkt()},
    "latitude in radians": {"crs_wkt": one_axis_in_radians(1)},
    "longitude in radians": {"crs_wkt": one_axis_in_radians(2)},
    "local": {"crs_wkt": 'LOCAL_CS["site",UNIT["metre",1]]'},
    "unreadable": {"crs_wkt": "?"},
}


@pytest.mark.parametrize("attrs", OTHER_MAPPINGS.values(), ids=OTHER_MAPPINGS)
def test_other_grid_mappings_are_refused(tmp_path, attrs):
    for name in ("crs", "crs : latitude longitude"):
        dataset = with_mapping(rainfall(), attrs, name)
        assert_refused(tmp_path, dataset, "grid mapping 'crs' does not state degrees")


@pytest.mark.parametrize(
    "key, east, north",
    [
        ("units", "degrees_west", "degrees_south"),
        ("units", "degrees_north", "degrees_east"),
        ("units", "radians", "degrees_C"),
        ("units", "m", "km"),
        ("standard_name", "projection_x_coordinate", "grid_latitude"),
        ("axis", "Y", "X"),
    ],
)
@pytest.mark.parametrize("axis", ["longitude", "latitude"])
def test_axes_that_state_something_else_are_refused(tmp_path, axis, key, east, north):
    dataset = rainfall()
    dataset[axis].attrs[key] = value = {"longitude": east, "latitude": north}[axis]
    assert_refused(tmp_path, dataset, f"'{axis}' is .*'{value}'")


def nav_lon(ds, name, axes):
    values = np.broadcast_to(ds.longitude, [ds.sizes[axis] for axis in axes])
    attrs = {"standard_name": "longitude"} if name == "nav_lon" else {}
    return ds.assign_coords({name: (axes, values, attrs)})


OTHER_AXES = {
    "x without units": (
        lambda ds: with_units(ds, None, "degrees_north", "x", "y"),
        "'x' has no units",
    ),
    "y without units": (
        lambda ds: with_units(ds, "degrees_east", None, "x", "y"),
        "'y' has no units",
    ),
    "other names": (
        lambda ds: ds.rename(longitude="column", latitude="row"),
        "one longitude, .* found: none",
    ),
    "no coordinates": (
        lambda ds: ds.drop_vars("latitude"),
        "one latitude, .* found: none",
    ),
    "coordinates of another axis": (
        lambda ds: ds.swap_dims(latitude="row"),
        "one latitude, .* found: latitude",
    ),
    "second longitude": (
        lambda ds: nav_lon(ds, "lon", ["longitude"]),
        "found: longitude, lon",
    ),
    "longitude of each cell": (
        lambda ds: nav_lon(ds, "nav_lon", ["latitude", "longitude"]),
        "found: longitude, nav_lon",
    ),
}


@pytest.mark.parametrize("change, message", OTHER_AXES.values(), ids=OTHER_AXES)
def test_other_axes_are_refused(tmp_path, change, message):
    assert_refused(tmp_path, change(rainfall()), message)
