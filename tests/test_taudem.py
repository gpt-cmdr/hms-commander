"""Tests for the direct TauDEM CLI wrapper."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

from hms_commander import HmsTauDEM


@pytest.fixture(autouse=True)
def _no_installed_taudem_fast(monkeypatch):
    """Keep a taudem-fast installed on this machine out of the fake-tool tests."""
    monkeypatch.delenv(HmsTauDEM.TAUDEM_FAST_ENV_VAR, raising=False)
    monkeypatch.delenv(HmsTauDEM.TAUDEM_ENGINE_ENV_VAR, raising=False)
    monkeypatch.setattr(HmsTauDEM, "_installed_taudem_fast", staticmethod(lambda: None))
    monkeypatch.setattr(HmsTauDEM, "_which_taudem_fast", staticmethod(lambda: None))


def _create_fake_taudem_fast(tmp_path: Path) -> Path:
    """Create a fake taudem-fast executable that writes its output flags' files."""
    tools_dir = tmp_path / "fake_taudem_fast"
    tools_dir.mkdir(parents=True, exist_ok=True)
    runner = tools_dir / "fake_taudem_fast.py"
    runner.write_text(
        "\n".join(
            [
                "import sys",
                "from pathlib import Path",
                "",
                "if sys.argv[1:] == ['--version']:",
                "    print('taudem-fast 0.1.0')",
                "    raise SystemExit(0)",
                "tool, args = sys.argv[1], sys.argv[2:]",
                "output_flags = {'-fel', '-p', '-sd8', '-ad8', '-src', '-ord', '-tree', '-coord', '-net', '-w'}",
                "inputs = {'pitremove': '-z', 'd8flowdir': '-fel', 'aread8': '-p', 'threshold': '-ssa',",
                "          'streamnet': '-src'}",
                "for index, arg in enumerate(args[:-1]):",
                "    if arg in output_flags and arg != inputs.get(tool):",
                "        if tool == 'streamnet' and arg in {'-fel', '-p', '-ad8'}:",
                "            continue",
                "        Path(args[index + 1]).write_text(f'taudem-fast {tool}:{arg}\\n', encoding='utf-8')",
                "print(f'taudem-fast {tool} completed')",
                "",
            ]
        ),
        encoding="utf-8",
    )
    if os.name == "nt":
        executable = tools_dir / "taudem-fast.cmd"
        executable.write_text(
            "\r\n".join(["@echo off", f"\"{sys.executable}\" \"%~dp0fake_taudem_fast.py\" %*", ""]),
            encoding="utf-8",
        )
    else:
        executable = tools_dir / "taudem-fast"
        executable.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{runner}" "$@"\n', encoding="utf-8")
        executable.chmod(0o755)
    return executable


def _create_fake_taudem_tools(tmp_path: Path) -> Path:
    """Create fake TauDEM command wrappers for deterministic CLI tests."""
    tools_dir = tmp_path / "fake_taudem"
    tools_dir.mkdir(parents=True, exist_ok=True)

    runner = tools_dir / "fake_taudem_tool.py"
    runner.write_text(
        "\n".join(
            [
                "import os",
                "import sys",
                "from pathlib import Path",
                "",
                "tool = sys.argv[1].lower()",
                "args = sys.argv[2:]",
                "if os.environ.get('FAKE_TAUDEM_FAIL_TOOL', '').lower() == tool:",
                "    sys.stderr.write(f'{tool} forced failure\\n')",
                "    raise SystemExit(7)",
                "",
                "output_flags = {",
                "    '-fel', '-p', '-sd8', '-ad8', '-src', '-om',",
                "    '-ord', '-tree', '-coord', '-net', '-w', '-plen', '-tlen', '-gord'",
                "}",
                "for index, arg in enumerate(args[:-1]):",
                "    if arg.lower() in output_flags:",
                "        output_path = Path(args[index + 1])",
                "        output_path.parent.mkdir(parents=True, exist_ok=True)",
                "        output_path.write_text(f'{tool}:{arg}\\n', encoding='utf-8')",
                "",
                "sys.stdout.write(f'{tool} completed\\n')",
                "",
            ]
        ),
        encoding="utf-8",
    )

    mpiexec_runner = tools_dir / "fake_mpiexec.py"
    mpiexec_runner.write_text(
        "\n".join(
            [
                "import subprocess",
                "import sys",
                "",
                "args = sys.argv[1:]",
                "if len(args) >= 2 and args[0] == '-n':",
                "    args = args[2:]",
                "result = subprocess.run(args, capture_output=True, text=True, check=False)",
                "sys.stdout.write(result.stdout)",
                "sys.stderr.write(result.stderr)",
                "raise SystemExit(result.returncode)",
                "",
            ]
        ),
        encoding="utf-8",
    )

    wrapper_template = "\r\n".join(
        [
            "@echo off",
            f"\"{sys.executable}\" \"%~dp0fake_taudem_tool.py\" %~n0 %*",
            "",
        ]
    )

    tools = (
        "pitremove",
        "d8flowdir",
        "aread8",
        "threshold",
        "moveoutletstostrm",
        "streamnet",
        "gridnet",
    )
    if os.name != "nt":
        # POSIX: executable shell wrappers named like the TauDEM tools (no extension),
        # which HmsTauDEM.find_executable tries before the Windows extensions.
        def posix_wrapper(name: str, script: str, *fixed: str) -> None:
            path = tools_dir / name
            quoted = " ".join(f'"{arg}"' for arg in fixed)
            path.write_text(
                f'#!/bin/sh\nexec "{sys.executable}" "{tools_dir / script}" {quoted} "$@"\n',
                encoding="utf-8",
            )
            path.chmod(0o755)

        for tool in tools:
            posix_wrapper(tool, "fake_taudem_tool.py", tool)
        posix_wrapper("mpiexec", "fake_mpiexec.py")
        return tools_dir

    for tool in tools:
        (tools_dir / f"{tool}.cmd").write_text(wrapper_template, encoding="utf-8")

    (tools_dir / "mpiexec.cmd").write_text(
        "\r\n".join(
            [
                "@echo off",
                f"\"{sys.executable}\" \"%~dp0fake_mpiexec.py\" %*",
                "",
            ]
        ),
        encoding="utf-8",
    )

    return tools_dir


def test_find_executable_and_validate_environment(tmp_path):
    tools_dir = _create_fake_taudem_tools(tmp_path)

    pitremove = HmsTauDEM.find_executable("pitremove", search_paths=[tools_dir])
    validation = HmsTauDEM.validate_environment(
        required_tools=["pitremove", "d8flowdir", "streamnet"],
        search_paths=[tools_dir],
    )

    assert pitremove is not None
    assert pitremove.name == ("pitremove.cmd" if os.name == "nt" else "pitremove")
    assert validation["available"] is True
    assert validation["missing_tools"] == []
    assert validation["tools"]["streamnet"].endswith("streamnet.cmd" if os.name == "nt" else "streamnet")


def test_run_standard_delineation_creates_manifest_and_outputs(tmp_path):
    tools_dir = _create_fake_taudem_tools(tmp_path)
    workspace_root = tmp_path / "study"
    dem_path = tmp_path / "dem.tif"
    outlet_path = tmp_path / "outlet.geojson"
    dem_path.write_text("fake dem\n", encoding="utf-8")
    outlet_path.write_text('{"type":"FeatureCollection","features":[]}\n', encoding="utf-8")

    result = HmsTauDEM.run_standard_delineation(
        workspace_root=workspace_root,
        dem_path=dem_path,
        outlet_path=outlet_path,
        threshold_value=5000,
        run_name="spring_creek",
        include_gridnet=True,
        search_paths=[tools_dir],
    )

    run_root = workspace_root / "raw" / "taudem_runs" / "spring_creek"
    manifest_path = run_root / "taudem_command_manifest.json"
    report_path = run_root / "taudem_run_report.json"

    expected_outputs = [
        run_root / "fel.tif",
        run_root / "p.tif",
        run_root / "sd8.tif",
        run_root / "ad8.tif",
        run_root / "src.tif",
        run_root / "outlet_snapped.geojson",
        run_root / "ord.tif",
        run_root / "tree.dat",
        run_root / "coord.dat",
        run_root / "net.shp",
        run_root / "w.tif",
        run_root / "plen.tif",
        run_root / "tlen.tif",
        run_root / "gord.tif",
        manifest_path,
        report_path,
    ]

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    report = json.loads(report_path.read_text(encoding="utf-8"))

    assert result["status"] == "completed"
    assert all(path.exists() for path in expected_outputs)
    assert [step["step"] for step in manifest["steps"]] == [
        "pitremove",
        "d8flowdir",
        "aread8",
        "threshold",
        "moveoutletstostrm",
        "streamnet",
        "gridnet",
    ]
    assert report["status"] == "completed"
    assert report["failed_step_count"] == 0
    assert (run_root / "logs" / "streamnet.stdout.log").exists()


def test_run_standard_delineation_records_failures_machine_readably(tmp_path):
    tools_dir = _create_fake_taudem_tools(tmp_path)
    workspace_root = tmp_path / "study"
    dem_path = tmp_path / "dem.tif"
    outlet_path = tmp_path / "outlet.geojson"
    dem_path.write_text("fake dem\n", encoding="utf-8")
    outlet_path.write_text('{"type":"FeatureCollection","features":[]}\n', encoding="utf-8")

    result = HmsTauDEM.run_standard_delineation(
        workspace_root=workspace_root,
        dem_path=dem_path,
        outlet_path=outlet_path,
        threshold_value=5000,
        run_name="failing_run",
        search_paths=[tools_dir],
        env={"FAKE_TAUDEM_FAIL_TOOL": "threshold"},
    )

    run_root = workspace_root / "raw" / "taudem_runs" / "failing_run"
    manifest = json.loads((run_root / "taudem_command_manifest.json").read_text(encoding="utf-8"))
    report = json.loads((run_root / "taudem_run_report.json").read_text(encoding="utf-8"))

    assert result["status"] == "failed"
    assert [step["step"] for step in manifest["steps"]] == [
        "pitremove",
        "d8flowdir",
        "aread8",
        "threshold",
    ]
    assert manifest["steps"][-1]["status"] == "failed"
    assert "threshold" in report["failed_steps"]
    assert report["status"] == "failed"
    assert not (run_root / "outlet_snapped.geojson").exists()


def test_run_standard_delineation_uses_mpiexec_when_processes_are_explicit(tmp_path):
    tools_dir = _create_fake_taudem_tools(tmp_path)
    workspace_root = tmp_path / "study"
    dem_path = tmp_path / "dem.tif"
    outlet_path = tmp_path / "outlet.geojson"
    dem_path.write_text("fake dem\n", encoding="utf-8")
    outlet_path.write_text('{"type":"FeatureCollection","features":[]}\n', encoding="utf-8")

    result = HmsTauDEM.run_standard_delineation(
        workspace_root=workspace_root,
        dem_path=dem_path,
        outlet_path=outlet_path,
        threshold_value=5000,
        run_name="spring_creek_mpi",
        search_paths=[tools_dir],
        mpi_processes=1,
    )

    manifest = json.loads(
        (workspace_root / "raw" / "taudem_runs" / "spring_creek_mpi" / "taudem_command_manifest.json").read_text(
            encoding="utf-8"
        )
    )

    assert result["status"] == "completed"
    mpiexec_name = "mpiexec.cmd" if os.name == "nt" else "mpiexec"
    assert manifest["environment"]["tools"]["mpiexec"].endswith(mpiexec_name)
    assert manifest["steps"][0]["command"][0].endswith(mpiexec_name)
    assert manifest["steps"][0]["command"][1:3] == ["-n", "1"]


def _prepared_inputs(tmp_path: Path):
    dem_path = tmp_path / "dem.tif"
    outlet_path = tmp_path / "outlet.geojson"
    dem_path.write_text("fake dem\n", encoding="utf-8")
    outlet_path.write_text('{"type":"FeatureCollection","features":[]}\n', encoding="utf-8")
    return dem_path, outlet_path


@pytest.mark.parametrize(
    "tool, args, expected_engine, reason_fragment",
    [
        ("pitremove", ["-z", "dem.tif", "-fel", "fel.tif"], "taudem-fast", "taudem_fast_path"),
        ("aread8", ["-p", "p.tif", "-ad8", "ad8.tif", "-nc"], "taudem-fast", "taudem_fast_path"),
        ("threshold", ["-ssa", "ad8.tif", "-src", "src.tif", "-thresh", "-5"], "taudem-fast", "taudem_fast_path"),
        ("aread8", ["-p", "p.tif", "-ad8", "ad8.tif", "-o", "outlets.shp"], "taudem", "does not support -o"),
        ("streamnet", ["-src", "src.tif", "-o", "outlets.shp"], "taudem", "does not support -o"),
        ("moveoutletstostrm", ["-p", "p.tif"], "taudem", "not ported"),
        ("gridnet", ["-p", "p.tif"], "taudem", "not ported"),
    ],
)
def test_auto_engine_routes_each_tool(tmp_path, tool, args, expected_engine, reason_fragment):
    fast = _create_fake_taudem_fast(tmp_path)
    selection = HmsTauDEM.resolve_engine(tool, args, taudem_fast_path=fast)
    assert selection["requested_engine"] == "auto"
    assert selection["engine"] == expected_engine
    assert reason_fragment in selection["reason"]
    assert selection["error"] is None


def test_auto_engine_falls_back_without_taudem_fast():
    selection = HmsTauDEM.resolve_engine("pitremove", ["-z", "dem.tif", "-fel", "fel.tif"])
    assert selection["engine"] == "taudem"
    assert "not found" in selection["reason"]


def test_explicit_engines_and_environment_default(tmp_path, monkeypatch):
    fast = _create_fake_taudem_fast(tmp_path)
    assert HmsTauDEM.resolve_engine("pitremove", engine="taudem", taudem_fast_path=fast)["engine"] == "taudem"
    forced = HmsTauDEM.resolve_engine("gridnet", engine="taudem-fast", taudem_fast_path=fast)
    assert forced["error"] and "not ported" in forced["error"]
    missing = HmsTauDEM.resolve_engine("pitremove", engine="fast")
    assert missing["engine"] == "taudem-fast" and "not found" in missing["error"]
    with pytest.raises(ValueError, match="not a TauDEM engine"):
        HmsTauDEM.resolve_engine("pitremove", engine="rust")
    monkeypatch.setenv(HmsTauDEM.TAUDEM_ENGINE_ENV_VAR, "cpp")
    assert HmsTauDEM.normalize_engine() == "taudem"
    assert HmsTauDEM.resolve_engine("pitremove", taudem_fast_path=fast)["engine"] == "taudem"


def test_find_taudem_fast_search_order(tmp_path, monkeypatch):
    explicit_dir = tmp_path / "explicit"
    env_dir = tmp_path / "env"
    search_dir = tmp_path / "search"
    for folder in (explicit_dir, env_dir, search_dir):
        folder.mkdir()
        (folder / "taudem-fast.exe").write_bytes(b"")

    assert HmsTauDEM.find_taudem_fast(search_paths=[search_dir]) == (search_dir / "taudem-fast.exe").resolve()
    monkeypatch.setenv(HmsTauDEM.TAUDEM_FAST_ENV_VAR, str(env_dir))
    assert HmsTauDEM.find_taudem_fast(search_paths=[search_dir]) == (env_dir / "taudem-fast.exe").resolve()
    assert HmsTauDEM.find_taudem_fast(explicit_dir, search_paths=[search_dir]) == (
        explicit_dir / "taudem-fast.exe"
    ).resolve()

    # A named location without the binary is reported instead of falling through to later locations.
    monkeypatch.setenv(HmsTauDEM.TAUDEM_FAST_ENV_VAR, str(tmp_path / "absent" / "taudem-fast.exe"))
    assert HmsTauDEM.find_taudem_fast(search_paths=[search_dir]) is None
    selection = HmsTauDEM.resolve_engine("pitremove", search_paths=[search_dir])
    assert selection["engine"] == "taudem" and "TAUDEM_FAST_EXE does not name" in selection["reason"]


def test_installed_package_follows_search_paths_and_precedes_path(tmp_path, monkeypatch):
    package_exe = tmp_path / "pkg" / "taudem-fast.exe"
    path_exe = tmp_path / "path" / "taudem-fast.exe"
    search_dir = tmp_path / "search"
    for exe in (package_exe, path_exe, search_dir / "taudem-fast.exe"):
        exe.parent.mkdir()
        exe.write_bytes(b"")
    monkeypatch.setattr(HmsTauDEM, "_installed_taudem_fast", staticmethod(lambda: package_exe.resolve()))
    monkeypatch.setattr(HmsTauDEM, "_which_taudem_fast", staticmethod(lambda: path_exe.resolve()))

    assert HmsTauDEM._resolve_taudem_fast(None, [search_dir]) == (
        (search_dir / "taudem-fast.exe").resolve(), "search_paths")
    assert HmsTauDEM._resolve_taudem_fast(None, None) == (package_exe.resolve(), "taudem-fast package")
    monkeypatch.setattr(HmsTauDEM, "_installed_taudem_fast", staticmethod(lambda: None))
    assert HmsTauDEM._resolve_taudem_fast(None, None) == (path_exe.resolve(), "PATH")


def test_installed_package_is_located_from_its_record_without_import(tmp_path, monkeypatch):
    import sys

    module = sys.modules[HmsTauDEM.__module__]

    exe = tmp_path / "Scripts" / "taudem-fast.exe"
    exe.parent.mkdir()
    exe.write_bytes(b"")

    class Record:
        def __init__(self, path):
            self.name, self._path = path.name, path

        def locate(self):
            return self._path

    class Dist:
        files = [Record(tmp_path / "taudem_fast" / "__init__.py"), Record(exe)]

    monkeypatch.undo()  # drop the autouse stub so the real lookup runs
    monkeypatch.setattr(module, "distribution", lambda name: Dist() if name == "taudem-fast" else None)
    assert HmsTauDEM._installed_taudem_fast() == exe.resolve()
    assert "taudem_fast" not in sys.modules

    def missing(name):
        raise module.PackageNotFoundError(name)

    monkeypatch.setattr(module, "distribution", missing)
    assert HmsTauDEM._installed_taudem_fast() is None


def test_standard_delineation_runs_ported_steps_on_taudem_fast(tmp_path):
    tools_dir = _create_fake_taudem_tools(tmp_path)
    fast = _create_fake_taudem_fast(tmp_path)
    dem_path, outlet_path = _prepared_inputs(tmp_path)

    result = HmsTauDEM.run_standard_delineation(
        workspace_root=tmp_path / "study",
        dem_path=dem_path,
        outlet_path=outlet_path,
        threshold_value=5000,
        run_name="mixed",
        include_gridnet=True,
        search_paths=[tools_dir],
        mpi_processes=2,
        taudem_fast_path=fast,
    )

    assert result["status"] == "completed"
    manifest = result["manifest"]
    engines = {step["step"]: step["engine"] for step in manifest["steps"]}
    assert engines == {
        "pitremove": "taudem-fast",
        "d8flowdir": "taudem-fast",
        "aread8": "taudem-fast",
        "threshold": "taudem-fast",
        "moveoutletstostrm": "taudem",
        "streamnet": "taudem",
        "gridnet": "taudem",
    }
    assert manifest["environment"]["engines"] == engines
    assert manifest["environment"]["taudem_fast"]["version"] == "taudem-fast 0.1.0"
    assert manifest["inputs"]["engine"] == "auto"
    mpiexec_name = "mpiexec.cmd" if os.name == "nt" else "mpiexec"
    for step in manifest["steps"]:
        if step["engine"] == "taudem-fast":
            # One process, no MPI launcher, subcommand after the executable.
            assert step["command"][0] == str(fast.resolve())
            assert step["command"][1] == step["step"]
            assert "-n" not in step["command"]
        else:
            assert step["command"][0].endswith(mpiexec_name)
            assert step["command"][1:3] == ["-n", "2"]
    assert (result["run_root"] / "sd8.tif").read_text(encoding="utf-8").startswith("taudem-fast d8flowdir")
    assert "does not support -o" in manifest["environment"]["engine_reasons"]["streamnet"]


def test_standard_delineation_engine_taudem_keeps_cpp(tmp_path):
    tools_dir = _create_fake_taudem_tools(tmp_path)
    fast = _create_fake_taudem_fast(tmp_path)
    dem_path, outlet_path = _prepared_inputs(tmp_path)

    result = HmsTauDEM.run_standard_delineation(
        workspace_root=tmp_path / "study",
        dem_path=dem_path,
        outlet_path=outlet_path,
        threshold_value=5000,
        search_paths=[tools_dir],
        taudem_fast_path=fast,
        engine="taudem",
    )

    assert result["status"] == "completed"
    assert {step["engine"] for step in result["steps"]} == {"taudem"}


def test_standard_delineation_engine_taudem_fast_refuses_cpp_steps(tmp_path):
    tools_dir = _create_fake_taudem_tools(tmp_path)
    fast = _create_fake_taudem_fast(tmp_path)
    dem_path, outlet_path = _prepared_inputs(tmp_path)

    result = HmsTauDEM.run_standard_delineation(
        workspace_root=tmp_path / "study",
        dem_path=dem_path,
        outlet_path=outlet_path,
        threshold_value=5000,
        search_paths=[tools_dir],
        taudem_fast_path=fast,
        engine="taudem-fast",
    )

    assert result["status"] == "failed"
    assert result["environment"]["missing_tools"] == ["moveoutletstostrm", "streamnet"]
    assert result["steps"][-1]["step"] == "environment_validation"
    assert "moveoutletstostrm" in result["steps"][-1]["error"]
    assert not (result["run_root"] / "fel.tif").exists()


def test_streamnet_on_taudem_fast_emulates_mpi_ranks(tmp_path):
    fast = _create_fake_taudem_fast(tmp_path)
    run_root = tmp_path / "run"
    run_root.mkdir()
    outputs = {name: run_root / f"{name}.out" for name in ("ord", "tree", "coord", "net", "w")}

    step = HmsTauDEM._run_step(
        "streamnet",
        [
            "-fel", run_root / "fel.tif", "-p", run_root / "p.tif", "-ad8", run_root / "ad8.tif",
            "-src", run_root / "src.tif", "-ord", outputs["ord"], "-tree", outputs["tree"],
            "-coord", outputs["coord"], "-net", outputs["net"], "-w", outputs["w"],
        ],
        run_root=run_root,
        expected_outputs=outputs,
        mpi_processes=3,
        taudem_fast_path=fast,
    )

    assert step["status"] == "completed", step["error"]
    assert step["engine"] == "taudem-fast"
    assert step["command"][-2:] == ["--emulate-ranks", "3"]


def test_aread8_with_outlets_runs_on_cpp(tmp_path):
    tools_dir = _create_fake_taudem_tools(tmp_path)
    fast = _create_fake_taudem_fast(tmp_path)
    run_root = tmp_path / "run"
    run_root.mkdir()

    step = HmsTauDEM.aread8(
        run_root / "p.tif",
        run_root / "ad8.tif",
        outlet_path=run_root / "outlets.shp",
        run_root=run_root,
        search_paths=[tools_dir],
        taudem_fast_path=fast,
    )

    assert step["status"] == "completed"
    assert step["engine"] == "taudem"
    assert "does not support -o" in step["engine_reason"]
