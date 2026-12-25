"""hms-commander requests the native DSS engine, its default DSS backend, only where the
engine publishes wheels.

ras-commander-fast-dss ships abi3 wheels for CPython on Windows AMD64 and Linux
x86_64/aarch64 in every release of the range. macOS arm64/x86_64 wheels exist in 0.3.0 but
not in 0.1.2 or 0.2.0, so macOS has its own requirement with a 0.3.0 floor. The engine is a
core dependency whose markers must match, so pip does not build the Rust sdist. The ``dss``
extra keeps the Java backend's dependencies.
"""
from pathlib import Path

import pytest

from hms_commander.dss import _backend

tomllib = pytest.importorskip("tomllib")
markers = pytest.importorskip("packaging.markers")
requirements = pytest.importorskip("packaging.requirements")

PYPROJECT = Path(__file__).resolve().parents[1] / "pyproject.toml"


def _project():
    return tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))["project"]


def _engine_requirements(env):
    """The core engine requirements that apply in ``env``."""
    reqs = [requirements.Requirement(r) for r in _project()["dependencies"]]
    return [r for r in reqs
            if r.name == "ras-commander-fast-dss" and r.marker.evaluate(env)]


def _env(system, machine, impl="CPython"):
    return {"platform_system": system, "platform_machine": machine,
            "platform_python_implementation": impl}


def test_engine_is_a_core_dependency_not_an_extra():
    core = [requirements.Requirement(r) for r in _project()["dependencies"]]
    engine = [r for r in core if r.name == "ras-commander-fast-dss"]
    assert len(engine) == 2  # Windows/Linux and macOS
    assert all(r.extras == set() for r in engine)
    for extra, reqs in _project()["optional-dependencies"].items():
        names = [requirements.Requirement(r).name for r in reqs]
        assert "ras-commander-fast-dss" not in names, extra
    dss = [requirements.Requirement(r).name for r in _project()["optional-dependencies"]["dss"]]
    assert "pyjnius" in dss


WIDE = ">=0.1.2,<0.4"
MACOS = ">=0.3.0,<0.4"


@pytest.mark.parametrize("env, expected", [
    (_env("Windows", "AMD64"), WIDE),
    (_env("Linux", "x86_64"), WIDE),
    (_env("Linux", "aarch64"), WIDE),
    (_env("Darwin", "arm64"), MACOS),
    (_env("Darwin", "x86_64"), MACOS),
    (_env("Windows", "ARM64"), None),
    (_env("Linux", "x86_64", impl="PyPy"), None),
    (_env("Darwin", "arm64", impl="PyPy"), None),
])
def test_engine_requirement_matches_published_wheels(env, expected):
    found = _engine_requirements(env)
    if expected is None:
        assert found == []
        return
    assert len(found) == 1  # the markers do not overlap
    assert found[0].specifier == requirements.SpecifierSet(expected)


def test_engine_range_bounds():
    (wide,) = _engine_requirements(_env("Windows", "AMD64"))
    assert [v for v in ("0.1.0", "0.1.1", "0.1.2", "0.1.3", "0.2.0", "0.3.0", "0.4.0")
            if wide.specifier.contains(v)] == ["0.1.2", "0.1.3", "0.2.0", "0.3.0"]


@pytest.mark.parametrize("machine", ["arm64", "x86_64"])
def test_macos_never_selects_a_release_without_macos_wheels(machine):
    (macos,) = _engine_requirements(_env("Darwin", machine))
    assert not any(macos.specifier.contains(v) for v in ("0.1.1", "0.1.2", "0.2.0"))
    assert macos.specifier.contains("0.3.0")


def test_install_messages_state_the_core_range():
    stated = requirements.Requirement(_backend.ENGINE_REQUIREMENT)
    (wide,) = _engine_requirements(_env("Windows", "AMD64"))
    assert (stated.name, stated.specifier) == (wide.name, wide.specifier)
    for message in (_backend.NATIVE_WRITES_GATE_MESSAGE, _backend.NATIVE_GRIDDED_GATE_MESSAGE):
        assert f'pip install -U "{_backend.ENGINE_REQUIREMENT}"' in message
