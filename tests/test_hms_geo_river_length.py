"""River lengths (``length_2d_ft``) in the GeoJSON that HmsGeo writes from a .map file."""

from __future__ import annotations

import json
import logging
import os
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


def read_strictly(path):
    """Read JSON as other programs do: Python's own reader also takes NaN and Infinity."""

    def refuse(token):
        raise ValueError(f"{token} is not JSON")

    return json.loads(path.read_text(), parse_constant=refuse)


def write_features(path, crs, *rivers):
    """Write rivers and return the features in the file."""
    HmsGeo.create_geojson_rivers(list(rivers), path, crs)
    features = read_strictly(path)["features"]
    assert [feature["properties"]["id"] for feature in features] == [
        *range(len(rivers))
    ]
    return features


def write(path, crs, *rivers):
    """Write rivers and return the properties of each feature in the file."""
    return [feature["properties"] for feature in write_features(path, crs, *rivers)]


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


@pytest.mark.parametrize("crs", ["EPSG:2278", "EPSG:26915", "EPSG:4326"])
def test_line_between_two_equal_points_has_length_zero(tmp_path, crs):
    path = tmp_path / "rivers.geojson"
    line = river((94, 42), (94, 42))
    (feature,) = write_features(path, crs, line)
    assert feature["geometry"]["coordinates"] == line["coordinates"]
    assert length_ft(feature["properties"]) == 0.0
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
def neighbor(crs):
    """Return a river that can be measured in this CRS, and its length in feet."""
    if crs == "EPSG:4326":
        length = Geod(ellps="WGS84").line_length([-122, -122], [47, 47.02])
        return river((-122, 47), (-122, 47.02)), length / 0.3048
    if crs == "EPSG:3857":  # on the equator, the only place where this map is true
        return river((0, 0), (152.4, 0)), 500.0
    return river((1200000, 200000), (1200300, 200400)), 500.0


def assert_unknown(properties, reason, caplog):
    assert properties["length_2d_ft"] is None
    assert reason in properties["length_2d_ft_note"]
    assert properties["length_2d_ft_note"] in caplog.text


@pytest.mark.parametrize(
    "crs, bad, reason",
    [
        ("EPSG:4326", [(0, 0), (10, 91)], "point in EPSG:4326 cannot be transformed"),
        ("EPSG:4326", [(3162840, 13787491), (3162875, 13787471)], "finite position"),
        ("EPSG:4326", [(179.9, 52), (-179.9, 52)], "jumps by more than 180 degrees"),
        ("EPSG:3857", [(2.002e7, 6.8e6), (-2.002e7, 6.8e6)], "too much of the globe"),
        ("EPSG:2285", [(0, 0), (1e200, 1)], "too long"),
        ("EPSG:2285", [(-1e308, 0), (1e308, 0)], "too long"),
    ],
    ids=[
        "no-latitude",
        "feet-as-degrees",
        "across-180",
        "from-edge-to-edge-of-web-mercator",
        "too-long",
        "too-long-by-far",
    ],
)
def test_a_river_that_cannot_be_measured_leaves_the_others_alone(
    tmp_path, caplog, crs, bad, reason
):
    good, expected = neighbor(crs)
    path = tmp_path / "rivers.geojson"
    with caplog.at_level(logging.WARNING):
        first, second, third = write_features(path, crs, good, river(*bad), good)
    for feature in (first, third):
        assert length_ft(feature["properties"]) == pytest.approx(expected, abs=0.01)
    assert_unknown(second["properties"], reason, caplog)
    assert second["geometry"]["coordinates"] == [list(point) for point in bad]
    assert "null for 1 of 3 rivers" in caplog.text


@pytest.mark.parametrize("crs", ["EPSG:4326", "EPSG:2285"])
@pytest.mark.parametrize(
    "bad, reason",
    [
        ([], "fewer than two points"),
        ([[-93, 42]], "fewer than two points"),
        ([[1, 2], [3]], "not a list of x and y"),
        ([[1, 2], []], "not a list of x and y"),
        ([[1, 2], None], "not a list of x and y"),
        ([[1, 2], np.array([3.0, 4.0])], "not a list of x and y"),
        ([[1, 2], [3, "x"]], "of type str"),
        ([[1, 2], [3, "4"]], "of type str"),
        ([[1, 2], [None, 4]], "of type NoneType"),
        ([[1, 2], [3, True]], "of type bool"),
        ([[1, 2], [np.float32(3), 4]], "of type float32"),
        ([[0, 0], [1, float("nan")]], "not a finite number"),
        ([[0, 0], [float("inf"), 1]], "not a finite number"),
        ([[0, 0], [1, 10**400]], "not a finite number"),
        ([[1, 2, 0], [3, 2, float("inf")]], "not a finite number"),
        ([[1, 2, float("nan")], [3, 2, 0]], "not a finite number"),
        ([[1, 2, 0], [3, 2, "high"]], "of type str"),
    ],
    ids=[
        "no-points",
        "one-point",
        "no-y",
        "empty-point",
        "no-point",
        "array",
        "word",
        "number-as-text",
        "none",
        "truth-value",
        "number-json-cannot-hold",
        "nan",
        "infinite",
        "huge-integer",
        "infinite-height",
        "nan-height",
        "word-as-height",
    ],
)
def test_points_that_are_no_line_get_no_geometry_and_leave_the_others_alone(
    tmp_path, caplog, crs, bad, reason
):
    good, expected = neighbor(crs)
    path = tmp_path / "rivers.geojson"
    line = {"coordinates": bad, "segment_type": "open"}
    with caplog.at_level(logging.WARNING):
        first, second, third = write_features(path, crs, good, line, good)
    for feature in (first, third):
        assert length_ft(feature["properties"]) == pytest.approx(expected, abs=0.01)
        assert feature["geometry"]["coordinates"] == good["coordinates"]
    assert second["geometry"] is None
    assert second["properties"]["segment_type"] == "open"
    assert second["properties"]["num_vertices"] == len(bad)
    assert_unknown(second["properties"], reason, caplog)


def test_nan_in_a_map_file_spoils_one_river_only(tmp_path):
    line = "MapSegment: open\n-93,42\n-93,42.003\n"
    source = tmp_path / "model.map"
    source.write_text(f"MapGeo: RiverMap\n{line}MapSegment: open\n0,0\n1,nan\n{line}")
    path = tmp_path / "rivers.geojson"
    first, second, third = write_features(
        path, "EPSG:4326", *HmsGeo.parse_map_file(source)["rivers"]
    )
    assert length_ft(first["properties"]) == length_ft(third["properties"]) == 1093.24
    assert (second["geometry"], second["properties"]["length_2d_ft"]) == (None, None)


def test_data_that_json_cannot_hold_leave_the_file_of_an_earlier_run(tmp_path):
    path = tmp_path / "rivers.geojson"
    line = river((-93, 42), (-93, 42.003))
    write(path, "EPSG:4326", line)
    before = path.read_bytes()

    unknown_type = {**line, "segment_type": {"open"}}  # JSON has no sets
    with pytest.raises(TypeError, match="set"):
        HmsGeo.create_geojson_rivers([line, unknown_type], path, "EPSG:4326")
    assert path.read_bytes() == before


def test_the_export_touches_no_other_file(tmp_path):
    """Not even one whose name begins with the name of the file that it writes."""
    other = tmp_path / f"rivers.geojson.{os.getpid()}.tmp"
    other.write_bytes(b"not ours")
    path = tmp_path / "rivers.geojson"
    assert length_ft(write(path, "EPSG:2285", neighbor("EPSG:2285")[0])[0]) == 500.0
    assert other.read_bytes() == b"not ours"
    assert {file.name for file in tmp_path.iterdir()} == {path.name, other.name}


def test_the_export_takes_every_name_that_the_file_system_takes(tmp_path):
    path = tmp_path / ("r" * 240 + ".geojson")
    try:
        path.touch()
    except OSError:
        pytest.skip("this file system takes no name of 248 characters here")
    assert length_ft(write(path, "EPSG:2285", neighbor("EPSG:2285")[0])[0]) == 500.0


@pytest.mark.parametrize(
    "line",
    [
        [(179.9, 89.999999), (-179.9, 89.999999)],
        [(179.9, 89.9), (179.9, 89.99999), (-179.9, 89.99999)],
        [(0, 89.9), (179.9, 89.99999), (-179.9, 89.99999)],
        [(90.1, 0), (-90.1, 0)],
        [(0, 0), (359.9, 0)],
    ],
    ids=["polar", "polar-after-a-leg", "polar-after-a-turn", "equator", "past-360"],
)
def test_no_length_if_the_longitude_jumps(tmp_path, caplog, line):
    """Which way such a river runs is open, also if both ways are about equally long."""
    good, expected = neighbor("EPSG:4326")
    with caplog.at_level(logging.WARNING):
        first, second = write(
            tmp_path / "rivers.geojson", "EPSG:4326", good, river(*line)
        )
    assert length_ft(first) == pytest.approx(expected, abs=0.01)
    assert_unknown(second, "jumps by more than 180 degrees", caplog)


NTF_PARIS = "EPSG:4807"  # longitude and latitude in grads: 400 are a full circle


@pytest.mark.parametrize(
    "crs, line, feet",
    [
        ("EPSG:4326", [(179.9, 89.999999), (180.1, 89.999999)], 0.0),
        ("EPSG:4326", [(-90, 0), (90, 0)], 65739199.9),
        (NTF_PARIS, [(-95, 0), (95, 0)], 62450890.5),
        (NTF_PARIS, [(-100.5, 0), (100.5, 0)], None),
    ],
    ids=["polar", "half-the-equator", "171-degrees", "181-degrees"],
)
def test_a_longitude_may_change_by_up_to_180_degrees(tmp_path, crs, line, feet):
    (properties,) = write(tmp_path / "rivers.geojson", crs, river(*line))
    if feet is None:
        assert "jumps by" in properties["length_2d_ft_note"]
    else:
        assert length_ft(properties) == pytest.approx(feet, rel=1e-3, abs=0.01)


def test_projected_line_may_pass_180_degrees(tmp_path):
    """0.2 degrees of longitude at 52 N in UTM zone 60. Length from GeographicLib."""
    to_utm = Transformer.from_crs("EPSG:4326", "EPSG:32660", always_xy=True)
    line = river(*(to_utm.transform(lon, 52) for lon in (179.9, -179.9)))
    (properties,) = write(tmp_path / "rivers.geojson", "EPSG:32660", line)
    assert length_ft(properties) == pytest.approx(45064.30, abs=0.01)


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
        (
            'GEOGCS["In radians",DATUM["WGS_1984",SPHEROID["WGS 84",6378137,298.257223563]],'
            'PRIMEM["Greenwich",0],UNIT["radian",1]]',
            "is in radians",
        ),
    ],
    ids=["unknown", "heights-only", "local-meters", "radians"],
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
        first, second = write_features(path, crs, line, river((500000, 3300000)))
    assert_unknown(first["properties"], 'pip install "hms-commander[gis]"', caplog)
    assert first["geometry"]["coordinates"] == line["coordinates"]
    assert_unknown(second["properties"], "fewer than two points", caplog)
    assert second["geometry"] is None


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
