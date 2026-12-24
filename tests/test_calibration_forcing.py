"""Precipitation prefix checks, including an optional Castro Valley replay."""

import os
import shutil
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from hms_commander import HmsCalibration, HmsControl, HmsDss, HmsExamples, HmsJython

GRID = pd.date_range("1973-01-16 03:05", periods=4, freq="5min")
PATH = "//Subbasin-1/PRECIP-INC/16Jan1973/5Minute/RUN:Current/"


def _depths(path=PATH):
    frame = pd.DataFrame({"value": [0.0, 0.5, 0.25, 0.0]}, index=GRID)
    frame.attrs.update(pathname=path, units="IN", type="PER-CUM", interval=5)
    return frame


@pytest.fixture
def records(monkeypatch):
    """Exercise malformed records without a DSS engine or HEC-HMS install."""
    catalogs = {
        "short.dss": {PATH: _depths()},
        "full.dss": {PATH: _depths()},
    }
    monkeypatch.setattr(HmsDss, "get_catalog", lambda file: list(catalogs[file.name]))
    monkeypatch.setattr(
        HmsDss, "read_timeseries", lambda file, path: catalogs[file.name][path]
    )
    return catalogs


def _compare(**kwargs):
    options = dict(element_names=["Subbasin-1"], expected_index=GRID, atol=0.0)
    options.update(kwargs)
    return HmsCalibration.compare_precipitation(
        "short.dss", Path("full.dss"), "current", **options
    )


def test_interval_differences_with_equal_totals(records):
    # A later change cannot affect the requested prefix.
    right = records["full.dss"][PATH]
    right.loc[GRID[-1] + pd.Timedelta(minutes=5)] = [8.0]
    assert _compare().eligible.item()
    right.iloc[1:3, 0] = [0.375, 0.375]
    row = _compare(atol=0.124).iloc[0]
    assert row.reference_total == row.candidate_total == 0.75
    assert not row.eligible and row.n_compared == 4 and row.n_different == 2
    assert row.first_difference == GRID[1] and row.max_abs_difference == 0.125
    assert _compare(atol=0.125).eligible.item()


def test_exact_run_element_and_quantity_with_multiple_date_blocks(records):
    alt = PATH.replace("Current", "Replay")
    records["full.dss"] = {
        alt.replace("16Jan", "17Jan"): _depths(alt.replace("16Jan", "17Jan")),
        alt: _depths(alt),
        alt.replace("RUN:Replay", "Replay"): None,
        alt.replace("Replay", "Replay2"): None,
        alt.replace("-1/", "-10/"): None,
        alt.replace("PRECIP-INC", "PRECIP-EXCESS"): None,
        alt.replace("PRECIP-INC", "PRECIP-CUM"): None,
        alt.replace("PRECIP-INC", "EXCESS-CANOPY"): None,
    }
    rows = _compare(
        candidate_run_name="REPLAY", element_names=["subbasin-1", "missing"]
    )
    assert rows.eligible.tolist() == [True, False]
    assert rows.n_compared.tolist() == [4, 0]
    assert pd.isna(rows.iloc[1].max_abs_difference)
    assert "found 0" in rows.iloc[1].reason
    assert not _compare().eligible.item()


@pytest.mark.parametrize(
    "other",
    [
        PATH.replace("//", "/Another/"),
        PATH.replace("5Minute", "10Minute"),
        PATH.replace("PRECIP-INC", "PRECIP"),
    ],
)
def test_ambiguous_logical_record(records, other):
    records["full.dss"][other] = _depths(other)
    row = _compare().iloc[0]
    assert not row.eligible and "found 2" in row.reason


@pytest.mark.parametrize(
    "path",
    [
        PATH.replace("//", "/Another/"),
        PATH.replace("PRECIP-INC", "PRECIP"),
        PATH.replace("5Minute", "15MIN"),
        PATH.replace("5Minute", "IR-DAY"),
        PATH.replace("RUN:", "MET:"),
        PATH.replace("16Jan1973", "TS-PATTERN"),
        PATH + "extra/",
    ],
)
def test_mismatched_record(records, path):
    records["full.dss"] = {path: _depths(path)}
    row = _compare().iloc[0]
    assert not row.eligible and row.reason and row.n_compared == 0


@pytest.mark.parametrize(
    "field,value",
    [
        ("units", ""),
        ("units", "CFS"),
        ("units", "mm"),
        ("type", "INST-CUM"),
        ("type", "PER-AVER"),
        ("interval", 0),
        ("interval", None),
        ("interval", 10),
        ("pathname", PATH.upper() + "X"),
    ],
)
def test_mismatched_metadata(records, field, value):
    records["full.dss"][PATH].attrs[field] = value
    row = _compare().iloc[0]
    assert not row.eligible and row.n_compared == 0 and pd.isna(row.n_different)


def test_legacy_metric_interval_depth(records):
    path = PATH.replace("PRECIP-INC", "PRECIP").replace("5Minute", "5MIN")
    for name in records:
        frame = _depths(path)
        frame.attrs["units"] = "mm"
        records[name] = {path: frame}
    row = _compare().iloc[0]
    assert row.eligible and row.units == "MM" and row.n_different == 0


def test_missing_value_column(records):
    records["full.dss"][PATH] = _depths().drop(columns="value")
    row = _compare().iloc[0]
    assert not row.eligible and "value column" in row.reason


@pytest.mark.parametrize("bad", [np.nan, np.inf, -901.0, -902.0, -3.4028235e38, -0.01])
def test_missing_or_invalid_depth_on_both_sides(records, bad):
    for catalog in records.values():
        catalog[PATH].iloc[1, 0] = bad
    row = _compare().iloc[0]
    assert not row.eligible and row.n_compared == 0
    assert str(GRID[1]) in row.reason


@pytest.mark.parametrize(
    "index",
    [
        GRID.delete(1),
        GRID.insert(1, GRID[0]),
        GRID[::-1],
        GRID.tz_localize("UTC"),
        GRID.insert(1, GRID[0] + pd.Timedelta(minutes=1)),
        GRID.insert(0, GRID[0] - pd.Timedelta(minutes=5)),
    ],
)
def test_shared_bad_index_cannot_pass(records, index):
    for catalog in records.values():
        catalog[PATH] = catalog[PATH].reindex(index, fill_value=0)
    row = _compare().iloc[0]
    assert not row.eligible and "prefix" in row.reason


@pytest.mark.parametrize(
    "options",
    [
        {"atol": -1},
        {"atol": np.inf},
        {"atol": np.nan},
        {"atol": True},
        {"expected_index": GRID[:1]},
        {"expected_index": GRID.delete(1)},
        {"expected_index": GRID[::-1]},
        {"expected_index": GRID.insert(1, pd.NaT)},
        {"expected_index": GRID.insert(1, GRID[1])},
        {"expected_index": GRID.tz_localize("UTC")},
        {"expected_index": pd.date_range(GRID[0], periods=4, freq="90s")},
        {"element_names": []},
        {"element_names": "A"},
        {"element_names": ["A", "a"]},
        {"reference_basin_file": "only.basin"},
        {"candidate_run_name": ""},
    ],
)
def test_invalid_request_before_dss_io(options):
    with pytest.raises(ValueError):
        _compare(**options)


def test_canopy_record_requires_both_basin_models_to_disable_canopy(records, tmp_path):
    path = PATH.replace("PRECIP-INC", "EXCESS-CANOPY")
    for name in records:
        records[name] = {path: _depths(path)}
    assert not _compare().eligible.item()
    first, second = tmp_path / "first.basin", tmp_path / "second.basin"
    text = "Subbasin: Subbasin-1\n     Canopy: None\nEnd:\n"
    first.write_text(text)
    for contents, eligible in [
        (text.replace("None", "Simple"), False),
        (text.replace("Canopy", "Surface"), False),
        (text.replace("Canopy:", "Canopy: Simple\n     Canopy:"), False),
        (text + text, False),
        (text, True),
    ]:
        second.write_text(contents)
        result = _compare(reference_basin_file=first, candidate_basin_file=second)
        assert result.eligible.item() is eligible


@pytest.mark.requires_hms
@pytest.mark.requires_java
@pytest.mark.slow
@pytest.mark.parametrize("version", ["4.13", "4.14"])
def test_castro_shortened_run_changes_rainfall(tmp_path, version, monkeypatch):
    """Compute fresh runs so a shipped DSS cannot supply stale increments."""
    home = HmsExamples.detect_installed_versions().get(version)
    if home is None or not (home / "samples.zip").is_file():
        pytest.skip(f"Requires HEC-HMS {version} with sample projects")
    if not os.environ.get("JAVA_HOME") and (home / "jre/bin/server/jvm.dll").is_file():
        monkeypatch.setenv("JAVA_HOME", str(home / "jre"))
    full = HmsExamples.extract_project("castro", version=version, output_path=tmp_path)
    (full / "Current.dss").rename(full / "shipped.dss")
    short = shutil.copytree(full, tmp_path / "short" / "castro")
    grid = pd.date_range("1973-01-16 03:00", periods=72, freq="5min")
    HmsControl.set_time_window(short / "Jan73.control", grid[0], grid[-1])
    for folder in (full, short):
        script = HmsJython.generate_compute_script(
            folder, "Current", save_project=False
        )
        ok, out, err = HmsJython.execute_script(script, home, working_dir=folder)
        assert ok and (folder / "Current.dss").is_file(), (out, err)

    elements = [f"Subbasin-{i}" for i in range(1, 5)]
    options = dict(
        element_names=elements,
        expected_index=grid[1:],
        atol=1e-8,
        reference_basin_file=short / "Castro_1.basin",
        candidate_basin_file=full / "Castro_1.basin",
    )
    rows = HmsCalibration.compare_precipitation(
        short / "Current.dss", full / "Current.dss", "Current", **options
    )
    assert rows.element.tolist() == elements and (rows.n_compared == 71).all()
    assert (rows.n_different == 66).all() and not rows.eligible.any()
    assert (rows.first_difference == grid[5]).all()
    assert rows.iloc[0].reference_total == pytest.approx(1.92)
    assert rows.iloc[0].candidate_total == pytest.approx(1.719403, abs=1e-6)
    options["reference_basin_file"] = full / "Castro_1.basin"
    copy = shutil.copyfile(full / "Current.dss", tmp_path / "copy.dss")
    same = HmsCalibration.compare_precipitation(
        copy, full / "Current.dss", "Current", **options
    )
    assert same.eligible.all() and (same.max_abs_difference == 0).all()


def test_dry_matches_and_self_comparison(records):
    for catalog in records.values():
        catalog[PATH]["value"] = 0.0
    row = _compare().iloc[0]
    assert row.eligible and row.both_dry
    with pytest.raises(ValueError, match="distinct DSS"):
        HmsCalibration.compare_precipitation(
            "short.dss", "./short.dss", "current", candidate_run_name="CURRENT",
            element_names=["Subbasin-1"], expected_index=GRID, atol=0,
        )
