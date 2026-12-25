"""River lengths (``length_2d_ft``) in the GeoJSON that HmsGeo writes from a .map file."""

from __future__ import annotations

import json
import logging
import re
import sys
from pathlib import Path

import numpy as np
import pytest

pytest.importorskip("pyproj")

from pyproj import CRS, Geod, Transformer  # noqa: E402

from hms_commander import HmsGeo  # noqa: E402

pytestmark = pytest.mark.requires_gis

TESTS = Path(__file__).parent
HOUSTON = TESTS / "projects" / "2014.08_HMS" / "A1000000_baseline_33"


def river(*xy):
    return {"coordinates": [list(point) for point in xy], "segment_type": "open"}


def write(path, crs, *rivers):
    """Write rivers and return the properties of each feature in the file."""
    HmsGeo.create_geojson_rivers(list(rivers), path, crs)
    features = json.loads(path.read_text())["features"]
    assert len(features) == len(rivers)
    return [feature["properties"] for feature in features]


def length_ft(properties):
    """Return a length that is known: a number without a note."""
    assert "length_2d_ft_note" not in properties
    return properties["length_2d_ft"]


# ---------------------------------------------------------------------------------------------
# Models in feet: the map length, as before. These pass without the fix too.
# ---------------------------------------------------------------------------------------------
def test_model_in_feet_keeps_its_map_lengths(tmp_path):
    rivers = HmsGeo.parse_map_file(HOUSTON / "A100-MAP.map")["rivers"]
    outputs = HmsGeo.extract_all_gis(
        HOUSTON / "A100_1PCT.basin",
        map_path=HOUSTON / "A100-MAP.map",
        output_dir=tmp_path,
        crs_epsg="EPSG:2278",
    )

    collection = json.loads(outputs["rivers"].read_text())
    assert collection["crs"]["properties"]["name"] == "EPSG:2278"
    assert len(collection["features"]) == len(rivers) == 614
    for feature, expected in zip(collection["features"], rivers):
        steps = np.diff(np.array(expected["coordinates"]), axis=0)
        assert feature["geometry"]["coordinates"] == expected["coordinates"]
        assert length_ft(feature["properties"]) == pytest.approx(
            np.hypot(*steps.T).sum(), abs=0.0051
        )


@pytest.mark.parametrize(
    "crs",
    [
        "EPSG:2285",
        "EPSG:2223",
        "EPSG:2285+5703",
        'LOCAL_CS["Site grid",UNIT["US survey foot",0.304800609601219],'
        'AXIS["Easting",EAST],AXIS["Northing",NORTH]]',
    ],
    ids=["survey", "international", "with-heights-in-meters", "site-grid"],
)
def test_every_crs_in_feet_keeps_the_map_length(tmp_path, crs):
    line = river((1200000, 200000), (1200300, 200400))
    assert length_ft(write(tmp_path / "rivers.geojson", crs, line)[0]) == 500.0


@pytest.mark.parametrize("crs", ["EPSG:2278", "EPSG:26915"])
def test_river_without_a_line_has_length_zero(tmp_path, crs):
    path = tmp_path / "rivers.geojson"
    assert length_ft(write(path, crs, river((500000, 3300000)))[0]) == 0.0
    assert write(path, crs) == []


# ---------------------------------------------------------------------------------------------
# Every other CRS: feet on the ground
# ---------------------------------------------------------------------------------------------
def test_meters_become_feet(tmp_path):
    """304.8 m on the central meridian of a UTM zone, where the map is 0.9996 of the ground."""
    line = river((500000, 5200000), (500000, 5200304.8))
    (properties,) = write(tmp_path / "rivers.geojson", "EPSG:26910", line)
    assert length_ft(properties) == pytest.approx(1000.0 / 0.9996, abs=0.02)


@pytest.mark.parametrize(
    "span, feet", [(0.00100, 364.73), (0.00499, 1820.02), (0.00501, 1827.32)]
)
def test_short_rivers_in_degrees_are_not_rounded_away(tmp_path, span, feet):
    """Northward lines at 47 N; lengths from GeographicLib, summed in 100 pieces."""
    line = river((-122.0, 47.0), (-122.0, 47.0 + span))
    assert length_ft(
        write(tmp_path / "rivers.geojson", "EPSG:4326", line)[0]
    ) == pytest.approx(feet, abs=0.01)


@pytest.mark.parametrize(
    "crs",
    [
        "EPSG:26915",
        "EPSG:32140",
        "EPSG:26915+5703",
        "EPSG:5070",
        "EPSG:3857",
        "EPSG:4326",
    ],
    ids=[
        "utm",
        "state-plane-meters",
        "compound",
        "conus-albers",
        "web-mercator",
        "lonlat",
    ],
)
def test_length_is_the_same_in_every_crs(tmp_path, crs):
    t = np.linspace(0.0, 1.0, 60)
    lon, lat = -95.4 + 0.05 * t + 0.01 * np.sin(9 * t), 29.8 - 0.04 * t
    xy = np.column_stack(
        Transformer.from_crs("EPSG:4326", crs, always_xy=True).transform(lon, lat)
    ).tolist()

    path = tmp_path / "rivers.geojson"
    (properties,) = write(path, crs, river(*xy))

    truth = Geod(ellps="WGS84").line_length(lon, lat) / 0.3048
    assert length_ft(properties) == pytest.approx(truth, rel=1e-5)
    collection = json.loads(path.read_text())
    assert collection["features"][0]["geometry"]["coordinates"] == xy
    assert collection["crs"]["properties"]["name"] == crs


# ---------------------------------------------------------------------------------------------
# Lengths that cannot be determined: null with the reason, for that river only
# ---------------------------------------------------------------------------------------------
def assert_unknown(properties, reason, caplog):
    assert properties["length_2d_ft"] is None
    assert reason in properties["length_2d_ft_note"]
    assert properties["length_2d_ft_note"] in caplog.text


@pytest.mark.parametrize(
    "crs, bad, reason",
    [
        ("EPSG:4326", [(0, 0), (10, 91)], "outside the area of EPSG:4326"),
        ("EPSG:4326", [(3162840, 13787491), (3162875, 13787471)], "outside the area"),
        ("EPSG:4326", [(0, 0), (float("nan"), 1)], "not a finite number"),
        ("EPSG:4326", [(179.9, 52), (-179.9, 52)], "may cross 180 degrees"),
        ("EPSG:2285", [(0, 0), (float("inf"), 1)], "not a finite number"),
    ],
    ids=["no-latitude", "feet-as-degrees", "nan", "across-180", "infinite-feet"],
)
def test_a_river_that_cannot_be_measured_leaves_the_others_alone(
    tmp_path, caplog, crs, bad, reason
):
    good = river((-122, 47), (-122, 47.02))
    if crs == "EPSG:2285":
        good, expected = river((1200000, 200000), (1200300, 200400)), 500.0
    else:
        expected = Geod(ellps="WGS84").line_length([-122, -122], [47, 47.02]) / 0.3048
    with caplog.at_level(logging.WARNING):
        first, second, third = write(
            tmp_path / "r.geojson", crs, good, river(*bad), good
        )
    assert length_ft(first) == length_ft(third) == pytest.approx(expected, abs=0.01)
    assert_unknown(second, reason, caplog)
    assert "null for 1 of 3 rivers" in caplog.text


def test_a_river_across_180_degrees_is_measured_if_its_longitudes_continue(tmp_path):
    path = tmp_path / "rivers.geojson"
    line = river((179.9, 52), (180.1, 52))
    assert length_ft(write(path, "EPSG:4326", line)[0]) * 0.3048 == pytest.approx(
        13735.6, abs=0.1
    )
    utm = river(
        (294000, 5765000), (280000, 5765000)
    )  # UTM zone 1 begins at 180 degrees
    assert length_ft(write(path, "EPSG:32601", utm)[0]) * 0.3048 == pytest.approx(
        14000, rel=2e-3
    )


@pytest.mark.parametrize(
    "crs, reason",
    [
        ("no such CRS", "pyproj does not know the CRS no such CRS"),
        ("EPSG:5703", "does not state where on the earth"),
        (
            'LOCAL_CS["PCS Name = NAD83 / UTM zone 15N",UNIT["metre",1]]',
            "does not state where",
        ),
    ],
    ids=["unknown", "heights-only", "local-meters"],
)
def test_length_is_unknown_in_a_crs_that_does_not_give_it(
    tmp_path, caplog, crs, reason
):
    line = river((500000, 3300000), (503000, 3304000))
    with caplog.at_level(logging.WARNING):
        (properties,) = write(tmp_path / "rivers.geojson", crs, line)
    assert_unknown(properties, reason, caplog)


@pytest.mark.parametrize("crs", ["EPSG:2278", "EPSG:26915"])
def test_length_is_unknown_without_pyproj(tmp_path, monkeypatch, caplog, crs):
    """Map units must not be written under a name that says feet."""
    monkeypatch.setitem(sys.modules, "pyproj", None)  # importing it raises ImportError
    line = river((500000, 3300000), (503000, 3304000))
    path = tmp_path / "rivers.geojson"
    with caplog.at_level(logging.WARNING):
        (properties,) = write(path, crs, line)
    assert_unknown(properties, "pip install hms-commander[gis]", caplog)
    assert (
        json.loads(path.read_text())["features"][0]["geometry"]["coordinates"]
        == line["coordinates"]
    )


# ---------------------------------------------------------------------------------------------
# The guides
# ---------------------------------------------------------------------------------------------
@pytest.mark.parametrize(
    "page", ["user_guide/geospatial.md", "data_formats/geo_files.md"]
)
def test_guides_use_methods_that_exist_and_state_the_crs(page):
    text = (TESTS.parent / "docs" / page).read_text(encoding="utf-8")
    calls = re.findall(r"HmsGeo\.(\w+)\(([^()]*)\)", text)
    assert len(calls) > 5
    for name, arguments in calls:
        assert hasattr(HmsGeo, name), name
        if arguments and name.startswith(("create_geojson", "extract_all")):
            assert "crs_epsg=" in arguments, name


def test_guide_names_the_texas_zones_correctly():
    text = (TESTS.parent / "docs" / "user_guide" / "geospatial.md").read_text(
        encoding="utf-8"
    )
    zones = re.findall(r'"(EPSG:[0-9]+)": "(NAD83 / Texas[^"]+)"', text)
    assert len(zones) == 2
    for code, name in zones:
        assert CRS.from_user_input(code).name == name
