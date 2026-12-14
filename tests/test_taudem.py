"""Tests for the direct TauDEM CLI wrapper."""

from __future__ import annotations

import json
import os
import struct
import sys
from pathlib import Path

import pytest

from hms_commander import HmsTauDEM


@pytest.fixture(autouse=True)
def _no_installed_taudem_fast(monkeypatch):
    """Keep a taudem-fast installed on this machine out of the fake-tool tests."""
    monkeypatch.delenv(HmsTauDEM.TAUDEM_FAST_ENV_VAR, raising=False)
    monkeypatch.delenv(HmsTauDEM.TAUDEM_ENGINE_ENV_VAR, raising=False)
    monkeypatch.delenv("GDAL_GEOREF_SOURCES", raising=False)
    monkeypatch.delenv("GDAL_PAM_ENABLED", raising=False)
    monkeypatch.setattr(HmsTauDEM, "_installed_taudem_fast", staticmethod(lambda: None))
    monkeypatch.setattr(HmsTauDEM, "_which_taudem_fast", staticmethod(lambda: None))


def _geotiff_bytes(
    *, compression: int = 1, georeferenced: bool = True, bigtiff: bool = False, order: str = "<"
) -> bytes:
    """Return a valid 1x1 TIFF/BigTIFF header, first IFD, and GeoTIFF scale/tiepoint payloads."""
    entries: list[tuple[int, int, int, bytes | None]] = [
        (256, 4, 1, None),
        (257, 4, 1, None),
        (259, 3, compression, None),
    ]
    if georeferenced:
        scale_payload = struct.pack(order + "3d", 10.0, 10.0, 0.0)
        tie_payload = struct.pack(order + "6d", 0.0, 0.0, 0.0, 500000.0, 1800000.0, 0.0)
        entries.append((33550, 12, 3, scale_payload))
        entries.append((33922, 12, 6, tie_payload))
    mark = b"II" if order == "<" else b"MM"
    if bigtiff:
        header_size, count_size, entry_size, next_ifd_size = 16, 8, 20, 8
        out = bytearray(mark + struct.pack(order + "HHHQ", 43, 8, 0, header_size))
        out += struct.pack(order + "Q", len(entries))
    else:
        header_size, count_size, entry_size, next_ifd_size = 8, 2, 12, 4
        out = bytearray(mark + struct.pack(order + "HI", 42, header_size))
        out += struct.pack(order + "H", len(entries))
    data_offset = header_size + count_size + len(entries) * entry_size + next_ifd_size
    extra = bytearray()
    for tag, field_type, count_or_val, payload in entries:
        if payload is not None:
            val_offset = data_offset + len(extra)
            extra += payload
            if bigtiff:
                out += struct.pack(order + "HHQQ", tag, field_type, count_or_val, val_offset)
            else:
                out += struct.pack(order + "HHII", tag, field_type, count_or_val, val_offset)
        else:
            if bigtiff:
                packed = (
                    struct.pack(order + "H", count_or_val) + b"\0" * 6
                    if field_type == 3
                    else struct.pack(order + "Q", count_or_val)
                )
                out += struct.pack(order + "HHQ", tag, field_type, 1) + packed
            else:
                packed = (
                    struct.pack(order + "H", count_or_val) + b"\0" * 2
                    if field_type == 3
                    else struct.pack(order + "I", count_or_val)
                )
                out += struct.pack(order + "HHI", tag, field_type, 1) + packed
    out += struct.pack(order + ("Q" if bigtiff else "I"), 0)
    out += extra
    return bytes(out)


def _create_fake_taudem_fast(tmp_path: Path) -> Path:
    """Create a fake taudem-fast executable that writes its output flags' files."""
    tools_dir = tmp_path / "fake_taudem_fast"
    tools_dir.mkdir(parents=True, exist_ok=True)
    runner = tools_dir / "fake_taudem_fast.py"
    runner.write_text(
        "\n".join(
            [
                "import os",
                "import sys",
                "from pathlib import Path",
                "",
                f"GEOTIFF = {_geotiff_bytes()!r}",
                "if sys.argv[1:] == ['--version']:",
                "    print('taudem-fast 0.1.0')",
                "    raise SystemExit(0)",
                "tool, args = sys.argv[1], sys.argv[2:]",
                "output_flags = {'-fel', '-p', '-sd8', '-ad8', '-src', '-ord', '-tree', '-coord', '-net', '-w',",
                "                '-ang', '-slp'}",
                "inputs = {'pitremove': '-z', 'd8flowdir': '-fel', 'aread8': '-p', 'threshold': '-ssa',",
                "          'streamnet': '-src', 'dinfflowdir': '-fel'}",
                "print('RAYON_NUM_THREADS=' + os.environ.get('RAYON_NUM_THREADS', ''))",
                "for index, arg in enumerate(args[:-1]):",
                "    if arg in output_flags and arg != inputs.get(tool):",
                "        if tool == 'streamnet' and arg in {'-fel', '-p', '-ad8'}:",
                "            continue",
                "        Path(args[index + 1]).write_bytes(GEOTIFF + f'taudem-fast {tool}:{arg}'.encode())",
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
                "    '-ord', '-tree', '-coord', '-net', '-w', '-plen', '-tlen', '-gord', '-ang', '-slp', '-dd'",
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
        "dinfflowdir",
        "dinfdistdown",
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
    dem_path.write_bytes(_geotiff_bytes())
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
    dem_path.write_bytes(_geotiff_bytes())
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
    dem_path.write_bytes(_geotiff_bytes())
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
    dem_path.write_bytes(_geotiff_bytes())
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
    assert (result["run_root"] / "sd8.tif").read_bytes().endswith(b"taudem-fast d8flowdir:-sd8")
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


# --- dinfflowdir / dinfdistdown wrappers (gpt-cmdr/hms-commander#64) ---------------------------


def test_dinfflowdir_runs_on_taudem_fast_in_auto(tmp_path):
    fast = _create_fake_taudem_fast(tmp_path)
    run_root = tmp_path / "run"
    run_root.mkdir()
    fel = run_root / "fel.tif"
    fel.write_bytes(_geotiff_bytes())

    step = HmsTauDEM.dinfflowdir(
        fel, run_root / "ang.tif", run_root / "slp.tif", run_root=run_root, taudem_fast_path=fast
    )

    assert step["status"] == "completed", step["error"]
    assert step["engine"] == "taudem-fast"
    assert step["command"][1:] == [
        "dinfflowdir", "-fel", str(fel), "-ang", str(run_root / "ang.tif"), "-slp", str(run_root / "slp.tif"),
    ]
    assert set(step["outputs"]) == {"ang", "slp"}


def test_dinfflowdir_runs_on_cpp_when_requested(tmp_path):
    tools_dir = _create_fake_taudem_tools(tmp_path)
    fast = _create_fake_taudem_fast(tmp_path)
    run_root = tmp_path / "run"
    run_root.mkdir()

    step = HmsTauDEM.dinfflowdir(
        run_root / "fel.tif", run_root / "ang.tif", run_root / "slp.tif",
        run_root=run_root, search_paths=[tools_dir], taudem_fast_path=fast, engine="taudem",
    )

    assert step["status"] == "completed", step["error"]
    assert step["engine"] == "taudem"
    assert Path(step["command"][0]).stem.lower() == "dinfflowdir"
    assert step["command"][1:] == [
        "-fel", str(run_root / "fel.tif"), "-ang", str(run_root / "ang.tif"), "-slp", str(run_root / "slp.tif"),
    ]


def test_dinfdistdown_builds_hand_command_and_stays_on_cpp(tmp_path):
    tools_dir = _create_fake_taudem_tools(tmp_path)
    fast = _create_fake_taudem_fast(tmp_path)
    run_root = tmp_path / "run"
    run_root.mkdir()
    paths = {name: run_root / f"{name}.tif" for name in ("ang", "fel", "src", "dd", "wg")}

    step = HmsTauDEM.dinfdistdown(
        paths["ang"], paths["fel"], paths["src"], paths["dd"],
        stat_method="min", dist_method="v", edge_contamination=False,
        run_root=run_root, search_paths=[tools_dir], taudem_fast_path=fast, mpi_processes=2,
    )

    assert step["status"] == "completed", step["error"]
    assert step["engine"] == "taudem"
    assert "not ported" in step["engine_reason"]
    assert step["command"][1:3] == ["-n", "2"]
    assert Path(step["command"][3]).stem.lower() == "dinfdistdown"
    assert step["command"][4:] == [
        "-ang", str(paths["ang"]), "-fel", str(paths["fel"]), "-src", str(paths["src"]),
        "-dd", str(paths["dd"]), "-m", "min", "v", "-nc",
    ]
    assert step["outputs"] == {"dd": str(paths["dd"])}

    # Weighted horizontal distance passes -wg.
    weighted = HmsTauDEM.dinfdistdown(
        paths["ang"], paths["fel"], paths["src"], run_root / "dd_w.tif",
        stat_method="ave", dist_method="h", weight_path=paths["wg"],
        run_root=run_root, search_paths=[tools_dir], taudem_fast_path=fast,
    )
    assert weighted["status"] == "completed", weighted["error"]
    assert "-wg" in weighted["command"] and str(paths["wg"]) in weighted["command"]


def test_dinfdistdown_defaults_and_taudem_fast_refusal(tmp_path):
    tools_dir = _create_fake_taudem_tools(tmp_path)
    fast = _create_fake_taudem_fast(tmp_path)
    run_root = tmp_path / "run"
    run_root.mkdir()
    args = ("a.tif", "f.tif", "s.tif", run_root / "dd.tif")

    default = HmsTauDEM.dinfdistdown(*args, run_root=run_root, search_paths=[tools_dir])
    assert default["command"][-2:] == ["ave", "h"] and "-nc" not in default["command"]

    forced = HmsTauDEM.dinfdistdown(*args, run_root=run_root, taudem_fast_path=fast, engine="taudem-fast")
    assert forced["status"] == "failed" and "not ported" in forced["error"]


# --- taudem-fast thread budget ------------------------------------------------------------------


def _fast_step(tmp_path, monkeypatch=None, **kwargs):
    fast = _create_fake_taudem_fast(tmp_path)
    run_root = tmp_path / "run"
    run_root.mkdir(exist_ok=True)
    step = HmsTauDEM.pitremove(
        run_root / "dem.tif", run_root / "fel.tif", run_root=run_root, taudem_fast_path=fast, **kwargs
    )
    assert step["status"] == "completed", step["error"]
    stdout = Path(step["stdout_log"]).read_text(encoding="utf-8")
    return step, stdout.splitlines()[0].split("=", 1)[1]


def test_threads_default_sets_nothing(tmp_path, monkeypatch):
    monkeypatch.delenv("RAYON_NUM_THREADS", raising=False)
    step, seen = _fast_step(tmp_path, mpi_processes=4)
    assert seen == ""
    assert step["threads"] is None


@pytest.mark.parametrize("threads, mpi, expected", [(3, None, "3"), (3, 8, "3"), ("mpi_processes", 4, "4")])
def test_threads_set_rayon_for_taudem_fast(tmp_path, monkeypatch, threads, mpi, expected):
    monkeypatch.delenv("RAYON_NUM_THREADS", raising=False)
    step, seen = _fast_step(tmp_path, threads=threads, mpi_processes=mpi)
    assert seen == expected
    assert step["threads"] == int(expected)


def test_threads_never_override_caller_rayon(tmp_path, monkeypatch):
    monkeypatch.setenv("RAYON_NUM_THREADS", "5")
    step, seen = _fast_step(tmp_path, threads=2)
    assert seen == "5" and step["threads"] is None and "set by the caller" in step["threads_source"]

    monkeypatch.delenv("RAYON_NUM_THREADS")
    step, seen = _fast_step(tmp_path, threads="mpi_processes", mpi_processes=4, env={"RAYON_NUM_THREADS": "6"})
    assert seen == "6" and step["threads"] is None


def test_threads_mpi_mapping_without_processes_and_invalid_values(tmp_path, monkeypatch):
    monkeypatch.delenv("RAYON_NUM_THREADS", raising=False)
    step, seen = _fast_step(tmp_path, threads="mpi_processes")
    assert seen == "" and step["threads"] is None
    for bad in (0, -1, True, "all"):
        with pytest.raises(ValueError, match="threads="):
            HmsTauDEM._taudem_fast_threads(bad, None, None)


def test_threads_reach_standard_delineation_fast_steps_only(tmp_path, monkeypatch):
    monkeypatch.delenv("RAYON_NUM_THREADS", raising=False)
    tools_dir = _create_fake_taudem_tools(tmp_path)
    fast = _create_fake_taudem_fast(tmp_path)
    dem_path, outlet_path = _prepared_inputs(tmp_path)

    result = HmsTauDEM.run_standard_delineation(
        workspace_root=tmp_path / "study", dem_path=dem_path, outlet_path=outlet_path, threshold_value=5000,
        search_paths=[tools_dir], taudem_fast_path=fast, mpi_processes=2, threads="mpi_processes",
    )

    assert result["status"] == "completed"
    assert result["manifest"]["inputs"]["threads"] == "mpi_processes"
    for step in result["steps"]:
        if step["engine"] == "taudem-fast":
            assert step["threads"] == 2
            assert "RAYON_NUM_THREADS=2" in Path(step["stdout_log"]).read_text(encoding="utf-8")
        else:
            assert "threads" not in step


# --- auto-mode input guard ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "kwargs",
    [
        {},
        {"compression": 5},
        {"compression": 8},
        {"compression": 32946},
        {"bigtiff": True},
        {"order": ">"},
        {"bigtiff": True, "order": ">", "compression": 5},
    ],
)
def test_input_guard_accepts_internal_georeferenced_geotiffs(tmp_path, kwargs):
    raster = tmp_path / "dem.tif"
    raster.write_bytes(_geotiff_bytes(**kwargs))
    assert HmsTauDEM.taudem_fast_input_incompatibility(raster) is None


def test_input_guard_rejects_inputs_taudem_fast_misreads(tmp_path):
    text = tmp_path / "text.tif"
    text.write_text("fake dem\n", encoding="utf-8")
    assert HmsTauDEM.taudem_fast_input_incompatibility(text) == "not a GeoTIFF"

    jpeg = tmp_path / "jpeg.tif"
    jpeg.write_bytes(_geotiff_bytes(compression=7))
    assert "compression 7" in HmsTauDEM.taudem_fast_input_incompatibility(jpeg)

    world = tmp_path / "world.tif"
    world.write_bytes(_geotiff_bytes(georeferenced=False))
    (tmp_path / "world.tfw").write_text("1\n0\n0\n-1\n100.5\n200.5\n", encoding="utf-8")
    reason = HmsTauDEM.taudem_fast_input_incompatibility(world)
    assert "not stored in the GeoTIFF" in reason and "world.tfw" in reason

    aux = tmp_path / "aux.tif"
    aux.write_bytes(_geotiff_bytes())
    (tmp_path / "aux.tif.aux.xml").write_text("<PAMDataset><Metadata/></PAMDataset>", encoding="utf-8")
    assert HmsTauDEM.taudem_fast_input_incompatibility(aux) is None  # statistics-only PAM is fine
    (tmp_path / "aux.tif.aux.xml").write_text(
        "<PAMDataset><GeoTransform>0, 1, 0, 0, 0, -1</GeoTransform></PAMDataset>", encoding="utf-8"
    )
    assert "aux.tif.aux.xml" in HmsTauDEM.taudem_fast_input_incompatibility(aux)


def test_auto_mode_falls_back_to_cpp_for_tfw_sidecar_input(tmp_path):
    fast = _create_fake_taudem_fast(tmp_path)
    fel = tmp_path / "fel.tif"
    fel.write_bytes(_geotiff_bytes(georeferenced=False))
    (tmp_path / "fel.tfw").write_text("1\n0\n0\n-1\n0.5\n0.5\n", encoding="utf-8")
    args = ["-fel", fel, "-ang", tmp_path / "ang.tif", "-slp", tmp_path / "slp.tif"]

    auto = HmsTauDEM.resolve_engine("dinfflowdir", args, taudem_fast_path=fast)
    assert auto["engine"] == "taudem" and auto["error"] is None
    assert auto["reason"].startswith("C++ TauDEM fallback: -fel fel.tif") and "fel.tfw" in auto["reason"]

    # Relative inputs resolve against working_dir (the step's run folder).
    relative = ["-fel", "fel.tif", "-ang", "ang.tif", "-slp", "slp.tif"]
    assert HmsTauDEM.resolve_engine("dinfflowdir", relative, taudem_fast_path=fast, working_dir=tmp_path)[
        "engine"] == "taudem"

    # Explicit taudem-fast and check_inputs=False keep the previous behaviour.
    assert HmsTauDEM.resolve_engine("dinfflowdir", args, taudem_fast_path=fast, engine="taudem-fast")[
        "engine"] == "taudem-fast"
    assert HmsTauDEM.resolve_engine("dinfflowdir", args, taudem_fast_path=fast, check_inputs=False)[
        "engine"] == "taudem-fast"

    # Inputs that do not exist yet (planned outputs of earlier steps) are not checked.
    planned = ["-fel", tmp_path / "later.tif", "-ang", "a.tif", "-slp", "s.tif"]
    assert HmsTauDEM.resolve_engine("dinfflowdir", planned, taudem_fast_path=fast)["engine"] == "taudem-fast"


def test_standard_delineation_reports_guard_fallback(tmp_path):
    tools_dir = _create_fake_taudem_tools(tmp_path)
    fast = _create_fake_taudem_fast(tmp_path)
    dem_path, outlet_path = _prepared_inputs(tmp_path)
    dem_path.write_bytes(_geotiff_bytes(georeferenced=False))
    dem_path.with_suffix(".tfw").write_text("1\n0\n0\n-1\n0.5\n0.5\n", encoding="utf-8")

    result = HmsTauDEM.run_standard_delineation(
        workspace_root=tmp_path / "study", dem_path=dem_path, outlet_path=outlet_path, threshold_value=5000,
        search_paths=[tools_dir], taudem_fast_path=fast,
    )

    assert result["status"] == "completed"
    pitremove = result["report"]["step_engines"]["pitremove"]
    assert pitremove["engine"] == "taudem"
    assert "dem.tfw" in pitremove["reason"]
    saved = json.loads((result["run_root"] / "taudem_run_report.json").read_text(encoding="utf-8"))
    assert saved["step_engines"]["pitremove"] == pitremove


def test_input_guard_matches_gdal_on_real_rasters(tmp_path):
    """The guard agrees with GDAL about where the georeferencing lives (opt-in: needs rasterio)."""
    rasterio = pytest.importorskip("rasterio")
    from rasterio.transform import from_origin

    import numpy as np

    data = np.ones((4, 4), dtype="float32")
    transform = from_origin(1000.0, 2000.0, 10.0, 10.0)
    profile = {"driver": "GTiff", "height": 4, "width": 4, "count": 1, "dtype": "float32"}

    internal = tmp_path / "internal.tif"
    with rasterio.open(internal, "w", crs="EPSG:26916", transform=transform, compress="lzw", **profile) as dst:
        dst.write(data, 1)

    sidecar = tmp_path / "sidecar.tif"
    with rasterio.open(sidecar, "w", TFW="YES", PROFILE="BASELINE", transform=transform, **profile) as dst:
        dst.write(data, 1)
    assert sidecar.with_suffix(".tfw").is_file()

    with rasterio.open(sidecar) as gdal_view, rasterio.open(sidecar, GEOREF_SOURCES="INTERNAL") as tags_only:
        assert gdal_view.transform == transform and tags_only.transform != transform

    assert HmsTauDEM.taudem_fast_input_incompatibility(internal) is None
    assert "sidecar.tfw" in HmsTauDEM.taudem_fast_input_incompatibility(sidecar)

    # Lowercase <geotransform> in real PAM .aux.xml is honored by GDAL and must trigger fallback.
    pam_target = tmp_path / "pam_lower.tif"
    with rasterio.open(pam_target, "w", crs="EPSG:26916", transform=transform, compress="lzw", **profile) as dst:
        dst.write(data, 1)
    (tmp_path / "pam_lower.tif.aux.xml").write_text(
        "<PAMDataset><geotransform>400000, 12, 0, 1700000, 0, -12</geotransform></PAMDataset>",
        encoding="utf-8",
    )
    with rasterio.open(pam_target) as gdal_pam:
        assert gdal_pam.transform == from_origin(400000.0, 1700000.0, 12.0, 12.0)
    assert "pam_lower.tif.aux.xml" in HmsTauDEM.taudem_fast_input_incompatibility(pam_target)


def test_input_guard_pam_xml_precision_and_gdal_georef_sources(tmp_path):
    tif = tmp_path / "dem.tif"
    tif.write_bytes(_geotiff_bytes())
    aux = tmp_path / "dem.tif.aux.xml"

    # Comments, similarly named elements, empty elements, and malformed XML must not false-trigger.
    for benign in (
        "<PAMDataset><!-- <GeoTransform>0, 1, 0, 0, 0, -1</GeoTransform> --></PAMDataset>",
        "<PAMDataset><GeoTransformExtra>0, 1, 0, 0, 0, -1</GeoTransformExtra></PAMDataset>",
        "<PAMDataset><GeoTransform>   </GeoTransform></PAMDataset>",
        "<PAMDataset><GeoTransform>not-valid-xml",
        '<?xml version="1.0" encoding="no-such-codec"?><PAMDataset><GeoTransform>0,1,0,0,0,-1</GeoTransform></PAMDataset>',
    ):
        aux.write_text(benign, encoding="utf-8")
        assert HmsTauDEM.taudem_fast_input_incompatibility(tif) is None

    # Case-insensitive lowercase, namespaced, and CPLAtof-tolerant PAM <GeoTransform> all trigger fallback.
    for override_xml in (
        "<PAMDataset><geotransform>400000, 12, 0, 1700000, 0, -12</geotransform></PAMDataset>",
        "<PAMDataset xmlns='urn:probe'><geotransform>400000, 12, 0, 1700000, 0, -12</geotransform></PAMDataset>",
        "<PAMDataset><geotransform>400000junk, 12, 0, 1700000, 0, -12</geotransform></PAMDataset>",
    ):
        aux.write_text(override_xml, encoding="utf-8")
        assert "dem.tif.aux.xml" in HmsTauDEM.taudem_fast_input_incompatibility(tif)
    # GDAL_GEOREF_SOURCES=INTERNAL or exact GDAL_PAM_ENABLED=NO suppresses PAM override,
    # whereas padded " NO " does NOT disable PAM in GDAL CPLTestBool and must still trigger fallback.
    assert HmsTauDEM.taudem_fast_input_incompatibility(tif, env={"GDAL_GEOREF_SOURCES": "INTERNAL"}) is None
    assert HmsTauDEM.taudem_fast_input_incompatibility(tif, env={"GDAL_PAM_ENABLED": "NO"}) is None
    assert "dem.tif.aux.xml" in HmsTauDEM.taudem_fast_input_incompatibility(tif, env={"GDAL_PAM_ENABLED": " NO "})
    aux.unlink()

    # Empty GDAL_GEOREF_SOURCES="" or leading-space " INTERNAL,WORLDFILE" disables INTERNAL in GDAL -> fallback.
    assert HmsTauDEM.taudem_fast_input_incompatibility(tif, env={"GDAL_GEOREF_SOURCES": ""}) is not None
    assert HmsTauDEM.taudem_fast_input_incompatibility(tif, env={"GDAL_GEOREF_SOURCES": " INTERNAL,WORLDFILE"}) is not None

    # GDAL_GEOREF_SOURCES=WORLDFILE,INTERNAL makes a .tfw or full-extension .tiffw authoritative even with internal tags.
    (tmp_path / "dem.tfw").write_text("12\n0\n0\n-12\n400006\n1699994\n", encoding="utf-8")
    assert HmsTauDEM.taudem_fast_input_incompatibility(tif) is None
    problem = HmsTauDEM.taudem_fast_input_incompatibility(
        tif, env={"GDAL_GEOREF_SOURCES": "WORLDFILE,INTERNAL"}
    )
    assert problem is not None and "dem.tfw" in problem
    # Excluding INTERNAL altogether always triggers fallback.
    assert HmsTauDEM.taudem_fast_input_incompatibility(tif, env={"GDAL_GEOREF_SOURCES": "WORLDFILE"}) is not None

    # Full-extension worldfile (extension.tiff + extension.tiffw) is also recognized.
    ext_tif = tmp_path / "extension.tiff"
    ext_tif.write_bytes(_geotiff_bytes())
    (tmp_path / "extension.tiffw").write_text("12\n0\n0\n-12\n400006\n1699994\n", encoding="utf-8")
    ext_problem = HmsTauDEM.taudem_fast_input_incompatibility(
        ext_tif, env={"GDAL_GEOREF_SOURCES": "WORLDFILE,INTERNAL"}
    )
    assert ext_problem is not None and "extension.tiffw" in ext_problem

    # Step execution fails clearly before launch when GDAL_GEOREF_SOURCES overrides/excludes INTERNAL.
    tools_dir = _create_fake_taudem_tools(tmp_path)
    fast = _create_fake_taudem_fast(tmp_path)
    run_root = tmp_path / "run_georef_fail"
    run_root.mkdir()
    for bad_env in (
        {"GDAL_GEOREF_SOURCES": ""},
        {"GDAL_GEOREF_SOURCES": " INTERNAL,WORLDFILE"},
        {"GDAL_GEOREF_SOURCES": "WORLDFILE,INTERNAL"},
    ):
        res = HmsTauDEM.dinfflowdir(
            ext_tif, run_root / "ang.tif", run_root / "slp.tif",
            run_root=run_root, search_paths=[tools_dir], taudem_fast_path=fast, env=bad_env,
        )
        assert res["status"] == "failed" and res["exit_code"] is None
        assert "GDAL_GEOREF_SOURCES" in (res["error"] or "")
        assert not (run_root / "ang.tif").exists() and not (run_root / "slp.tif").exists()

    # GDAL_GEOREF_SOURCES=INTERNAL,PAM on a TIFF without internal tags allows C++ fallback to read PAM.
    no_tags = tmp_path / "pam_only.tif"
    no_tags.write_bytes(_geotiff_bytes(georeferenced=False))
    (tmp_path / "pam_only.tif.aux.xml").write_text(
        "<PAMDataset><GeoTransform>400000, 12, 0, 1700000, 0, -12</GeoTransform></PAMDataset>",
        encoding="utf-8",
    )
    pam_fallback = HmsTauDEM.dinfflowdir(
        no_tags, run_root / "ang_pam.tif", run_root / "slp_pam.tif",
        run_root=run_root, search_paths=[tools_dir], taudem_fast_path=fast,
        env={"GDAL_GEOREF_SOURCES": "INTERNAL,PAM"},
    )
    assert pam_fallback["status"] == "completed", pam_fallback["error"]
    assert pam_fallback["engine"] == "taudem"

    # GDAL_GEOREF_SOURCES=INTERNAL,PAM on a PackBits TIFF WITH valid internal tags must fail before C++ launch.
    packbits_tif = tmp_path / "packbits_pam.tif"
    packbits_tif.write_bytes(_geotiff_bytes(compression=32773, georeferenced=True))
    (tmp_path / "packbits_pam.tif.aux.xml").write_text(
        "<PAMDataset><GeoTransform>400000, 12, 0, 1700000, 0, -12</GeoTransform></PAMDataset>",
        encoding="utf-8",
    )
    pb_res = HmsTauDEM.dinfflowdir(
        packbits_tif, run_root / "ang_pb.tif", run_root / "slp_pb.tif",
        run_root=run_root, search_paths=[tools_dir], taudem_fast_path=fast,
        env={"GDAL_GEOREF_SOURCES": "INTERNAL,PAM"},
    )
    assert pb_res["status"] == "failed" and pb_res["exit_code"] is None
    assert "INTERNAL ahead of PAM" in (pb_res["error"] or "")


def test_input_guard_rejects_malformed_tiff_and_bigtiff_headers(tmp_path):
    # BigTIFF with IFD offset outside signed int64 seek range must return a reason, never raise ValueError.
    huge_offset = tmp_path / "huge_offset.tif"
    huge_offset.write_bytes(b"II" + struct.pack("<HHHQ", 43, 8, 0, 2**63 + 16))
    assert HmsTauDEM.taudem_fast_input_incompatibility(huge_offset) is not None

    # Invalid BigTIFF offset-width field (4 instead of 8).
    bad_width = tmp_path / "bad_width.tif"
    bad_width.write_bytes(b"II" + struct.pack("<HHHQ", 43, 4, 0, 16) + b"\0" * 32)
    assert HmsTauDEM.taudem_fast_input_incompatibility(bad_width) is not None

    # Truncated IFD (declares 10 entries, file ends early).
    trunc = tmp_path / "trunc.tif"
    trunc.write_bytes(b"II" + struct.pack("<HIH", 42, 8, 10) + b"\0" * 24)
    assert HmsTauDEM.taudem_fast_input_incompatibility(trunc) is not None

    # Compression=0 must be rejected (not coerced to 1 via `or 1`).
    comp_zero = tmp_path / "comp0.tif"
    comp_zero.write_bytes(_geotiff_bytes(compression=0))
    assert "compression 0" in HmsTauDEM.taudem_fast_input_incompatibility(comp_zero).lower()

    # Duplicate compression tag, non-scalar compression, wrong type, zero-count ModelTransformationTag.
    dup_comp = tmp_path / "dup_comp.tif"
    dup_comp.write_bytes(
        b"II" + struct.pack("<HIH", 42, 8, 2)
        + struct.pack("<HHIH2x", 259, 3, 1, 1)
        + struct.pack("<HHIH2x", 259, 3, 1, 5)
        + struct.pack("<I", 0)
    )
    assert HmsTauDEM.taudem_fast_input_incompatibility(dup_comp) is not None

    zero_transform = tmp_path / "zero_transform.tif"
    zero_transform.write_bytes(
        b"II" + struct.pack("<HIH", 42, 8, 1)
        + struct.pack("<HHII", 34264, 12, 0, 0)
        + struct.pack("<I", 0)
    )
    assert HmsTauDEM.taudem_fast_input_incompatibility(zero_transform) is not None

    # Classic TIFF and BigTIFF ending right after IFD entries (missing 4-byte / 8-byte next-IFD pointer) must fail.
    scale_payload = struct.pack("<3d", 10.0, 10.0, 0.0)
    tie_payload = struct.pack("<6d", 0.0, 0.0, 0.0, 500000.0, 1800000.0, 0.0)
    # Place payloads before the IFD so the file ends right after the IFD entries without a next-IFD pointer.
    classic_no_next = bytearray(b"II" + struct.pack("<HI", 42, 8 + len(scale_payload) + len(tie_payload)))
    classic_no_next += scale_payload + tie_payload
    classic_no_next += struct.pack("<H", 3)
    classic_no_next += struct.pack("<HHIH2x", 259, 3, 1, 1)
    classic_no_next += struct.pack("<HHII", 33550, 12, 3, 8)
    classic_no_next += struct.pack("<HHII", 33922, 12, 6, 8 + len(scale_payload))
    no_next_path = tmp_path / "classic_no_next_ifd.tif"
    no_next_path.write_bytes(bytes(classic_no_next))
    assert "truncated" in HmsTauDEM.taudem_fast_input_incompatibility(no_next_path).lower()
    # Restoring the 4-byte zero next-IFD pointer makes it valid.
    no_next_path.write_bytes(bytes(classic_no_next) + struct.pack("<I", 0))
    assert HmsTauDEM.taudem_fast_input_incompatibility(no_next_path) is None

    big_no_next = bytearray(b"II" + struct.pack("<HHHQ", 43, 8, 0, 16 + len(scale_payload) + len(tie_payload)))
    big_no_next += scale_payload + tie_payload
    big_no_next += struct.pack("<Q", 3)
    big_no_next += struct.pack("<HHQH6x", 259, 3, 1, 1)
    big_no_next += struct.pack("<HHQQ", 33550, 12, 3, 16)
    big_no_next += struct.pack("<HHQQ", 33922, 12, 6, 16 + len(scale_payload))
    big_no_next_path = tmp_path / "big_no_next_ifd.tif"
    big_no_next_path.write_bytes(bytes(big_no_next))
    assert "truncated" in HmsTauDEM.taudem_fast_input_incompatibility(big_no_next_path).lower()
    big_no_next_path.write_bytes(bytes(big_no_next) + struct.pack("<Q", 0))
    assert HmsTauDEM.taudem_fast_input_incompatibility(big_no_next_path) is None


def test_dinfdistdown_validates_methods_and_options(tmp_path):
    base = dict(ang_path="a.tif", fel_path="f.tif", src_path="s.tif", dd_path="d.tif", run_root=tmp_path)
    with pytest.raises(ValueError, match="stat_method"):
        HmsTauDEM.dinfdistdown(**base, stat_method="mim")
    with pytest.raises(ValueError, match="dist_method"):
        HmsTauDEM.dinfdistdown(**base, dist_method="vertical")
    with pytest.raises(ValueError, match="weight_path"):
        HmsTauDEM.dinfdistdown(**base, weight_path="   ")
    with pytest.raises(ValueError, match="dist_method='v'"):
        HmsTauDEM.dinfdistdown(**base, dist_method="v", weight_path="w.tif")
    with pytest.raises(TypeError, match="edge_contamination"):
        HmsTauDEM.dinfdistdown(**base, edge_contamination="False")  # type: ignore[arg-type]


def test_relative_outputs_resolve_against_run_root_and_log_call_present(tmp_path):
    tools_dir = _create_fake_taudem_tools(tmp_path)
    fast = _create_fake_taudem_fast(tmp_path)
    run_root = tmp_path / "run_rel"
    run_root.mkdir()
    (run_root / "fel.tif").write_bytes(_geotiff_bytes())
    (run_root / "src.tif").write_bytes(_geotiff_bytes())

    dinf = HmsTauDEM.dinfflowdir("fel.tif", "ang.tif", "slp.tif", run_root=run_root, taudem_fast_path=fast)
    assert dinf["status"] == "completed"
    assert dinf["missing_outputs"] == []
    assert Path(dinf["outputs"]["ang"]) == run_root / "ang.tif"
    assert (run_root / "ang.tif").is_file() and (run_root / "slp.tif").is_file()

    dd = HmsTauDEM.dinfdistdown(
        "ang.tif", "fel.tif", "src.tif", "dd.tif",
        stat_method="min", dist_method="v", run_root=run_root, search_paths=[tools_dir],
    )
    assert dd["status"] == "completed"
    assert dd["missing_outputs"] == []
    assert Path(dd["outputs"]["dd"]) == run_root / "dd.tif"
    assert (run_root / "dd.tif").is_file()

    # HMS-API-04: both public wrappers carry @log_call.
    assert hasattr(HmsTauDEM.dinfflowdir, "__wrapped__")
    assert hasattr(HmsTauDEM.dinfdistdown, "__wrapped__")


def test_rayon_env_precedence_and_upfront_threads_validation(tmp_path, monkeypatch):
    fast = _create_fake_taudem_fast(tmp_path)
    run_root = tmp_path / "run_threads"
    run_root.mkdir()
    fel = run_root / "fel.tif"
    fel.write_bytes(_geotiff_bytes())

    # Invalid threads always raises even when RAYON_NUM_THREADS is already set.
    monkeypatch.setenv("RAYON_NUM_THREADS", "7")
    with pytest.raises(ValueError, match="threads="):
        HmsTauDEM.dinfflowdir(fel, run_root / "a0.tif", run_root / "s0.tif", run_root=run_root, taudem_fast_path=fast, threads=0)
    with pytest.raises(ValueError, match="threads="):
        HmsTauDEM.dinfflowdir(fel, run_root / "a0.tif", run_root / "s0.tif", run_root=run_root, taudem_fast_path=fast, threads=True)

    # Explicit empty string in env wins over inherited value and threads=3.
    res_empty = HmsTauDEM.dinfflowdir(
        fel, run_root / "a1.tif", run_root / "s1.tif", run_root=run_root,
        taudem_fast_path=fast, threads=3, env={"RAYON_NUM_THREADS": ""},
    )
    assert res_empty["status"] == "completed"
    assert res_empty["threads"] is None and "''" in res_empty["threads_source"]
    assert "RAYON_NUM_THREADS=\n" in Path(res_empty["stdout_log"]).read_text(encoding="utf-8")

    # Invalid threads in run_standard_delineation fails upfront before creating workspace or running steps.
    dem_path, outlet_path = _prepared_inputs(tmp_path)
    with pytest.raises(ValueError, match="threads="):
        HmsTauDEM.run_standard_delineation(
            workspace_root=tmp_path / "bad_threads_study", dem_path=dem_path, outlet_path=outlet_path,
            threshold_value=5000, threads=0,
        )
    assert not (tmp_path / "bad_threads_study").exists()
    if os.name == "nt":
        res_case = HmsTauDEM.dinfflowdir(
            fel, run_root / "a2.tif", run_root / "s2.tif", run_root=run_root,
            taudem_fast_path=fast, threads=3, env={"rayon_num_threads": "9"},
        )
        assert res_case["status"] == "completed"
        assert res_case["threads"] is None and "9" in res_case["threads_source"]
        assert "RAYON_NUM_THREADS=9\n" in Path(res_case["stdout_log"]).read_text(encoding="utf-8")


def test_standard_delineation_preflight_checks_initial_dem(tmp_path, monkeypatch):
    fast = _create_fake_taudem_fast(tmp_path)
    dem_path, outlet_path = _prepared_inputs(tmp_path)
    dem_path.write_bytes(_geotiff_bytes(georeferenced=False))
    dem_path.with_suffix(".tfw").write_text("1\n0\n0\n-1\n0.5\n0.5\n", encoding="utf-8")

    # Simulate an environment with taudem-fast only and no C++ TauDEM binaries.
    monkeypatch.setattr(HmsTauDEM, "find_executable", staticmethod(lambda *args, **kwargs: None))
    result = HmsTauDEM.run_standard_delineation(
        workspace_root=tmp_path / "study_preflight", dem_path=dem_path, outlet_path=outlet_path,
        threshold_value=5000, search_paths=[tmp_path / "empty_tools"], taudem_fast_path=fast,
    )
    assert result["status"] == "failed"
    env_plan = result["manifest"]["environment"]
    assert env_plan["available"] is False
    assert env_plan["engines"]["pitremove"] == "taudem"
    assert "pitremove" in env_plan["missing_tools"]
