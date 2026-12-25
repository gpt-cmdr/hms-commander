"""Record the inputs and completion state of the calibration examples."""

from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
from importlib.metadata import version as installed_version
import json
from pathlib import Path
import platform
import subprocess

import hms_commander
from hms_commander import HmsCalibration, HmsExamples
from hms_commander._parsing import HmsFileParser
from hms_commander.dss.core import DssCore


def _digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _revision(root):
    if not (root / ".git").exists():
        return None
    try:
        return subprocess.check_output(
            ["git", "rev-parse", "--verify", "HEAD"], cwd=root, timeout=10,
            text=True, stderr=subprocess.DEVNULL,
        ).strip()
    except (OSError, subprocess.SubprocessError):
        return None


def _engine_files(backend):
    """Hash the selected DSS implementation before and after each study."""
    files = {}
    if backend in ("native", "shadow"):
        from hms_commander.dss._backend import import_native

        package = Path(import_native().__file__).resolve().parent
        for path in sorted(package.rglob("*")):
            if path.is_file() and "__pycache__" not in path.parts:
                files["native/" + path.relative_to(package).as_posix()] = _digest(path)
    if backend in ("java", "shadow"):
        jars = Path(DssCore._ensure_monolith().jar_dir)
        for path in sorted(jars.rglob("*.jar")):
            files["java/" + path.relative_to(jars).as_posix()] = _digest(path)
    return files


def _installation_files(home):
    java = "jre/bin/java.exe" if (home / "jre/bin/java.exe").is_file() else "jre/bin/java"
    required = ("hms.jar", java, "samples.zip")
    runtime = ("bin/javaHeclib.dll", "jre/release", "jre/bin/server/jvm.dll", "jre/lib/modules")
    return {
        name: _digest(home / name)
        for name in (*required, *runtime)
        if name in required or (home / name).is_file()
    }


def _inputs(script, installs):
    package = Path(hms_commander.__file__).resolve().parent
    sources = {
        path.relative_to(package).as_posix(): _digest(path)
        for path in sorted(package.rglob("*.py"))
    }
    backend = DssCore.get_backend()
    return {
        "script": script.name,
        "script_sha256": _digest(script),
        "recorder_sha256": _digest(Path(__file__)),
        "example_commit": _revision(script.parent.parent),
        "package_commit": _revision(package.parent),
        "package_version": hms_commander.__version__,
        "package_sources": sources,
        "python": platform.python_version(),
        "backend": backend,
        "dss_files": _engine_files(backend) if installs else {},
        "fast_dss_version": (
            installed_version("ras-commander-fast-dss")
            if backend in ("native", "shadow") else None
        ),
        "installations": {
            version: _installation_files(home)
            for version, home in installs.items()
        },
    }


def _write(path, data):
    with path.open("x", encoding="utf-8") as stream:
        json.dump(data, stream, indent=2, allow_nan=False)


@contextmanager
def calibration_study(root, script, versions, design):
    """Create a fresh output tree and record input and output identities."""
    script = Path(script).resolve()
    installs = {v: HmsExamples.get_install_path(v) for v in versions}
    inputs = _inputs(script, installs)
    root.mkdir(parents=True, exist_ok=False)
    _write(root / "study.json", {
        "started_utc": datetime.now(timezone.utc).isoformat(),
        "design": design,
        "inputs": inputs,
    })
    status = "failed"
    try:
        yield
        if _inputs(script, installs) != inputs:
            raise RuntimeError("Study inputs changed during computation")
        status = "complete"
    finally:
        outcome = root / "outcome.json"
        try:
            lines = [
                f"{_digest(path)}  {path.relative_to(root).as_posix()}\n"
                for path in sorted(root.rglob("*")) if path.is_file()
            ]
        except Exception:
            status = "failed"
            raise
        finally:
            _write(outcome, {
                "ended_utc": datetime.now(timezone.utc).isoformat(),
                "status": status,
            })
        lines.append(f"{_digest(outcome)}  outcome.json\n")
        pending = root / "SHA256SUMS.tmp"
        with pending.open("x", encoding="utf-8", newline="\n") as stream:
            stream.writelines(lines)
        pending.replace(root / "SHA256SUMS.txt")


@contextmanager
def preserve_basin_inventory(basin):
    """Reject sample runs that lose subbasins or observed gages during HMS save."""
    def inventory():
        content = HmsFileParser.read_file(basin)
        names = set(HmsFileParser.parse_blocks(content, "(?m)^Subbasin"))
        gages = HmsCalibration.get_observed_gages(basin)
        if not names or not gages:
            raise ValueError(f"Incomplete calibration basin: {basin}")
        return names, gages

    before = inventory()
    yield
    if inventory() != before:
        raise ValueError(f"Subbasins or observed gages changed during computation: {basin}")
