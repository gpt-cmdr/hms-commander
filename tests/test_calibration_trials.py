import math
import os

import pandas as pd
import pytest

from hms_commander import HmsCalibration, HmsExamples, HmsJython, HmsOptimization


def test_pairing():
    times = pd.date_range("2020-02-01", periods=4, freq="15min")
    sim = pd.Series([100, 2, 4, 1], index=times)
    obs = pd.Series([float("nan"), 4, 2, 1], index=times)
    stats = HmsCalibration.fit_statistics(sim, obs)
    assert stats["n_compared"] == 3 and stats["n_unpaired"] == 1
    assert stats["peak_timing_error_min"] == 15
    assert stats["peak_sim"] == 4
    assert stats["nse"] == pytest.approx(1 - 8 / (14 / 3))
    assert stats["pbias_pct"] == 0
    assert math.isnan(HmsCalibration.fit_statistics(sim, sim * 0)["nse"])
    with pytest.raises(ValueError, match="common"):
        HmsCalibration.fit_statistics(sim[:1], obs[1:])


@pytest.fixture(params=["4.13", "4.14"])
def castro(tmp_path, request, monkeypatch):
    version = request.param
    home = HmsExamples.detect_installed_versions().get(version)
    if home is None:
        pytest.skip(f"Requires HEC-HMS {version}")
    if not (home / "samples.zip").is_file():
        pytest.skip(f"Requires HEC-HMS {version} samples")
    if not os.environ.get("JAVA_HOME") and (home / "jre/bin/server/jvm.dll").is_file():
        monkeypatch.setenv("JAVA_HOME", str(home / "jre"))
    return home, HmsExamples.extract_project(
        "castro", version=version, output_path=tmp_path
    )


@pytest.mark.requires_java
@pytest.mark.requires_hms
def test_castro_flow(castro):
    home, folder = castro
    basin = folder / "Castro_1.basin"
    dss = folder / "Current.dss"
    assert HmsCalibration.get_observed_gages(basin) == {"Outlet": "Out"}
    dss.rename(folder / "shipped.dss")
    script = HmsJython.generate_compute_script(folder, "Current", save_project=False)
    ok, out, err = HmsJython.execute_script(script, home)
    assert ok and dss.is_file(), (out, err)
    row = HmsCalibration.evaluate_run(basin, dss, "Current").iloc[0]
    subset = HmsCalibration.evaluate_run(basin, dss, "Current", end="1973-01-16 03:30")
    assert subset.iloc[0].n_compared == 7
    assert row.n_compared == 120
    assert row.nse == pytest.approx(0.862633, abs=1e-5)
    assert row.peak_timing_error_min == -45
    with pytest.raises(ValueError, match="Expected one"):
        HmsCalibration.evaluate_run(basin, dss, "Cur")


@pytest.mark.requires_java
@pytest.mark.requires_hms
def test_compute_simplex(castro):
    home, folder = castro
    project = folder / "castro.hms"
    args = (project, "Current", "Fit", "Outlet")
    params = [
        ("Subbasin-3", "Loss Rate", "Constant Loss Rate", 0.14, 0.05, 0.30),
        ("Subbasin-4", "Loss Rate", "Constant Loss Rate", 0.14, 0.04, 0.40),
    ]
    with pytest.raises(ValueError, match="method category"):
        HmsOptimization.create_trial(
            *args,
            [("Subbasin-3", "Bogus", "Nope", 0.1, 0, 1), params[1]],
            gmt_offset_ms=-28800000,
        )
    with pytest.raises(ValueError, match="two variables"):
        HmsOptimization.create_trial(*args, params[:1], gmt_offset_ms=-28800000)
    HmsOptimization.create_trial(
        *args, params, gmt_offset_ms=-28800000, max_iterations=30
    )
    other = "4.13" if home.name == "4.14" else "4.14"
    with pytest.raises(ValueError, match="versions must match"):
        HmsOptimization.compute_trial(project, "Fit", folder / other)
    result = HmsOptimization.compute_trial(project, "Fit", home)
    assert result["reported_objective"] == pytest.approx(222.59, abs=0.01)
    assert result["eligible_for_replay"] is False
    assert result["evaluations"] > 0
    assert len(result["variables"]) == 2
    assert not result["converged"]
    assert result["best_retained"]["objective"] == pytest.approx(54.978597, abs=1e-4)
    assert result["best_retained"]["values"] == pytest.approx(
        [0.209577, 0.040355], abs=1e-5
    )
    assert result["variables"][1]["near_bound"]
    history = HmsOptimization.get_history(
        folder / "results/OPT_Fit.results", folder / "Fit.dss"
    )
    geometry = HmsOptimization.check_simplex_geometry(
        folder / "results/OPT_Fit.results", history
    )
    assert geometry == result["geometry"]
    assert geometry["rank"] == 2 and geometry["retained_matches"] >= 2
    assert history["record"].nunique() == 3
    assert history.loc[
        (history.record == "objective") & (history.ordinate == 30), "value"
    ].item() == pytest.approx(222.59, abs=0.01)
    with pytest.raises(FileExistsError):
        HmsOptimization.compute_trial(project, "Fit", home)


def test_invalid_results(tmp_path):
    path = tmp_path / "OPT_Incomplete.results"
    path.write_text('<OptimizationResults status="Running"/>')
    with pytest.raises(ValueError, match="final"):
        HmsOptimization.read_results(path)


def test_retained_point_is_distinct_from_reported_result(tmp_path):
    path = tmp_path / "OPT_Fit.results"
    path.write_text("""
    <OptimizationResults status="Final">
      <AnalysisName>Fit</AnalysisName>
      <Objective goal="Minimize"><FinalValue>20</FinalValue></Objective>
      <Search type="Simplex" numberIterations="10" numberEvaluations="22" converged="false">
        <Simplex><Point value="9">2</Point><Point value="8">3</Point></Simplex>
        <OptimizationVariable displayString="Loss">
          <ElementName>Subbasin</ElementName><InitialValue>1</InitialValue>
          <FinalValue>3</FinalValue><LastValue>2</LastValue>
        </OptimizationVariable>
      </Search>
    </OptimizationResults>""")
    result = HmsOptimization.read_results(path)
    assert not result["converged"]
    assert result["reported_objective"] == 20
    assert result["best_retained"] == {"objective": 8, "values": [3]}
    path.write_text(
        path.read_text().replace(
            'displayString="Loss"', 'displayString="Could not find Loss"'
        )
    )
    with pytest.raises(ValueError, match="recognize"):
        HmsOptimization.read_results(path)


def test_414_objective_target(tmp_path):
    path = tmp_path / "OPT_Fit.results"
    path.write_text("""
    <OptimizationResults status="Final">
      <AnalysisName>Fit</AnalysisName>
      <Objective goal="Minimize"/>
      <Search type="Simplex" numberIterations="30" numberEvaluations="62" converged="false">
        <Simplex><Point value="54.98">0.21, 0.04</Point></Simplex>
        <ObjectiveTarget><FinalValue>222.59</FinalValue></ObjectiveTarget>
      </Search>
      <OptimizationVariable displayString="Constant Rate">
        <ElementName>A</ElementName><InitialValue>0.14</InitialValue>
        <FinalValue>0.21</FinalValue><LastValue>0.21</LastValue>
      </OptimizationVariable>
      <OptimizationVariable displayString="Constant Rate">
        <ElementName>B</ElementName><InitialValue>0.14</InitialValue>
        <FinalValue>0.04</FinalValue><LastValue>0.04</LastValue>
      </OptimizationVariable>
    </OptimizationResults>""")
    result = HmsOptimization.read_results(path)
    assert result["reported_objective"] == 222.59
    assert [v["element"] for v in result["variables"]] == ["A", "B"]
    assert result["best_retained"]["values"] == [0.21, 0.04]
    path.write_text(
        path.read_text().replace("</Search>", "<ObjectiveTarget/></Search>")
    )
    with pytest.raises(ValueError, match="single-target"):
        HmsOptimization.read_results(path)


def test_constant_and_unpaired_peak():
    idx = pd.date_range("2020-01-01", periods=3, freq="h")
    sim = pd.Series([1, 2, 3], index=idx)
    flat = HmsCalibration.fit_statistics(sim, sim * 0 + 0.1)
    assert math.isnan(flat["nse"]) and math.isnan(flat["rsr"])
    assert math.isnan(flat["mkge"])
    obs = pd.Series([1, 100, 3], index=idx)
    gap = HmsCalibration.fit_statistics(sim.drop(idx[1]), obs)
    assert gap["nse"] == 1 and not gap["observed_peak_paired"]
    assert gap["coverage"] == pytest.approx(2 / 3)
    scaled = HmsCalibration.fit_statistics(2 * sim, sim)
    assert scaled["mkge"] == pytest.approx(0)
    assert scaled["mkge_gamma"] == pytest.approx(1)
    assert scaled["volume_error_pct"] == pytest.approx(100)
    assert math.isnan(gap["volume_error_pct"])
    assert math.isnan(HmsCalibration.fit_statistics(-sim, -obs)["pbias_pct"])


def test_embedded_end(tmp_path):
    basin = tmp_path / "basin.basin"
    basin.write_text(
        "Junction: A\n     Description: Backend: v2\n     Observed Hydrograph Gage: B\nEnd:\n"
    )
    assert HmsCalibration.get_observed_gages(basin) == {"A": "B"}


@pytest.mark.requires_hms
@pytest.mark.requires_java
def test_tifton_multiblock(castro):
    home, folder = castro
    tifton = HmsExamples.extract_project(
        "tifton", version=home.name, output_path=folder.parent
    )
    args = (tifton / "Tifton.basin", tifton / "1970_simulation.dss", "1970 simulation")
    assert HmsCalibration.evaluate_run(*args).iloc[0].n_compared == 4321
    assert (
        HmsCalibration.evaluate_run(*args, start="1970-03-01", end="1970-03-31")
        .iloc[0]
        .n_compared
        == 744
    )


def test_shared_gap_and_reversing_flow():
    grid = pd.date_range("2020-01-01", periods=4, freq="h")
    flow = pd.Series([1, 2, 4], index=grid.delete(2))
    result = HmsCalibration.fit_statistics(flow, flow, expected_index=grid)
    assert result["coverage"] == 0.75
    assert math.isnan(result["volume_error_pct"])
    with pytest.raises(ValueError, match="grid"):
        HmsCalibration.fit_statistics(flow, flow, expected_index=grid[:-1])


@pytest.mark.parametrize(
    "field", ["InitialValue", "LastValue", "FinalValue", "objective"]
)
def test_nonfinite_trial(tmp_path, field):
    path = tmp_path / "bad.results"
    xml = """<OptimizationResults status="Final"><Objective goal="Minimize"><FinalValue>42</FinalValue></Objective>
    <Search type="Simplex" converged="true" numberIterations="1" numberEvaluations="3">
    <OptimizationVariable><InitialValue>1</InitialValue><FinalValue>2</FinalValue><LastValue>3</LastValue></OptimizationVariable>
    </Search></OptimizationResults>"""
    token = {
        "InitialValue": ">1<",
        "FinalValue": ">2<",
        "LastValue": ">3<",
        "objective": ">42<",
    }[field]
    path.write_text(xml.replace(token, ">NaN<"))
    with pytest.raises(ValueError, match="nonfinite"):
        HmsOptimization.read_results(path)


@pytest.mark.parametrize("part", ["A", "E"])
def test_competing_series(part):
    from hms_commander.dss.catalog import parse_pathname
    from hms_commander.HmsCalibration import _flow

    paths = [
        "//OUTLET/FLOW/01JAN1970/1HOUR/RUN:X/",
        "/OTHER/OUTLET/FLOW/01JAN1970/1HOUR/RUN:X/"
        if part == "A"
        else "//OUTLET/FLOW/01JAN1970/5MIN/RUN:X/",
    ]
    with pytest.raises(ValueError, match="found 2"):
        _flow([(p, parse_pathname(p)) for p in paths], None, "X", "Outlet", "FLOW")


def test_duplicate_installations(tmp_path, monkeypatch):
    machine = tmp_path / "machine" / "4.13"
    portable = tmp_path / "Programs/HEC/HEC-HMS/4.13"
    for folder in (machine, portable):
        folder.mkdir(parents=True)
        (folder / "samples.zip").touch()
        (folder / "hms.jar").touch()
    (machine / "HEC-HMS.exe").touch()
    (machine / "jre/bin").mkdir(parents=True)
    (machine / "jre/bin/java.exe").touch()
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setenv("HEC_HMS_HOME", str(portable))
    monkeypatch.setattr(HmsExamples, "_installed_versions", None)
    monkeypatch.setattr(HmsExamples, "DEFAULT_INSTALL_PATHS", [machine.parent])
    assert HmsExamples.get_hms_exe("4.13") == machine / "HEC-HMS.exe"
    for paths in ([portable, machine], [machine, portable]):
        assert HmsJython.find_hms_executable("4.13", paths, False) == machine
    monkeypatch.delenv("HEC_HMS_HOME")
    monkeypatch.setattr(HmsExamples, "_installed_versions", None)
    monkeypatch.setattr(HmsExamples, "DEFAULT_INSTALL_PATHS", [])
    assert not HmsExamples.detect_installed_versions()


@pytest.fixture
def trial_files(tmp_path):
    project = tmp_path / "Example.hms"
    project.write_text("Project: Example\n     Version: 4.13\nEnd:\n")
    definition = tmp_path / "optimizer/Fit.optim"
    definition.parent.mkdir()
    definition.write_text(
        "Optimization Analysis: Fit\n     Version: 4.13\n"
        "     Log File: Fit.log\n     DSS File: Fit.dss\nSearch Method: Simplex\n"
    )
    return project, definition


@pytest.mark.parametrize("suffix", ["dss", "log"])
def test_trial_destinations(trial_files, suffix):
    project, definition = trial_files
    folder = project.parent
    runtime = folder / "4.13"
    original = definition.read_text()
    baseline = folder / f"Current.{suffix}"
    baseline.write_bytes(b"baseline")
    definition.write_text(original.replace(f"Fit.{suffix}", baseline.name))
    with pytest.raises(ValueError, match="Expected one"):
        HmsOptimization.compute_trial(project, "Fit", runtime)
    assert baseline.read_bytes() == b"baseline"
    definition.write_text(original)
    field = "DSS File" if suffix == "dss" else "Log File"
    project.with_suffix(".run").write_text(f"Run: Other\n     {field}: ./Fit.{suffix}\nEnd:\n")
    with pytest.raises(ValueError, match="overlaps"):
        HmsOptimization.compute_trial(project, "Fit", runtime)


def test_trial_input_and_lock_guards(trial_files):
    import time
    from concurrent.futures import ThreadPoolExecutor

    from hms_commander._run_lock import OutputLock

    project, _ = trial_files
    folder = project.parent
    runtime = folder / "4.13"
    met = folder / "Rain.met"
    content = b"Description: caf\xe9\r\n     Depth: 0.0\r\n"
    met.write_bytes(content)
    with pytest.raises(ValueError, match="zero Depth"):
        HmsOptimization.compute_trial(project, "Fit", runtime)
    assert met.read_bytes() == content
    for target in ("Fit.dss", "Fit.log", "results/OPT_Fit.results"):
        with OutputLock([folder / target], time.monotonic() + 1), ThreadPoolExecutor(1) as pool:
            job = pool.submit(HmsOptimization.compute_trial, project, "Fit", runtime, timeout=0)
            with pytest.raises(TimeoutError, match="lock"):
                job.result()
    (folder / "Fit.log").touch()
    with pytest.raises(FileExistsError):
        HmsOptimization.compute_trial(project, "Fit", runtime)


@pytest.mark.requires_java
@pytest.mark.requires_hms
def test_collinear_castro_search(castro):
    home, folder = castro
    project = folder / "castro.hms"
    parameters = [
        (element, "Loss Rate", "Constant Loss Rate", 0.14, 0.02, 0.35)
        for element in ("Subbasin-3", "Subbasin-2")
    ]
    with pytest.warns(UserWarning, match="Equal normalized starts"):
        definition = HmsOptimization.create_trial(
            project, "Current", "Fit", "Outlet", parameters,
            gmt_offset_ms=-28800000, max_iterations=100,
        )
    assert definition.read_text().count("Initial Value: 0.14") == 2
    with pytest.warns(UserWarning, match="Rank-deficient"):
        result = HmsOptimization.compute_trial(project, "Fit", home)
    assert result["geometry"]["rank"] == 1
    assert not result["eligible_for_replay"]
