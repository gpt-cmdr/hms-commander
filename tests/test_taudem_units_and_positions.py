"""Units and positions in TauDEM verification reports, basin files and handoff packages.

Expected areas and lengths are geodesic values on the ellipsoid of the CRS. Expected positions come from
pyproj, and for a datum shift from the formulas in ``shift_datum``. None comes from the code under test.
"""

from __future__ import annotations

import copy
import json
import math
import warnings
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

gpd = pytest.importorskip("geopandas")
rasterio = pytest.importorskip("rasterio")

from pyproj import CRS, Geod, Transformer  # noqa: E402
from pyproj.transformer import TransformerGroup  # noqa: E402
from rasterio.features import shapes  # noqa: E402
from rasterio.transform import from_origin  # noqa: E402
from shapely import from_wkt, hausdorff_distance, segmentize, transform, union_all  # noqa: E402
from shapely.geometry import LineString, MultiPolygon, Point, box, mapping, shape  # noqa: E402

from hms_commander import HmsBasinBuilder, HmsWatershedVerification  # noqa: E402
from hms_commander._spatial import write_vector  # noqa: E402

pytestmark = pytest.mark.requires_gis

WGS84 = Geod(ellps="WGS84")
SEATTLE, PHOENIX, KANSAS = (-122.0, 47.6), (-111.9, 33.5), (-98.0, 38.5)
UTM = "EPSG:26910"
STATE_PLANE = "EPSG:2285"  # US survey feet
ALBERS_FEET = "+proj=aea +lat_1=47 +lat_2=48.5 +lat_0=47 +lon_0=-121 +datum=NAD83 +units=us-ft +no_defs"
LOCAL_FEET = 'LOCAL_CS["Site grid",UNIT["US survey foot",0.304800609601219],AXIS["X",EAST],AXIS["Y",NORTH]]'
LOCAL_METERS = 'LOCAL_CS["Site grid",UNIT["metre",1],AXIS["X",EAST],AXIS["Y",NORTH]]'

# CRS, cell size in its unit, place
ORDINARY = {
    "utm": (UTM, 30.0, SEATTLE),
    "state-plane-us-survey-feet": (STATE_PLANE, 100.0, SEATTLE),
    "state-plane-international-feet": ("EPSG:2223", 100.0, PHOENIX),
    "albers": ("EPSG:5070", 30.0, KANSAS),
    "wgs84": ("EPSG:4326", 0.0003, SEATTLE),
    "nad83": ("EPSG:4269", 0.0003, SEATTLE),
}
CRSS = {
    **ORDINARY,
    "web-mercator": ("EPSG:3857", 30.0, SEATTLE),
    "compound": ("EPSG:2285+5703", 100.0, SEATTLE),
    "no-code": (ALBERS_FEET, 100.0, SEATTLE),
}
PROJECTED = {name: case for name, case in CRSS.items() if case[1] > 1}
# PROJ has several operations from NAD27 to WGS 84. It would move the columns of the first run from 50 on by
# another one than those before, and the columns of the second from 11 on.
NAD27 = {
    "nad27-illinois": ("EPSG:26716", 30.0, (-89.27687, 39.99164)),
    "nad27-ontario": ("EPSG:26717", 30.0, (-80.2131, 47.99193)),
}

GRS80, CLARKE = (6378137.0, 1 / 298.257222101), (6378206.4, 1 - 6356583.8 / 6378206.4)
# The operation to WGS 84 that is for the whole of a test area: its shift and the ellipsoid of the datum
OPERATIONS = {
    "EPSG:26716": ((-8, 160, 176), CLARKE),  # NAD27 to WGS 84 (4), United States without Alaska
    "EPSG:26717": ((-8, 160, 176), CLARKE),
    "EPSG:3338": ((-2, 0, 4), GRS80),  # NAD83 to WGS 84 (2), Aleutian Islands on both sides of the date line
}
with warnings.catch_warnings(action="ignore"):  # Normally PROJ has no datum grids for NAD27. pip does not install them
    NAD27_GRIDS = TransformerGroup("EPSG:4267", "EPSG:4326").best_available
SHIFT = (100.0, 200.0, 300.0)
SHIFTED = CRS("EPSG:26915").to_wkt("WKT1_GDAL").replace(
    'AUTHORITY["EPSG","6269"]]', 'TOWGS84[100,200,300,0,0,0,0],AUTHORITY["EPSG","6269"]]'
)
BOUND = {
    "bound": "+proj=utm +zone=15 +datum=NAD83 +towgs84=100,200,300 +units=m +no_defs",
    "bound-with-code": SHIFTED,
    "bound-with-heights": f'COMPD_CS["with heights",{SHIFTED},{CRS("EPSG:5703").to_wkt("WKT1_GDAL")}]',
}


def converter(source, target):
    """Return a function that converts x and y, without the heights of a compound CRS."""
    plane = [crs.sub_crs_list[0] if crs.is_compound else crs for crs in (CRS(source), CRS(target))]
    return Transformer.from_crs(*plane, always_xy=True).transform


def to_lonlat(geometry, crs, target="EPSG:4326"):
    """Return the longitudes and latitudes of a point, a line or a polygon without holes, usually in WGS 84."""
    line = geometry.exterior if geometry.geom_type == "Polygon" else geometry
    return converter(crs, target)(*line.xy)


def ground_area(polygon, crs):
    geodetic = CRS(crs).geodetic_crs
    lon, lat = to_lonlat(segmentize(polygon, polygon.length / 4000), crs, geodetic)
    return abs(geodetic.get_geod().polygon_area_perimeter(lon, lat)[0])


def ground_length(line, crs):
    geodetic = CRS(crs).geodetic_crs
    return geodetic.get_geod().line_length(*to_lonlat(segmentize(line, line.length / 1000), crs, geodetic))


def shift_datum(lon, lat, shift=SHIFT, ellipsoid=GRS80):
    """Move positions along the earth-centered axes. Return their WGS 84 longitudes and latitudes."""

    def shape_of(axis, flattening):
        e2 = flattening * (2 - flattening)
        return e2, lambda phi: axis / np.sqrt(1 - e2 * np.sin(phi) ** 2)

    lam, phi = np.radians(lon), np.radians(lat)
    e2, radius = shape_of(*ellipsoid)
    x = radius(phi) * np.cos(phi) * np.cos(lam) + shift[0]
    y = radius(phi) * np.cos(phi) * np.sin(lam) + shift[1]
    z = radius(phi) * (1 - e2) * np.sin(phi) + shift[2]
    e2, radius = shape_of(6378137.0, 1 / 298.257223563)
    for _ in range(10):
        phi = np.arctan2(z + e2 * radius(phi) * np.sin(phi), np.hypot(x, y))
    return np.degrees(np.arctan2(y, x)), np.degrees(phi)


def layer_in(target, geometries, crs):
    """Convert shapes like GeoPandas, but by the one operation in OPERATIONS if there is one."""
    layer = gpd.GeoSeries(geometries, crs=crs)
    if crs in OPERATIONS:
        if NAD27_GRIDS and OPERATIONS[crs][1] == CLARKE:
            pytest.skip("PROJ has datum grids for NAD27 here. They are better than the shift in OPERATIONS")
        unproject = converter(crs, layer.crs.geodetic_crs)

        def move(corners):
            return np.column_stack(shift_datum(*unproject(*corners.T), *OPERATIONS[crs]))

        layer = gpd.GeoSeries(transform(layer.to_numpy(), move), crs="EPSG:4326")
    return layer.to_crs(target)


def meters_between(lonlat, other):
    return WGS84.inv(*lonlat, *other)[2]


def save(path, geometries, crs=None, **columns):
    """Write a vector file. Without a CRS, a shapefile has no .prj and GeoJSON no ``crs``."""
    gpd.GeoDataFrame(columns or {"id": range(len(geometries))}, geometry=geometries, crs=crs).to_file(path)
    return path


def write_run(root, crs, cell, place, *, reference_crs=None, vector_crs=None):
    """Write a small TauDEM run and a reference boundary.

    The basin has 60 x 60 cells in three subbasins, the terrain only columns 12 to 48 of them. The reference
    has columns 4 to 66, so the two share 56 of 66 columns. The main stem (link 2) leaves through the south
    boundary at ``crossing``. ``vector_crs`` is the CRS of net.shp and the outlets, if it is not the CRS of the grids.
    """
    x0, y0 = converter("EPSG:4326", crs)(*place)

    def at(column, row):
        return x0 + column * cell, y0 + row * cell

    run = SimpleNamespace(
        root=root,
        crs=crs,
        basin=box(*at(0, 0), *at(60, 60)),
        reference=box(*at(4, 0), *at(66, 60)),
        reaches=[
            LineString([at(15, 50), at(30, 30)]),
            LineString([at(30, 30), at(30, -10)]),
            LineString([at(45, 50), at(30, 30)]),
        ],
        crossing=Point(at(30, 0)),
        outlet=Point(at(30, 2)),
        snapped=Point(at(33, 6)),
        gauge=Point(at(30, -12)),
        taudem=root / "04_terrain" / "taudem_work",
    )
    run.taudem.mkdir(parents=True)

    zones = np.zeros((60, 60), dtype="int32")
    zones[:30, :30], zones[30:, :], zones[:30, 30:] = 1, 2, 3
    run.files = {name: run.taudem / f"{name}.tif" for name in ("w", "dem")}
    for path, first, last in zip(run.files.values(), (0, 12), (60, 48)):
        grid = dict(height=60, width=last - first, count=1, transform=from_origin(*at(first, 60), cell, cell))
        with rasterio.open(path, "w", driver="GTiff", dtype="int32", nodata=-9999, crs=crs, **grid) as dst:
            dst.write(zones[:, first:last], 1)

    def save_shp(name, *geometries, **columns):
        layer = layer_in(vector_crs, geometries, crs) if vector_crs else gpd.GeoSeries(geometries, crs=crs)
        run.files[name] = save(run.taudem / f"{name}.shp", list(layer), layer.crs, **columns)

    save_shp(
        "net",
        *run.reaches,
        LINKNO=[1, 2, 3],
        WSNO=[1, 2, 3],
        DSLINKNO=[2, -1, 2],
        USLINKNO1=[-1, 1, -1],
        USLINKNO2=[-1, 3, -1],
        DSNODEID=[-1, -1, -1],
        strmOrder=[1, 2, 1],
        Slope=[0.01, 0.01, 0.01],
    )
    save_shp("outlet", run.outlet)
    save_shp("outlet_snapped", run.snapped)
    save_shp("gauge", run.gauge)

    outline = [segmentize(run.reference, cell)]
    outline = layer_in(reference_crs, outline, crs) if reference_crs else outline
    run.files["reference"] = save(root / "reference.gpkg", list(outline), reference_crs or crs)
    return run


def verify(run, **options):
    return HmsWatershedVerification.verify_taudem_run(run.taudem, run.files["reference"], **options)["metrics"]


def audit(run, part="comparisons", **options):
    return HmsWatershedVerification.audit_crs_alignment(
        run.files["reference"],
        dem_path=run.files["dem"],
        taudem_watershed_raster_path=run.files["w"],
        original_outlet_path=run.files["gauge"],
        snapped_outlet_path=run.files["outlet_snapped"],
        stream_network_path=run.files["net"],
        gauge_point_path=run.files["outlet"],
        **options,
    )[part]


# --- Verification and audit reports -----------------------------------------------------------------


@pytest.mark.parametrize("crs, cell, place", [*CRSS.values(), *NAD27.values()], ids=[*CRSS, *NAD27])
def test_report_gives_ground_areas_and_lengths(tmp_path, crs, cell, place):
    run = write_run(tmp_path, crs, cell, place)
    metrics = verify(run)
    overlap = metrics["polygon_overlap"]
    basin, reference = ground_area(run.basin, crs), ground_area(run.reference, crs)
    shared = ground_area(run.basin.intersection(run.reference), crs)

    assert metrics["taudem_basin_area_m2"] == pytest.approx(basin, rel=1e-6)
    assert metrics["reference_basin_area_m2"] == pytest.approx(reference, rel=1e-6)
    assert overlap["intersection_area_m2"] == pytest.approx(shared, rel=1e-6)
    assert overlap["union_area_m2"] == pytest.approx(basin + reference - shared, rel=1e-6)
    assert overlap["false_negative_area_sqkm"] == pytest.approx((reference - shared) / 1e6, abs=2e-6)
    assert overlap["false_positive_area_sqkm"] == pytest.approx((basin - shared) / 1e6, abs=2e-6)
    assert metrics["stream_network"]["total_length_m"] == pytest.approx(
        sum(ground_length(line, crs) for line in run.reaches), rel=1e-6
    )
    assert metrics["outlet"]["snap_distance_m"] == pytest.approx(
        ground_length(LineString([run.outlet, run.snapped]), crs), abs=0.001
    )


@pytest.mark.parametrize("crs, cell, place", CRSS.values(), ids=CRSS)
def test_report_keeps_overlap_and_coordinates(tmp_path, crs, cell, place):
    run = write_run(tmp_path, crs, cell, place)
    metrics = verify(run)

    assert metrics["polygon_overlap"]["intersection_over_union"] == pytest.approx(56 / 66, abs=1e-5)
    assert metrics["percent_area_difference"] == pytest.approx(-100 * 2 / 62, abs=1e-3)
    assert metrics["outlet"]["original_outlet"] == {
        "x": pytest.approx(run.outlet.x, abs=0.001),
        "y": pytest.approx(run.outlet.y, abs=0.001),
        "inside_reference_boundary": True,
        "inside_taudem_boundary": True,
    }


@pytest.mark.parametrize("suffix", [".shp", ".gpkg", ".geojson"])
@pytest.mark.parametrize("crs, cell, place", ORDINARY.values(), ids=ORDINARY)
def test_area_of_ordinary_files(tmp_path, suffix, crs, cell, place):
    x, y = converter("EPSG:4326", crs)(*place)
    square = box(x, y, x + 60 * cell, y + 60 * cell)
    path = save(tmp_path / f"area{suffix}", [square], crs)
    metrics = HmsWatershedVerification.verify_boundary(path, taudem_boundary_path=path)["metrics"]

    assert metrics["taudem_basin_area_m2"] == pytest.approx(ground_area(square, crs), rel=1e-6)
    assert metrics["reference_basin_area_m2"] == metrics["taudem_basin_area_m2"]
    assert metrics["polygon_overlap"]["intersection_over_union"] == 1.0


def test_one_square_by_hand(tmp_path):
    """6,000 x 6,000 US survey feet are 3,344,522.8 m2 on the map and 116 m2 more on the ground."""
    path = save(tmp_path / "area.shp", [box(1270000, 220000, 1276000, 226000)], STATE_PLANE)
    metrics = HmsWatershedVerification.verify_boundary(path, taudem_boundary_path=path)["metrics"]

    assert metrics["taudem_basin_area_m2"] == pytest.approx(3344639.203, abs=0.01)
    assert metrics["taudem_basin_area_sqkm"] == pytest.approx(3.344639, abs=1e-6)
    assert metrics["taudem_basin_area_sqmi"] == pytest.approx(1.291372, abs=1e-6)


@pytest.mark.parametrize("watershed_crs", [LOCAL_FEET, None], ids=["local", "missing"])
def test_area_in_a_local_crs_uses_its_unit(tmp_path, watershed_crs):
    square = box(0, 0, 1000, 1000)
    metrics = HmsWatershedVerification.verify_boundary(
        save(tmp_path / "reference.gpkg", [square], LOCAL_FEET),
        taudem_boundary_path=save(tmp_path / "watershed.shp", [square], watershed_crs),
    )["metrics"]
    assert metrics["taudem_basin_area_m2"] == pytest.approx((1000 * 1200 / 3937) ** 2, abs=0.01)


@pytest.mark.parametrize("reference_crs", ["EPSG:4326", UTM, "ESRI:102748", "EPSG:3857", ALBERS_FEET])
def test_boundaries_in_different_crss_match(tmp_path, reference_crs):
    run = write_run(tmp_path, STATE_PLANE, 100.0, SEATTLE, reference_crs=reference_crs)
    metrics = verify(run)

    assert metrics["taudem_basin_area_m2"] == pytest.approx(ground_area(run.basin, STATE_PLANE), rel=1e-6)
    assert metrics["reference_basin_area_m2"] == pytest.approx(ground_area(run.reference, STATE_PLANE), rel=1e-6)
    assert metrics["polygon_overlap"]["intersection_over_union"] == pytest.approx(56 / 66, abs=1e-5)
    assert metrics["stream_network"]["total_length_m"] == pytest.approx(
        sum(ground_length(line, STATE_PLANE) for line in run.reaches), rel=1e-6
    )


@pytest.mark.parametrize("width", [100_000, 400_000])
def test_long_edges_follow_the_ground(tmp_path, width):
    """Between only two points, a straight edge in UTM turns into another straight edge in degrees."""
    outer, hole = box(500_000, 4_500_000, 500_000 + width, 4_501_000), box(540_000, 4_500_400, 560_000, 4_500_600)
    strip = outer - hole
    outline = gpd.GeoSeries([segmentize(strip, 100)], crs="EPSG:26915").to_crs("EPSG:4326")
    metrics = HmsWatershedVerification.verify_boundary(
        save(tmp_path / "reference.gpkg", list(outline), "EPSG:4326"),
        taudem_boundary_path=save(tmp_path / "watershed.gpkg", [strip], "EPSG:26915"),
    )["metrics"]

    assert metrics["polygon_overlap"]["intersection_over_union"] == pytest.approx(1.0, abs=1e-5)
    assert metrics["taudem_basin_area_m2"] == pytest.approx(
        ground_area(outer, "EPSG:26915") - ground_area(hole, "EPSG:26915"), rel=1e-6
    )


CORNERS = "500000 4500000, 503000 4500000, 503000 4503000, 500000 4503000, 500000 4500000"
LINK, DOT = "500000 4500000, 500900 4501200", "501000 4501000"


@pytest.mark.parametrize(
    "watershed, streams",
    [
        (f"POLYGON (({CORNERS}))", [f"LINESTRING ({DOT}, {DOT})", f"LINESTRING ({LINK})"]),
        (f"POLYGON (({CORNERS}), ({DOT}, {DOT}, {DOT}, {DOT}))", [f"MULTILINESTRING (({DOT}, {DOT}), ({LINK}))"]),
        (f"MULTIPOLYGON (EMPTY, (({CORNERS})))", [f"LINESTRING ({LINK})"]),
    ],
    ids=["link-of-one-cell", "parts-without-size", "empty-part"],
)
def test_report_accepts_shapes_without_size(tmp_path, watershed, streams):
    """TauDEM writes a link of one cell as a line from a point to itself."""
    crs, square = "EPSG:26915", from_wkt(f"POLYGON (({CORNERS}))")
    outline = gpd.GeoSeries([segmentize(square, 30)], crs=crs).to_crs("EPSG:4326")
    metrics = HmsWatershedVerification.verify_boundary(
        save(tmp_path / "reference.gpkg", list(outline), "EPSG:4326"),
        taudem_boundary_path=save(tmp_path / "watershed.gpkg", [from_wkt(watershed)], crs),
        stream_network_path=save(tmp_path / "net.gpkg", [from_wkt(stream) for stream in streams], crs),
    )["metrics"]

    assert metrics["taudem_basin_area_m2"] == pytest.approx(ground_area(square, crs), rel=1e-6)
    assert metrics["polygon_overlap"]["intersection_over_union"] == pytest.approx(1.0, abs=1e-5)
    assert metrics["stream_network"]["total_length_m"] == pytest.approx(
        ground_length(from_wkt(f"LINESTRING ({LINK})"), crs), rel=1e-6
    )


@pytest.mark.parametrize(
    "name, reference_crs",
    [(name, crs) for name in ("utm", "state-plane-us-survey-feet", "wgs84") for crs in (None, UTM)]
    + [(name, crs) for name, crs in zip(NAD27, ("EPSG:4326", "EPSG:32617"))],
)
def test_distances_are_measured_on_the_ground(tmp_path, name, reference_crs):
    crs, cell, place = {**CRSS, **NAD27}[name]
    run = write_run(tmp_path, crs, cell, place, reference_crs=reference_crs)
    comparisons = audit(run)
    outlet = HmsWatershedVerification.derive_boundary_outlet(
        run.files["reference"], run.files["net"], seed_outlet_path=run.files["gauge"]
    )
    to_boundary = pytest.approx(ground_length(LineString([run.gauge, run.crossing]), crs), abs=0.01)
    to_outlet = pytest.approx(ground_length(LineString([run.gauge, run.outlet]), crs), abs=0.01)
    to_snapped = pytest.approx(ground_length(LineString([run.gauge, run.snapped]), crs), abs=0.01)

    assert comparisons["original_outlet_vs_reference_boundary"]["distance_to_reference_boundary_m"] == to_boundary
    assert comparisons["original_outlet_vs_taudem_boundary"]["distance_to_taudem_boundary_m"] == to_boundary
    assert comparisons["original_outlet_vs_dem_bounds"]["distance_to_dem_bounds_m"] == to_boundary
    assert comparisons["original_vs_snapped_outlet"]["distance_m"] == to_snapped
    assert comparisons["original_outlet_vs_gauge_point"]["distance_m"] == to_outlet
    assert outlet["selection"]["selected_outlet"]["distance_to_seed_m"] == to_boundary


def test_audit_accepts_an_outlet_without_a_shape(tmp_path):
    run = write_run(tmp_path, UTM, 30.0, SEATTLE)
    run.files["gauge"] = save(tmp_path / "gauge.gpkg", [None], UTM)
    outlet = audit(run)["original_outlet_vs_reference_boundary"]

    assert math.isnan(outlet["distance_to_reference_boundary_m"])
    assert outlet["inside_reference_boundary_verification_crs"] is False


@pytest.mark.parametrize(
    "case, reference_crs, to_outlet, to_boundary",
    [(CRSS["state-plane-us-survey-feet"], None, 0.43, 0.37), (NAD27["nad27-ontario"], "EPSG:32617", 0.42, 0.36)],
    ids=["feet", "nad27"],
)
def test_figures_label_distances_in_kilometers(tmp_path, monkeypatch, case, reference_crs, to_outlet, to_boundary):
    """They are 14 and 12 cells of 100 feet or 30 meters. Two files have no CRS."""
    labels = set()

    def keep_labels(figure, output_path):
        labels.update(text.get_text() for axis in figure.axes for text in axis.texts)
        return {"status": "created", "bytes": 0}

    monkeypatch.setattr(HmsWatershedVerification, "_save_figure", staticmethod(keep_labels))
    # GeoPandas would redraw the whole figure after each layer
    monkeypatch.setattr("matplotlib.backend_bases.FigureCanvasBase.draw_idle", lambda self: None)
    run = write_run(tmp_path, *case, reference_crs=reference_crs)
    for name in ("outlet", "dem"):
        remove_crs(run.files[name])
    HmsWatershedVerification.create_crs_alignment_figure(
        run.files["reference"],
        output_path=tmp_path / "figure.png",
        dem_path=run.files["dem"],
        taudem_watershed_raster_path=run.files["w"],
        original_outlet_path=run.files["gauge"],
        gauge_point_path=run.files["outlet"],
        fallback_crs=case[0],
    )

    assert {
        f"Gauge to current outlet: {to_outlet} km",
        f"To DEM extent: {to_boundary} km",
        f"To reference basin: {to_boundary} km",
        f"To TauDEM basin: {to_boundary} km",
    } <= labels


def remove_crs(path, instead=None):
    """Take the CRS out of a file, or state another one ``instead``. The coordinates stay."""
    if path.suffix == ".shp":
        path.with_suffix(".prj").unlink()
        if instead:
            path.with_suffix(".prj").write_text(instead)
        return
    with rasterio.open(path) as src:
        values, profile = src.read(), {**src.profile, "crs": instead}
    with rasterio.open(path, "w", **profile) as dst:
        dst.write(values)


@pytest.mark.parametrize("name", ["net", "outlet", "outlet_snapped", "gauge", "dem"])
def test_file_without_crs_is_read_only_if_its_crs_is_certain(tmp_path, name):
    # The coordinates of ESRI:102748 are those of EPSG:2285
    same = write_run(tmp_path / "same", STATE_PLANE, 100.0, SEATTLE, reference_crs="ESRI:102748")
    before = audit(same)
    remove_crs(same.files[name])
    assert audit(same) == before

    other = write_run(tmp_path / "other", STATE_PLANE, 100.0, SEATTLE, reference_crs=UTM)
    expected = audit(other)
    remove_crs(other.files[name])
    for fallback in (None, UTM):
        with pytest.raises(ValueError, match=f"{name}.(shp|tif)"):
            audit(other, fallback_crs=fallback)
        if name in ("net", "outlet", "outlet_snapped"):
            with pytest.raises(ValueError, match=f"{name}.shp"):
                verify(other, fallback_crs=fallback)
    assert audit(other, fallback_crs=STATE_PLANE) == expected


@pytest.mark.parametrize("name", ["net", "outlet", "outlet_snapped", "gauge", "dem"])
def test_file_is_not_read_in_another_unit(tmp_path, name):
    """The run is in feet. One of its files says meters."""
    run = write_run(tmp_path, STATE_PLANE, 100.0, SEATTLE)
    remove_crs(run.files[name], instead=LOCAL_METERS)
    with pytest.raises(ValueError, match=f"{name}.(shp|tif) is in (metre|Meter). .* is in US survey foot"):
        audit(run)


def test_numbers_that_are_no_longitudes_are_refused(tmp_path):
    """GeoJSON without ``crs`` is read as longitude/latitude, a grid without a CRS in ``fallback_crs``."""
    path = save(tmp_path / "area.geojson", [box(500000, 4500000, 501000, 4501000)])
    with pytest.raises(ValueError, match="area.geojson are not positions in WGS 84"):
        HmsWatershedVerification.verify_boundary(path, taudem_boundary_path=path, fallback_crs=UTM)

    run = write_run(tmp_path, UTM, 30.0, SEATTLE)
    remove_crs(run.files["w"])
    with pytest.raises(ValueError, match="w.tif are not positions in WGS 84"):
        verify(run, fallback_crs="EPSG:4326")


@pytest.mark.parametrize("own_crs", [None, LOCAL_METERS], ids=["missing", "local"])
@pytest.mark.parametrize("suffix", [".shp", ".gpkg", ".tif"])
def test_watershed_without_a_real_crs_needs_fallback_crs(tmp_path, suffix, own_crs):
    """In the CRS of the reference, meters would be read as feet, and its 3.24 km2 would be 0.28 km2."""
    run = write_run(tmp_path, UTM, 30.0, SEATTLE, reference_crs=STATE_PLANE)
    if suffix == ".tif":
        path, option = run.files["w"], "taudem_watershed_raster_path"
        remove_crs(path, instead=own_crs)
    else:
        path, option = save(tmp_path / f"basin{suffix}", [run.basin], own_crs), "taudem_boundary_path"
        if gpd.read_file(path).crs and not own_crs:
            pytest.skip("This version of GDAL marks a GeoPackage without a CRS as longitude/latitude")
    options = {option: path, "output_path": tmp_path / "report.json"}
    options["output_path"].write_text("earlier")

    for method in (HmsWatershedVerification.verify_boundary, HmsWatershedVerification.audit_crs_alignment):
        with pytest.raises(ValueError, match=f"{path.name}.*fallback_crs"):
            method(run.files["reference"], **options)
        if own_crs:
            with pytest.raises(ValueError, match=f"{path.name} is in (metre|Meter). .* is in US survey foot"):
                method(run.files["reference"], **options, fallback_crs=STATE_PLANE)
    assert options["output_path"].read_text() == "earlier"

    metrics = HmsWatershedVerification.verify_boundary(run.files["reference"], **options, fallback_crs=UTM)["metrics"]
    assert metrics["taudem_basin_area_m2"] == pytest.approx(ground_area(run.basin, UTM), rel=1e-6)
    assert metrics["polygon_overlap"]["intersection_over_union"] == pytest.approx(56 / 66, abs=1e-5)

    report = HmsWatershedVerification.audit_crs_alignment(run.files["reference"], **options, fallback_crs=UTM)
    watershed = report["datasets"]["taudem_watershed" if suffix == ".tif" else "taudem_boundary"]
    expected = layer_in(STATE_PLANE, [segmentize(run.basin, 30)], UTM).total_bounds
    assert watershed["resolved_crs"] == UTM
    assert watershed["bounds_in_verification_crs"] == pytest.approx(list(expected), abs=0.01)


def test_spring_creek_beside_a_reference_in_feet(tmp_path, spring_creek_taudem_fixture_root):
    """w.tif has a local CRS in meters, net.shp has none. Both are in EPSG:5070 with cells of 3 m."""
    folder = spring_creek_taudem_fixture_root / "04_terrain/taudem_work"
    with rasterio.open(folder / "w.tif") as src:
        cells = (src.read(1) > 0).astype("uint8")
        outline = union_all([shape(part) for part, _ in shapes(cells, cells == 1, transform=src.transform)])
    outline = gpd.GeoSeries([outline], crs="EPSG:5070").to_crs("EPSG:3436")
    reference = save(tmp_path / "reference.gpkg", list(outline), "EPSG:3436")
    options = {"stream_network_path": folder / "net.shp", "output_path": tmp_path / "report.json"}
    options["output_path"].write_text("earlier")

    with pytest.raises(ValueError, match="w.tif has only the local CRS NAD83 / Conus Albers. .* as fallback_crs"):
        HmsWatershedVerification.verify_taudem_run(folder, reference, **options)
    assert options["output_path"].read_text() == "earlier"

    metrics = HmsWatershedVerification.verify_taudem_run(folder, reference, **options, fallback_crs="EPSG:5070")[
        "metrics"
    ]
    links = gpd.read_file(folder / "net.shp").geometry
    assert metrics["taudem_basin_area_m2"] == pytest.approx(9.0 * cells.sum(), rel=1e-6)
    assert metrics["polygon_overlap"]["intersection_over_union"] == pytest.approx(1.0, abs=1e-5)
    assert metrics["stream_network"]["total_length_m"] == pytest.approx(
        sum(ground_length(link, "EPSG:5070") for link in links), rel=1e-6
    )


# --- One datum operation for all points and layers ----------------------------------------------------


@pytest.mark.parametrize(
    "crs, x, y",
    [("EPSG:26716", 307100, 4430000), ("EPSG:26717", 559006, 5316384), ("EPSG:3338", -2083729, 862934)],
    ids=["nad27-illinois", "nad27-ontario", "nad83-aleutian-islands"],
)
def test_ten_meters_between_two_operations(tmp_path, crs, x, y):
    """PROJ would move the ends to WGS 84 by different operations. The first lines would be 11.4 m and 27.7 m long."""
    square, line = box(x - 90, y - 90, x + 90, y + 90), LineString([(x - 5, y), (x + 5, y)])
    boundary = save(tmp_path / "boundary.gpkg", [square], crs)
    metrics = HmsWatershedVerification.verify_boundary(
        boundary,
        taudem_boundary_path=boundary,
        original_outlet_path=save(tmp_path / "outlet.gpkg", [Point(line.coords[0])], crs),
        snapped_outlet_path=save(tmp_path / "snapped.gpkg", [Point(line.coords[1])], crs),
        stream_network_path=save(tmp_path / "net.gpkg", [line], crs),
    )["metrics"]
    assert metrics["taudem_basin_area_m2"] == pytest.approx(ground_area(square, crs), rel=1e-6)
    assert metrics["stream_network"]["total_length_m"] == pytest.approx(ground_length(line, crs), abs=0.001)
    assert metrics["outlet"]["snap_distance_m"] == pytest.approx(ground_length(line, crs), abs=0.001)

    spec = small_spec(crs, x, y, 100.0)
    spec["reaches"][0]["geometry"] = mapping(line)
    ends = exported(spec, tmp_path / "package")["reaches"]
    assert max(map(meters_between, ends, layer_in("EPSG:4326", [line], crs)[0].coords)) < 0.001


@pytest.mark.parametrize("reference_crs", ["EPSG:26917", "EPSG:5070", "EPSG:4269", "EPSG:6346"])
def test_ten_meters_in_nad27_beside_a_reference_in_nad83(tmp_path, reference_crs):
    """PROJ would move the ends of the line to NAD83 by different operations too. The line would be 27.7 m long."""
    crs, x, y = "EPSG:26717", 559006, 5316384
    square, line = box(x - 90, y - 90, x + 90, y + 90), LineString([(x - 5, y), (x + 5, y)])
    metrics = HmsWatershedVerification.verify_boundary(
        save(tmp_path / "reference.gpkg", layer_in(reference_crs, [square], crs), reference_crs),
        taudem_boundary_path=save(tmp_path / "boundary.gpkg", [square], crs),
        original_outlet_path=save(tmp_path / "outlet.gpkg", [Point(line.coords[0])], crs),
        snapped_outlet_path=save(tmp_path / "snapped.gpkg", [Point(line.coords[1])], crs),
        stream_network_path=save(tmp_path / "net.gpkg", [line], crs),
    )["metrics"]
    assert metrics["polygon_overlap"]["intersection_over_union"] == pytest.approx(1, abs=1e-5)
    assert metrics["taudem_basin_area_m2"] == pytest.approx(ground_area(square, crs), rel=2e-5)
    assert metrics["stream_network"]["total_length_m"] == pytest.approx(ground_length(line, crs), abs=0.001)
    assert metrics["outlet"]["snap_distance_m"] == pytest.approx(ground_length(line, crs), abs=0.001)


@pytest.mark.parametrize("crs, cell, place", NAD27.values(), ids=NAD27)
@pytest.mark.parametrize("zone", ["326", "269"], ids=["to-wgs84", "to-nad83"])
def test_layers_in_two_datums_fit_together(tmp_path, crs, cell, place, zone):
    """The run is in NAD27, the reference in WGS 84 / UTM or NAD83 / UTM."""
    target = crs.replace("267", zone)
    run = write_run(tmp_path, crs, cell, place, reference_crs=target)
    metrics = verify(run)
    outlet, snapped = layer_in(target, [run.outlet, run.snapped], crs)
    assert metrics["polygon_overlap"]["intersection_over_union"] == pytest.approx(56 / 66, abs=1e-5)
    for name, point in (("original_outlet", outlet), ("snapped_outlet", snapped)):
        found = metrics["outlet"][name]
        assert (found["x"], found["y"]) == pytest.approx(point.coords[0], abs=0.002)

    datasets, (position,) = audit(run, "datasets"), layer_in("EPSG:4326", [run.snapped], crs)
    found = datasets["snapped_outlet"]
    assert tuple(found["first_point_in_verification_crs"].values()) == pytest.approx(snapped.coords[0], abs=0.002)
    assert tuple(found["first_point_in_wgs84"].values()) == pytest.approx(position.coords[0], abs=1e-6)
    west, south, east, north = run.basin.bounds
    part = box(west + 12 * cell, south, west + 48 * cell, north)
    terrain = layer_in(target, [segmentize(part, cell)], crs)
    assert datasets["dem"]["bounds_in_verification_crs"] == pytest.approx(list(terrain.total_bounds), abs=0.01)

    # Three meters outside and inside of the south boundary of all areas
    references = run.files["reference"], save(tmp_path / "part.gpkg", [part], crs)
    for y, inside in ((run.crossing.y - 3, False), (run.crossing.y + 3, True)):
        save(run.files["gauge"], [Point(run.crossing.x, y)], crs)
        for run.files["reference"] in references:
            flags = [flag for case in audit(run).values() for name, flag in case.items() if name.startswith("inside_")]
            assert flags == [inside] * 6

    run = write_run(tmp_path / "derived", crs, cell, place, vector_crs=target)
    outlet = HmsWatershedVerification.derive_taudem_boundary_outlet(
        run.files["net"], taudem_watershed_raster_path=run.files["w"], seed_outlet_path=run.files["gauge"]
    )["selection"]["selected_outlet"]
    assert (outlet["x"], outlet["y"]) == pytest.approx(run.crossing.coords[0], abs=0.01)
    assert outlet["distance_to_seed_m"] == pytest.approx(
        ground_length(LineString([run.gauge, run.crossing]), crs), abs=0.01
    )


@pytest.mark.parametrize("crs, cell, place", NAD27.values(), ids=NAD27)
@pytest.mark.parametrize("zone", ["326", "269"], ids=["to-wgs84", "to-nad83"])
def test_handoff_layers_fit_together(tmp_path, crs, cell, place, zone):
    """The grid is in NAD27, net.shp and the outlet are in WGS 84 / UTM or NAD83 / UTM."""
    run = write_run(tmp_path, crs, cell, place, vector_crs=crs.replace("267", zone))
    spec = HmsBasinBuilder.build_taudem_hms_spec(run.root, outlet_mode="snapped")
    assert (spec["sink"]["x"], spec["sink"]["y"]) == pytest.approx(run.snapped.coords[0], abs=0.01)
    for reach, line in zip(spec["reaches"], run.reaches):
        assert np.ravel(reach["geometry"]["coordinates"]) == pytest.approx(np.ravel(line.coords), abs=0.01)

    paths = HmsBasinBuilder.export_taudem_hms_spec(spec, tmp_path / "package")
    for name in ("subbasins", "reaches", "junctions"):
        expected = layer_in("EPSG:4326", [shape(record["geometry"]) for record in spec[name]], crs)
        found = gpd.read_file(paths[f"{name}_geojson"]).geometry
        assert hausdorff_distance(found.to_numpy(), expected.to_numpy()).max() < 1e-8, name

    centers = layer_in("EPSG:4326", [shape(record["geometry"]).centroid for record in spec["subbasins"]], crs)
    basin = HmsBasinBuilder.write_basin_scaffold(spec, tmp_path / "a.basin", "a")
    table = gpd.read_file(HmsBasinBuilder.write_sqlite_geometry(spec, tmp_path / "a.sqlite"), layer="subbasin2d")
    for longitudes, latitudes in (
        (written(basin, "Longitude Degrees"), written(basin, "Latitude Degrees")),
        (table["longitude"], table["latitude"]),
    ):
        assert list(longitudes) == pytest.approx(list(centers.x), abs=1e-8)
        assert list(latitudes) == pytest.approx(list(centers.y), abs=1e-8)


def test_area_that_no_operation_covers_is_refused(tmp_path):
    """No operation from NAD27 is for all of 35 to 53 degrees north."""
    spec = small_spec("EPSG:26717", 500000.0, 3900000.0, 1000000.0)
    with pytest.raises(ValueError, match="No datum operation from NAD27 / UTM zone 17N to WGS 84 covers"):
        HmsBasinBuilder.export_taudem_hms_spec(spec, tmp_path / "new")
    assert not (tmp_path / "new").exists()


def test_operations_that_agree_are_accepted(tmp_path):
    """From NAD83(2011) to NAD83, PROJ has one operation for the coast and one for the rest. Both move nothing."""
    square = box(600000, 3340000, 610000, 3360000)
    metrics = HmsWatershedVerification.verify_boundary(
        save(tmp_path / "reference.gpkg", [square], "EPSG:26915"),
        taudem_boundary_path=save(tmp_path / "basin.gpkg", [square], "EPSG:6344"),
    )["metrics"]
    assert metrics["taudem_basin_area_m2"] == pytest.approx(ground_area(square, "EPSG:26915"), rel=1e-6)
    assert metrics["polygon_overlap"]["intersection_over_union"] == 1.0


# --- Basin files ------------------------------------------------------------------------------------


def written(basin_path, field):
    lines = [line.strip() for line in basin_path.read_text(encoding="utf-8").splitlines()]
    return [float(line.split(":")[1]) for line in lines if line.startswith(f"{field}:")]


@pytest.mark.parametrize("unit_system, unit", [("English", 1609.344**2), ("SI", 1e6)])
@pytest.mark.parametrize("name", ["utm", "state-plane-us-survey-feet", "compound", "no-code"])
def test_basin_file_has_the_size_of_the_grid(tmp_path, name, unit_system, unit):
    """net.shp and the outlet are in UTM meters, whatever the grid is in. A subbasin has 900 or 1,800 cells."""
    crs, cell, place = CRSS[name]
    run = write_run(tmp_path, crs, cell, place, vector_crs=UTM)
    cell_m = cell if name == "utm" else cell * 1200 / 3937
    spec = HmsBasinBuilder.build_taudem_hms_spec(run.root, outlet_mode="snapped", unit_system=unit_system)
    path = HmsBasinBuilder.write_basin_scaffold(spec, tmp_path / "a.basin", "a")
    miles = [math.hypot(15, 20) * cell_m / 1609.344, 40 * cell_m / 1609.344]

    assert written(path, "Area") == pytest.approx([cells * cell_m**2 / unit for cells in (900, 1800, 900)], abs=1e-6)
    assert written(path, "Lag") == pytest.approx(
        [cells * cell_m**2 / 1609.344**2 * 30 for cells in (900, 1800, 900)], abs=0.001
    )
    assert [reach["length_mi"] for reach in spec["reaches"]] == pytest.approx([miles[0], miles[1], miles[0]])
    assert written(path, "Muskingum K") == pytest.approx([max(1, 2 * mile) for mile in (*miles, miles[0])], abs=0.001)
    assert (spec["sink"]["x"], spec["sink"]["y"]) == pytest.approx(run.snapped.coords[0], abs=0.01)
    assert [len(reach["geometry"]["coordinates"]) for reach in spec["reaches"]] == [2, 2, 2]


def test_grid_is_not_read_in_another_unit(tmp_path):
    """The coordinates are meters in UTM, but the grid says feet."""
    run = write_run(tmp_path, UTM, 30.0, SEATTLE)
    with rasterio.open(run.files["w"], "r+") as grid:
        grid.crs = LOCAL_FEET
    with pytest.raises(ValueError, match="w.tif is in US survey foot. NAD83 / UTM zone 10N is in metre"):
        HmsBasinBuilder.build_taudem_hms_spec(run.root, outlet_mode="snapped")


def test_longitude_latitude_grid_is_refused(tmp_path):
    run = write_run(tmp_path, "EPSG:4326", 0.0003, SEATTLE, vector_crs=UTM)
    with pytest.raises(ValueError, match="requires a projected CRS"):
        HmsBasinBuilder.build_taudem_hms_spec(run.root, outlet_mode="snapped")


@pytest.fixture(scope="module")
def built_spec(tmp_path_factory):
    run = write_run(tmp_path_factory.mktemp("run"), STATE_PLANE, 100.0, SEATTLE)
    return HmsBasinBuilder.build_taudem_hms_spec(run.root)


TEMPLATE = Path(__file__).parent / "projects/2014.08_HMS/A1000000_upgrade_411"
WRITERS = {
    "package": HmsBasinBuilder.export_taudem_hms_spec,
    "a.basin": lambda spec, path: HmsBasinBuilder.write_basin_scaffold(spec, path, "a"),
    "a.sqlite": HmsBasinBuilder.write_sqlite_geometry,
    "project": lambda spec, path: HmsBasinBuilder.bootstrap_taudem_project(
        spec, TEMPLATE, path, "Basin", "Met", "Control", "Run"
    ),
}


def content(path):
    files = [path] if path.is_file() else sorted(path.rglob("*"))
    return {file: file.read_bytes() for file in files if file.is_file()}


@pytest.mark.parametrize("area", [math.nan, math.inf, 0.0, -1.0])
@pytest.mark.parametrize("key, unit_system", [("area_sqmi", "English"), ("area_sqkm", "SI")])
@pytest.mark.parametrize("name", WRITERS)
def test_impossible_area_is_refused_before_anything_is_made(tmp_path, built_spec, name, key, unit_system, area):
    spec = copy.deepcopy(built_spec)
    spec["unit_system"] = unit_system
    spec["subbasins"][-1][key] = area
    with pytest.raises(ValueError, match=f"{key} of SB_3 must be finite and positive"):
        WRITERS[name](spec, tmp_path / "new" / name)
    assert not (tmp_path / "new").exists()


@pytest.mark.parametrize("crs", [None, "no such CRS"])
@pytest.mark.parametrize("name", WRITERS)
def test_unusable_crs_is_refused_before_anything_is_made(tmp_path, built_spec, name, crs):
    spec = copy.deepcopy(built_spec)
    spec["crs"] = {"native": crs, "epsg": None}
    with pytest.raises(ValueError, match="CRS"):
        WRITERS[name](spec, tmp_path / "new" / name)
    assert not (tmp_path / "new").exists()


@pytest.mark.parametrize("name", ["package", "a.basin", "a.sqlite"])
def test_refused_data_leave_the_earlier_files(tmp_path, built_spec, name):
    path = tmp_path / name
    WRITERS[name](built_spec, path)
    earlier = content(path)
    assert earlier

    spec = copy.deepcopy(built_spec)
    spec["subbasins"][0]["name"] = "NEW"
    spec["subbasins"][-1]["area_sqmi"] = math.nan
    with pytest.raises(ValueError):
        WRITERS[name](spec, path)
    assert content(path) == earlier


def test_project_can_be_made_after_a_refusal(tmp_path, built_spec):
    spec = copy.deepcopy(built_spec)
    area = spec["subbasins"][-1]["area_sqmi"]
    spec["subbasins"][-1]["area_sqmi"] = -area
    with pytest.raises(ValueError):
        WRITERS["project"](spec, tmp_path / "project")
    spec["subbasins"][-1]["area_sqmi"] = area
    paths = WRITERS["project"](spec, tmp_path / "project")

    assert written(paths["basin"], "Area") == [0.322832, 0.645664, 0.322832]
    assert all(path.exists() for path in paths.values())


# --- Positions in handoff packages and derived outlets ------------------------------------------------


def small_spec(crs, x, y, size):
    def record(name, geometry):
        return {"name": name, "geometry": mapping(geometry)}

    return {
        "crs": {"native": crs, "epsg": None},
        "subbasins": [record("S", box(x - size, y, x + size, y + 2 * size))],
        "reaches": [record("R", LineString([(x + size, y + size), (x, y)]))],
        "junctions": [record("J", Point(x + size, y + size))],
        "sink": record("K", Point(x, y)),
    }


def exported(spec, folder):
    """Write a package. Return the longitudes/latitudes of its layers as a GIS program reads them."""
    paths = HmsBasinBuilder.export_taudem_hms_spec(spec, folder)
    layers = {name: gpd.read_file(paths[f"{name}_geojson"]) for name in ("subbasins", "reaches", "junctions", "sink")}
    return {name: list(zip(*to_lonlat(layer.geometry.iloc[0], layer.crs))) for name, layer in layers.items()}


@pytest.mark.parametrize("crs, cell, place", CRSS.values(), ids=CRSS)
def test_package_opens_at_its_position(tmp_path, crs, cell, place):
    x, y = converter("EPSG:4326", crs)(*place)
    spec = small_spec(crs, x, y, 10 * cell)
    layers = exported(spec, tmp_path / "package")

    for name in ("subbasins", "reaches", "junctions"):
        expected = list(zip(*to_lonlat(shape(spec[name][0]["geometry"]), crs)))
        assert len(layers[name]) == len(expected)
        assert max(map(meters_between, layers[name], expected)) < 0.001, name
    assert meters_between(layers["sink"][0], place) < 0.001


@pytest.mark.parametrize("crs", BOUND.values(), ids=BOUND)
def test_package_keeps_a_datum_shift(tmp_path, crs):
    """Without the shift the outlet is 372 m away."""
    assert any(part.is_bound for part in (CRS(crs), *CRS(crs).sub_crs_list))
    layers = exported(small_spec(crs, 500000.0, 4500000.0, 100.0), tmp_path / "package")

    to_grs80 = converter("EPSG:26915", "EPSG:4269")
    outlet, junction = (shift_datum(*to_grs80(*xy)) for xy in ((5e5, 4.5e6), (500100.0, 4500100.0)))
    assert outlet == pytest.approx((-92.99894298778005, 40.65410851712456), abs=1e-9)
    assert meters_between(layers["sink"][0], outlet) < 0.001
    assert meters_between(layers["junctions"][0], junction) < 0.001
    assert meters_between(layers["reaches"][0], junction) < 0.001
    assert min(meters_between(corner, outlet) for corner in layers["subbasins"]) == pytest.approx(100.0, abs=0.1)


@pytest.mark.parametrize("longitude", [180.0, 179.8])
def test_package_across_the_date_line_is_refused(tmp_path, longitude):
    """In WGS 84, its shapes would go around the earth. Fiji Map Grid has no gap there."""
    crs = "EPSG:3460"
    run = write_run(tmp_path, crs, 30.0, (longitude - 0.0085, -16.8))
    spec = HmsBasinBuilder.build_taudem_hms_spec(run.root, outlet_mode="snapped")
    if longitude == 180.0:
        with pytest.raises(ValueError, match="crosses the date line"):
            HmsBasinBuilder.export_taudem_hms_spec(spec, tmp_path / "package")
        assert not (tmp_path / "package").exists()
        return
    layers = exported(spec, tmp_path / "package")
    for name in ("subbasins", "reaches", "junctions"):
        expected = list(zip(*to_lonlat(shape(spec[name][0]["geometry"]), crs)))
        assert max(map(meters_between, layers[name], expected)) < 0.001, name


def test_package_on_both_sides_of_the_date_line_is_written(tmp_path):
    """Neither a line nor a part of the subbasin crosses it."""
    to_grid = converter("EPSG:4326", "EPSG:3460")
    spec, other = (small_spec("EPSG:3460", *to_grid(lon, -16.8), 100.0) for lon in (179.99, -179.99))
    parts = [shape(half["subbasins"][0]["geometry"]) for half in (spec, other)]
    spec["subbasins"][0]["geometry"] = mapping(MultiPolygon(parts))
    spec["reaches"] += other["reaches"]
    paths = HmsBasinBuilder.export_taudem_hms_spec(spec, tmp_path / "package")

    for shapes_there in (
        gpd.read_file(paths["subbasins_geojson"]).geometry[0].geoms,
        gpd.read_file(paths["reaches_geojson"]).geometry,
    ):
        assert [round(part.centroid.x, 2) for part in shapes_there] == [179.99, -179.99]


@pytest.mark.parametrize("name", ["utm", "state-plane-us-survey-feet", "no-code"])
def test_package_is_written_in_longitude_latitude(tmp_path, name):
    crs, cell, place = CRSS[name]
    x, y = converter("EPSG:4326", crs)(*place)
    paths = HmsBasinBuilder.export_taudem_hms_spec(small_spec(crs, x, y, 10 * cell), tmp_path / "package")

    sink = json.loads(paths["sink_geojson"].read_text(encoding="utf-8"))
    assert sink["features"][0]["geometry"]["coordinates"] == pytest.approx(place, abs=1e-8)


INF, NAN = float("inf"), float("nan")


@pytest.mark.parametrize(
    "crs, start",
    [
        (None, (500000.0, 4500000.0)),
        ("no such CRS", (500000.0, 4500000.0)),
        (LOCAL_FEET, (500000.0, 4500000.0)),
        (UTM, (INF, 4500000.0)),
        (UTM, (500000.0, NAN)),
        (UTM, (1e9, 4500000.0)),
        ("EPSG:4326", (500000.0, 4500000.0)),
    ],
    ids=["missing", "unreadable", "local", "infinite", "nan", "too-far", "no-degrees"],
)
def test_position_that_is_not_known_is_refused(tmp_path, crs, start):
    folder = tmp_path / "package"
    HmsBasinBuilder.export_taudem_hms_spec(small_spec(UTM, 500000.0, 4500000.0, 100.0), folder)
    earlier = content(folder)

    spec = small_spec(crs, -122.0, 47.0, 0.1) if crs == "EPSG:4326" else small_spec(crs, 500000.0, 4500000.0, 100.0)
    reach = spec["reaches"][0]["geometry"]
    reach["coordinates"] = [start, reach["coordinates"][1]]
    for target in (folder, tmp_path / "new"):
        with pytest.raises(ValueError, match="CRS|not positions in WGS 84"):
            HmsBasinBuilder.export_taudem_hms_spec(spec, target)
    assert content(folder) == earlier
    assert not (tmp_path / "new").exists()


@pytest.mark.parametrize("y", [INF, -INF, NAN])
def test_outlet_without_a_position_is_refused(tmp_path, y):
    """Some versions of Shapely turn such a point into an empty one, which has no coordinates to check."""
    spec = small_spec(UTM, 500000.0, 4500000.0, 100.0)
    spec["sink"]["geometry"]["coordinates"] = (500000.0, y)
    with pytest.raises(ValueError, match="not positions in WGS 84"):
        HmsBasinBuilder.export_taudem_hms_spec(spec, tmp_path / "new")
    assert not (tmp_path / "new").exists()


@pytest.mark.parametrize("suffix", [".geojson", ".gpkg", ".shp"])
@pytest.mark.parametrize("crs, cell, place", PROJECTED.values(), ids=PROJECTED)
def test_derived_outlet_opens_at_its_position(tmp_path, suffix, crs, cell, place):
    run = write_run(tmp_path, crs, cell, place)
    path = tmp_path / f"derived{suffix}"
    HmsWatershedVerification.derive_boundary_outlet(run.files["reference"], run.files["net"], output_path=path)

    derived = gpd.read_file(path)
    found = zip(*to_lonlat(derived.geometry.iloc[0], derived.crs))
    expected = zip(*to_lonlat(run.crossing, crs))
    assert meters_between(*found, *expected) < 0.01


@pytest.mark.parametrize("suffix", [".geojson", ".gpkg", ".shp"])
@pytest.mark.parametrize("crs", BOUND.values(), ids=BOUND)
def test_vector_file_keeps_a_datum_shift(tmp_path, suffix, crs):
    path = tmp_path / f"point{suffix}"
    write_vector(path, gpd.GeoDataFrame({"id": [1]}, geometry=[Point(500000, 4500000)], crs=crs))

    layer = gpd.read_file(path)
    found = zip(*to_lonlat(layer.geometry.iloc[0], layer.crs))
    assert meters_between(*found, (-92.99894298778005, 40.65410851712456)) < 0.001


@pytest.mark.parametrize("suffix", [".geojson", ".gpkg", ".shp"])
@pytest.mark.parametrize("name", ORDINARY)
def test_vector_file_keeps_an_ordinary_crs(tmp_path, suffix, name):
    crs, _, place = ORDINARY[name]
    point = Point(converter("EPSG:4326", crs)(*place))
    path = tmp_path / f"point{suffix}"
    write_vector(path, gpd.GeoDataFrame({"id": [1]}, geometry=[point], crs=crs))

    layer = gpd.read_file(path)
    assert layer.crs.to_epsg() == CRS(crs).to_epsg()
    assert layer.geometry.iloc[0].distance(point) < 1e-6


def test_geojson_of_a_local_crs_is_refused(tmp_path):
    path = tmp_path / "point.geojson"
    write_vector(path, gpd.GeoDataFrame({"id": [1]}, geometry=[Point(-122, 47)], crs="EPSG:4326"))
    earlier = path.read_bytes()
    with pytest.raises(ValueError, match="Site grid"):
        write_vector(path, gpd.GeoDataFrame({"id": [1]}, geometry=[Point(10, 20)], crs=LOCAL_FEET))
    assert path.read_bytes() == earlier
