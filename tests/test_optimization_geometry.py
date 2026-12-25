"""Portable Simplex history checks using known points in normalized coordinates."""

import json
import xml.etree.ElementTree as ET

import numpy as np
import pandas as pd
import pytest

from hms_commander import HmsOptimization


def _trial(tmp_path, points, *, version="4.14", converged=True):
    """Represent a known geometry in different units and both results layouts."""
    n_points, dimensions = np.shape(points)
    root = ET.Element("OptimizationResults", status="Final")
    ET.SubElement(root, "AnalysisName").text = "Fit"
    objective = ET.SubElement(root, "Objective", goal="Minimize")
    search = ET.SubElement(
        root,
        "Search",
        type="Simplex",
        numberIterations="2",
        numberEvaluations=str(n_points + int(not converged)),
        converged=str(converged).lower(),
    )
    target = (
        ET.SubElement(search, "ObjectiveTarget") if version == "4.14" else objective
    )
    ET.SubElement(target, "FinalValue").text = "2"
    container = root if version == "4.14" else search
    rows = []
    for i, (low, width) in enumerate([(10, 1000), (-1, 0.25), (0, 1)][:dimensions]):
        values = low + width * np.asarray(points)[:, i]
        var = ET.SubElement(
            container,
            "OptimizationVariable",
            displayString="Loss",
            minConstraint=str(low),
            maxConstraint=str(low + width),
            locked="false",
        )
        ET.SubElement(var, "ElementName").text = f"Sub{i}"
        ET.SubElement(var, "InitialValue").text = str(values[0])
        ET.SubElement(var, "LastValue").text = str(values[-1])
        ET.SubElement(var, "FinalValue").text = str(values[-1])
        record = ET.SubElement(var, "EvaluationValueRecord")
        path = f"//Sub{i}/EVALUATION-Loss///OPT:Fit/"
        ET.SubElement(record, "DssPathname").text = path
        rows.extend(
            (f"variable_{i}", path, x, y) for x, y in enumerate(values, start=1)
        )
    xml = tmp_path / "OPT_Fit.results"
    ET.ElementTree(root).write(xml)
    return xml, pd.DataFrame(rows, columns=["record", "pathname", "ordinate", "value"])


def test_multiple_searches_are_ambiguous(tmp_path):
    xml, _ = _trial(tmp_path, [(0, 0), (1, 0), (0, 1)])
    tree = ET.parse(xml)
    ET.SubElement(tree.getroot(), "Search", type="Simplex")
    tree.write(xml)
    with pytest.raises(ValueError, match="one Search"):
        HmsOptimization.read_results(xml)


@pytest.mark.parametrize("version", ["4.13", "4.14"])
@pytest.mark.parametrize("converged", [True, False])
def test_rank_is_independent_of_convergence_and_objective(tmp_path, version, converged):
    points = [(0.25, 0.25), (0, 0), (1, 1), (1.5, 1.5)]
    xml, history = _trial(tmp_path, points, version=version, converged=converged)
    # The objective has unrelated ordinates and fewer saved values.
    history.loc[len(history)] = ["objective", "//Out/EVALUATION-Error///OPT:Fit/", 7, 2]
    original = history.copy()
    result = HmsOptimization.check_simplex_geometry(str(xml), history)
    assert result["converged"] is converged
    assert result["evaluations"] == 4 + int(not converged)
    assert result["n_points"] == 4
    assert result["n_variables"] == 2
    assert result["rank"] == result["start_rank"] == 1
    assert result["rank_deficient"] and result["start_rank_deficient"]
    assert not result["eligible_for_replay"]
    assert result["singular_value_ratio"] == pytest.approx(0, abs=1e-14)
    assert result["start_area"] == pytest.approx(0)
    assert result["normalized_spans"] == [1.5, 1.5]
    assert result["n_outside_bounds"] == 1
    pd.testing.assert_frame_equal(history, original)
    json.dumps(result, allow_nan=False)


def test_normalization_and_conditioning(tmp_path):
    xml, history = _trial(tmp_path, [(0, 0), (1, 0), (0, 1), (1, 1)])
    result = HmsOptimization.check_simplex_geometry(xml, history)
    assert result["rank"] == result["start_rank"] == 2
    assert not result["rank_deficient"] and not result["start_rank_deficient"]
    assert result["singular_value_ratio"] == pytest.approx(1)
    assert result["start_singular_value_ratio"] == pytest.approx(1 / np.sqrt(3))
    assert result["start_area"] == pytest.approx(0.5)
    assert result["normalized_spans"] == [1.0, 1.0]


def test_deficient_start_can_recover_in_three_dimensions(tmp_path):
    points = [(0, 0, 0), (1, 0, 0), (0, 1, 0), (1, 1, 0), (0, 0, 1)]
    xml, history = _trial(tmp_path, points)
    result = HmsOptimization.check_simplex_geometry(xml, history)
    assert result["start_rank"] == 2 and result["start_rank_deficient"]
    assert result["rank"] == 3 and not result["rank_deficient"]
    assert result["start_area"] is None


def test_near_collinearity_preserves_ratio_and_area(tmp_path):
    xml, history = _trial(tmp_path, [(0.5, 0.5000001), (0, 0), (1, 1)])
    result = HmsOptimization.check_simplex_geometry(xml, history)
    strict = HmsOptimization.check_simplex_geometry(xml, history, rank_rtol=1e-10)
    assert result["rank"] == 1 and strict["rank"] == 2
    assert 0 < result["singular_value_ratio"] < 1e-6
    assert result["singular_value_ratio"] == strict["singular_value_ratio"]
    assert result["start_area"] == pytest.approx(5e-8)


def test_repeated_start_has_no_defined_ratio(tmp_path):
    xml, history = _trial(tmp_path, [(0.1, 0.1)] * 3 + [(0, 1), (1, 0)])
    result = HmsOptimization.check_simplex_geometry(xml, history)
    assert result["start_rank"] == 0
    assert result["start_singular_value_ratio"] is None
    assert result["rank"] == 2
    json.dumps(result, allow_nan=False)


@pytest.mark.parametrize("tolerance", [0, -1, 1, float("nan"), float("inf")])
def test_invalid_rank_tolerance(tmp_path, tolerance):
    xml, history = _trial(tmp_path, [(0, 0), (1, 0), (0, 1)])
    with pytest.raises(ValueError):
        HmsOptimization.check_simplex_geometry(xml, history, rank_rtol=tolerance)


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("locked", "true", "locked"),
        ("locked", None, "lock status"),
        ("locked", "unknown", "lock status"),
        ("maxConstraint", None, "bounds"),
        ("maxConstraint", "10", "bounds"),
        ("minConstraint", "2000", "bounds"),
        ("minConstraint", "nan", "nonfinite"),
        ("displayString", "", "identity"),
    ],
)
def test_invalid_xml_coordinate(tmp_path, field, value, message):
    xml, history = _trial(tmp_path, [(0, 0), (1, 0), (0, 1)])
    tree = ET.parse(xml)
    variable = tree.find("OptimizationVariable")
    if value is None:
        del variable.attrib[field]
    else:
        variable.set(field, value)
    tree.write(xml)
    with pytest.raises(ValueError, match=message):
        HmsOptimization.check_simplex_geometry(xml, history)


def test_ambiguous_xml_paths(tmp_path):
    xml, history = _trial(tmp_path, [(0, 0), (1, 0), (0, 1)])
    tree = ET.parse(xml)
    first, second = tree.findall("OptimizationVariable")
    record = first.find("EvaluationValueRecord")
    first.append(record)
    tree.write(xml)
    with pytest.raises(ValueError, match="ambiguous"):
        HmsOptimization.check_simplex_geometry(xml, history)
    first.remove(record)
    second.find("ElementName").text = first.findtext("ElementName")
    second.set("displayString", "Other")
    alias = record.findtext("DssPathname").upper()
    second.find("EvaluationValueRecord/DssPathname").text = alias
    history.loc[history.record == "variable_1", "pathname"] = alias
    tree.write(xml)
    with pytest.raises(ValueError, match="identity"):
        HmsOptimization.check_simplex_geometry(xml, history)


def test_inconsistent_sources(tmp_path):
    xml, history = _trial(tmp_path, [(0, 0), (1, 0), (0, 1)])
    tree = ET.parse(xml)
    for i, record in enumerate(
        tree.findall("OptimizationVariable/EvaluationValueRecord")
    ):
        ET.SubElement(record, "DssFileName").text = f"Trial{i}.dss"
    tree.write(xml)
    with pytest.raises(ValueError, match="one DSS file"):
        HmsOptimization.check_simplex_geometry(xml, history)


@pytest.mark.parametrize(
    "path",
    [
        "//Other/EVALUATION-Loss///OPT:Fit/",
        "//Sub0/EVALUATION-Loss///OPT:Other/",
        "//Sub0/FLOW///OPT:Fit/",
    ],
)
def test_wrong_record_even_if_xml_and_history_match(tmp_path, path):
    xml, history = _trial(tmp_path, [(0, 0), (1, 0), (0, 1)])
    tree = ET.parse(xml)
    tree.find("OptimizationVariable/EvaluationValueRecord/DssPathname").text = path
    history.loc[history.record == "variable_0", "pathname"] = path
    tree.write(xml)
    with pytest.raises(ValueError, match="identity"):
        HmsOptimization.check_simplex_geometry(xml, history)


@pytest.mark.parametrize("bad_value", [np.nan, np.inf, -901, -902, -np.finfo("f").max])
def test_missing_coordinate(tmp_path, bad_value):
    xml, history = _trial(tmp_path, [(0, 0), (1, 0), (0, 1)])
    history.loc[1, "value"] = bad_value
    with pytest.raises(ValueError, match="Missing"):
        HmsOptimization.check_simplex_geometry(xml, history)


@pytest.mark.parametrize("ordinates", [[2, 3, 4], [1, 2, 2], [1, 3, 2], [1, 2, 4]])
def test_equal_length_does_not_establish_alignment(tmp_path, ordinates):
    xml, history = _trial(tmp_path, [(0, 0), (1, 0), (0, 1)])
    history.loc[history.record == "variable_1", "ordinate"] = ordinates
    with pytest.raises(ValueError, match="aligned"):
        HmsOptimization.check_simplex_geometry(xml, history)


def test_missing_mislabeled_and_truncated_records(tmp_path):
    points = [(0, 0), (1, 1), (0, 1), (1, 0), (0.5, 0.5)]
    xml, history = _trial(tmp_path, points)
    first = history[history.record == "variable_0"]
    for malformed, message in (
        (None, "columns"),
        (history.drop(columns="record"), "columns"),
        (first, "pathname"),
        (history.iloc[:-1], "aligned"),
        (history[history.ordinate <= 3], "evaluation count"),
        (history[history.ordinate <= 2], "Too few"),
        (pd.concat([history, first.assign(record="variable_2")]), "Unexpected"),
        (history.assign(pathname=history.pathname.iloc[0]), "pathname"),
    ):
        with pytest.raises(ValueError, match=message):
            HmsOptimization.check_simplex_geometry(xml, malformed)


def test_constant_coordinate_and_wrong_start(tmp_path):
    xml, history = _trial(tmp_path, [(0, 0), (1, 0), (0, 0)])
    with pytest.raises(ValueError, match="Constant"):
        HmsOptimization.check_simplex_geometry(xml, history)
    history.loc[0, "value"] += 1
    with pytest.raises(ValueError, match="initial"):
        HmsOptimization.check_simplex_geometry(xml, history)


def test_other_history_with_same_start_and_length(tmp_path):
    _, other = _trial(tmp_path, [(.25, .25), (1, 0), (0, 1), (.7, .2)])
    xml, history = _trial(tmp_path, [(.25, .25), (0, 0), (1, 1), (.4, .4)])
    with pytest.raises(ValueError, match="final XML"):
        HmsOptimization.check_simplex_geometry(xml, other)
    tree = ET.parse(xml)
    simplex = ET.SubElement(tree.find("Search"), "Simplex")
    for point in ["10,-1", "1010,-0.75", "510,-0.875"]:
        ET.SubElement(simplex, "Point", value="1").text = point
    tree.write(xml)
    result = HmsOptimization.check_simplex_geometry(xml, history)
    assert result["retained_matches"] == 2
    assert result["converged"] and not result["eligible_for_replay"]
    with pytest.raises(ValueError, match="retained"):
        HmsOptimization.check_simplex_geometry(xml, other)


def test_float32_resolution_in_narrow_bounds(tmp_path):
    x = np.array([1., 0., 2., .7, .8, .9])
    xml, history = _trial(tmp_path, np.column_stack([x / 2, x / 2]))
    tree = ET.parse(xml)
    for i, (node, low) in enumerate(zip(tree.findall("OptimizationVariable"), [78, 0])):
        node.attrib.update(minConstraint=str(low), maxConstraint=str(low + 2))
        node.find("InitialValue").text = str(low + x[0])
        node.find("FinalValue").text = str(low + x[-1])
        history.loc[history.record == f"variable_{i}", "value"] = (low + x).astype("float32")
    tree.write(xml)
    result = HmsOptimization.check_simplex_geometry(xml, history)
    assert result["singular_value_ratio"] > 1e-6 and result["rank"] == 1


def test_initial_value_uses_float32_spacing(tmp_path):
    xml, history = _trial(tmp_path, [(.7, .5), (0, 0), (1, 0)])
    tree = ET.parse(xml)
    node = tree.find("OptimizationVariable")
    node.attrib.update(minConstraint="0.98", maxConstraint="0.99")
    node.find("InitialValue").text = "0.987"
    node.find("FinalValue").text = "0.99"
    tree.write(xml)
    history.loc[history.record == "variable_0", "value"] = np.array(
        [.987, .98, .99], dtype="float32"
    )
    result = HmsOptimization.check_simplex_geometry(xml, history)
    assert result["rank"] == 2 and result["n_outside_bounds"] == 0
