"""Real-engine parity: taudem-fast against C++ TauDEM through HmsTauDEM.

Opt-in. The repository has no DEM fixture, so set ``TAUDEM_PARITY_DEM`` to a real
projected DEM (for example ``Input/Base/logan.tif`` from
https://github.com/dtarb/TauDEM-Test-Data) and, for the standard delineation,
``TAUDEM_PARITY_OUTLETS`` to an outlet point file for it
(``Input/Base/OutletstoMove.shp``). Both engines must be installed: taudem-fast
on ``PATH`` or via ``TAUDEM_FAST_EXE``, and the C++ TauDEM tools where
``HmsTauDEM.find_executable`` finds them.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from hms_commander import HmsTauDEM

rasterio = pytest.importorskip("rasterio")
np = pytest.importorskip("numpy")

DEM = os.environ.get("TAUDEM_PARITY_DEM")
OUTLETS = os.environ.get("TAUDEM_PARITY_OUTLETS")
FAST = HmsTauDEM.find_taudem_fast()
CPP_READY = all(HmsTauDEM.find_executable(tool) for tool in HmsTauDEM.STANDARD_STEP_ORDER)

pytestmark = [
    pytest.mark.skipif(not DEM, reason="set TAUDEM_PARITY_DEM to a real DEM"),
    pytest.mark.skipif(FAST is None, reason="taudem-fast is not installed"),
    pytest.mark.skipif(not CPP_READY, reason="C++ TauDEM is not installed"),
]


def _assert_rasters_identical(left: Path, right: Path) -> None:
    with rasterio.open(left) as a, rasterio.open(right) as b:
        assert a.dtypes == b.dtypes, left.name
        assert a.nodata == b.nodata, left.name
        assert a.transform == b.transform, left.name
        assert np.array_equal(a.read(1), b.read(1), equal_nan=a.dtypes[0].startswith("float")), left.name


def _ported_chain(run_root: Path, engine: str) -> list:
    run_root.mkdir(parents=True)
    common = {"run_root": run_root, "engine": engine}
    p = lambda name: run_root / name  # noqa: E731
    return [
        HmsTauDEM.pitremove(DEM, p("fel.tif"), **common),
        HmsTauDEM.d8flowdir(p("fel.tif"), p("p.tif"), p("sd8.tif"), **common),
        HmsTauDEM.aread8(p("p.tif"), p("ad8.tif"), **common),
        HmsTauDEM.threshold(p("ad8.tif"), p("src.tif"), 100, **common),
    ]


def test_ported_tools_match_cpp_taudem(tmp_path):
    fast_steps = _ported_chain(tmp_path / "fast", "taudem-fast")
    cpp_steps = _ported_chain(tmp_path / "cpp", "taudem")

    assert [s["status"] for s in fast_steps + cpp_steps] == ["completed"] * 8
    assert {s["engine"] for s in fast_steps} == {"taudem-fast"}
    assert {s["engine"] for s in cpp_steps} == {"taudem"}
    for name in ("fel.tif", "p.tif", "sd8.tif", "ad8.tif", "src.tif"):
        _assert_rasters_identical(tmp_path / "fast" / name, tmp_path / "cpp" / name)


@pytest.mark.skipif(not OUTLETS, reason="set TAUDEM_PARITY_OUTLETS for the standard delineation")
def test_standard_delineation_auto_matches_cpp_taudem(tmp_path):
    runs = {}
    for engine in ("auto", "taudem"):
        runs[engine] = HmsTauDEM.run_standard_delineation(
            workspace_root=tmp_path / engine,
            dem_path=DEM,
            outlet_path=OUTLETS,
            threshold_value=100,
            max_move_distance=50,
            engine=engine,
        )
        assert runs[engine]["status"] == "completed", runs[engine]["steps"][-1]["error"]

    auto_engines = {step["step"]: step["engine"] for step in runs["auto"]["steps"]}
    assert auto_engines["pitremove"] == auto_engines["threshold"] == "taudem-fast"
    assert auto_engines["moveoutletstostrm"] == auto_engines["streamnet"] == "taudem"

    auto_root, cpp_root = runs["auto"]["run_root"], runs["taudem"]["run_root"]
    for name in ("fel.tif", "p.tif", "sd8.tif", "ad8.tif", "src.tif", "ord.tif", "w.tif"):
        _assert_rasters_identical(auto_root / name, cpp_root / name)
    for name in ("tree.dat", "coord.dat"):
        assert (auto_root / name).read_bytes() == (cpp_root / name).read_bytes(), name
