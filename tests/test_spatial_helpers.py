"""Tests for shared private GIS helpers."""

import math
from types import SimpleNamespace

import pytest

pytest.importorskip("geopandas")
pytest.importorskip("pyproj")
pytest.importorskip("shapely")

import geopandas as gpd
from pyproj import CRS, Transformer
from pyproj.transformer import TransformerGroup
from shapely.geometry import LineString, Point, Polygon

from hms_commander._spatial import attach_crs, on_ground, reproject, resolve_crs, single_geometry, write_json

pytestmark = pytest.mark.requires_gis


def test_resolve_crs_uses_fallback_when_primary_missing():
    crs = resolve_crs(None, fallback_crs="EPSG:4326")

    assert crs.to_epsg() == 4326


@pytest.mark.parametrize(
    "crs",
    [
        "EPSG:26915+5703",
        "+proj=aea +lat_1=47 +lat_2=48.5 +lat_0=47 +lon_0=-121 +datum=NAD83 +units=us-ft +no_defs",
        "+proj=utm +zone=15 +datum=NAD83 +towgs84=100,200,300 +units=m +no_defs",
    ],
    ids=["compound", "custom", "bound"],
)
def test_resolve_crs_keeps_a_crs_without_epsg_code(crs):
    assert resolve_crs(crs, fallback_crs="EPSG:5070") == CRS(crs)


def test_resolve_crs_uses_fallback_for_a_local_crs():
    local = 'LOCAL_CS["NAD83 / Conus Albers",UNIT["metre",1],AXIS["Easting",EAST],AXIS["Northing",NORTH]]'

    assert resolve_crs(local, fallback_crs="EPSG:5070").to_epsg() == 5070


@pytest.mark.parametrize("unit, accepted", [('"foot",0.3048', True), ('"unknown",0', True), ('"metre",1', False)])
def test_attach_crs_does_not_change_the_unit(unit, accepted):
    local = f'LOCAL_CS["Site grid",UNIT[{unit}],AXIS["X",EAST],AXIS["Y",NORTH]]'
    layer = gpd.GeoDataFrame(geometry=[Point(1270000, 220000)], crs=local)
    if accepted:
        assert attach_crs(layer, CRS("EPSG:2285"), "w.tif").crs == "EPSG:2285"
        return
    with pytest.raises(ValueError, match="w.tif is in metre. NAD83 / Washington North .* is in US survey foot"):
        attach_crs(layer, CRS("EPSG:2285"), "w.tif")


@pytest.mark.parametrize(
    "crs, geographic, x, y, size",
    [
        ("+proj=ob_tran +o_proj=longlat +o_lon_p=0 +o_lat_p=39.25 +lon_0=18 +datum=WGS84", "EPSG:4326", 0, 0, 0.1),
        ("EPSG:27572", "EPSG:4275", 600000, 2200000, 10000),
    ],
    ids=["rotated-pole", "paris-and-grads"],
)
def test_on_ground_measures_in_unusual_crss(crs, geographic, x, y, size):
    line = LineString([(x, y), (x + size, y + size)])
    corners = Transformer.from_crs(crs, geographic, always_xy=True).transform(*line.segmentize(size / 1000).xy)

    expected = CRS(geographic).get_geod().line_length(*corners)
    assert on_ground([line], crs).length.sum() == pytest.approx(expected, rel=1e-5)


@pytest.mark.parametrize("scale", [1200 / 3937, 1.0], ids=["to-feet", "to-meters"])
def test_heights_change_their_unit_between_two_datums(scale):
    """From NAD27 to NAD83, the way is by WGS 84."""
    target = "EPSG:2285+6360" if scale < 1 else "EPSG:26910+5703"
    line = LineString([(550000, 5270000, 100), (550100, 5270000, 200)])
    layer = gpd.GeoDataFrame(geometry=[line], crs="EPSG:26710+5703")
    heights = [height for _, _, height in reproject(layer, target).geometry[0].coords]
    assert heights[:: len(heights) - 1] == pytest.approx([100 / scale, 200 / scale], abs=1e-6)


def test_on_ground_ignores_missing_heights():
    line = LineString([(500000, 4430000, math.nan), (500100, 4430000, math.nan)])
    assert on_ground([line], "EPSG:26910").length.sum() == pytest.approx(100.04, abs=0.001)


@pytest.mark.parametrize("scale, used", [(1e-5, True), (math.inf, False)], ids=["complete", "with-gaps"])
def test_most_accurate_datum_operation_for_all_points_is_used(monkeypatch, scale, used):
    """PROJ returns infinity where an installed grid of datum shifts has no data."""
    line = LineString([(306000, 4430000, 5), (308000, 4430000, 7)])
    layer = gpd.GeoDataFrame(geometry=[line, None], crs="EPSG:26716")
    before, missing = reproject(layer, "EPSG:4326").geometry
    assert missing is None
    assert [before.coords[0][2], before.coords[-1][2]] == [5, 7]

    grid = SimpleNamespace(
        accuracy=0.1,
        area_of_use=CRS("EPSG:4326").area_of_use,
        transform=lambda x, y, *heights: (x * scale, y * scale, *heights),
    )
    operations = TransformerGroup("EPSG:26716", "EPSG:4326", always_xy=True).transformers
    group = SimpleNamespace(transformers=[*operations, grid])
    monkeypatch.setattr("pyproj.transformer.TransformerGroup", lambda *_, **__: group)
    after = reproject(layer, "EPSG:4326").geometry[0]
    assert after.coords[0] == pytest.approx((3.06, 44.3, 5) if used else before.coords[0], abs=1e-12)


def test_single_geometry_dissolves_non_empty_geometries():
    gdf = gpd.GeoDataFrame(
        {"id": [1, 2]},
        geometry=[
            Polygon([(0, 0), (1, 0), (1, 1), (0, 1)]),
            Polygon([(1, 0), (2, 0), (2, 1), (1, 1)]),
        ],
        crs="EPSG:4326",
    )

    geometry = single_geometry(gdf)

    assert geometry.area == pytest.approx(2.0)


def test_write_json_returns_artifact_metadata(tmp_path):
    path = tmp_path / "nested" / "artifact.json"

    result = write_json(path, {"path": path})

    assert result["status"] == "created"
    assert result["bytes"] > 0
    assert path.exists()
