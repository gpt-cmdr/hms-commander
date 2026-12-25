"""Backend selection, capability gates and shadow comparison for hms-commander DSS I/O.

``DssCore``, ``HmsDss`` and ``HmsDssGrid`` read and write DSS files through one of three
backends:

- ``"native"`` (the default when the engine imports): the ``ras_commander_fast_dss``
  engine (pure Rust). It never starts a JVM and never downloads HEC Monolith.
- ``"java"`` (the default when the engine does not import): HEC Monolith through
  pyjnius.
- ``"shadow"``: reads return the native result (or raise the native error); the Java
  path runs as well and every difference is logged. Grid reads return Java's grid and
  only compare the native one. Writes run on Java (its result or error is returned) and
  are repeated natively on a temporary copy of the target, never on the caller's file;
  both files are read back natively and compared. The comparison never raises.
  Differences that are known and explained are logged as ``expected`` at DEBUG/INFO;
  anything else is logged at WARNING as ``unexpected``.

The environment variable ``HMS_COMMANDER_DSS_BACKEND``, when set, overrides the class
attribute ``HmsDss.backend``. With neither set, the default is ``"native"`` when the
engine imports and ``"java"`` otherwise; the backend in use is logged once at INFO. ``CAPABILITIES`` lists the support matrix that
``HmsDss.get_capabilities()`` reports.

This module is private. The design, the shadow semantics and the outcome labels mirror
``ras_commander.dss`` (``RasDss.backend``, ``RAS_COMMANDER_DSS_BACKEND``).

The Java backend never imports the engine. Every import of the engine is guarded, so a
missing or broken wheel (``ImportError``, or for example an ``OSError`` while loading
its extension) cannot break the Java backend.
"""

from __future__ import annotations

import contextvars
import importlib
import inspect
import logging
import os
import threading
from collections import Counter, deque
from collections.abc import Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Deque, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

logger = logging.getLogger("hms_commander.dss")

#: Import name of the native engine (distribution ``ras-commander-fast-dss``).
ENGINE_MODULE = "ras_commander_fast_dss"
#: Engine versions hms-commander supports, as the install messages state them. Keep it
#: equal to the core dependency in pyproject.toml (tests/test_dss_extra_marker.py).
ENGINE_REQUIREMENT = "ras-commander-fast-dss>=0.1.2,<0.4"
#: Environment variable that overrides ``HmsDss.backend`` when set.
ENV_VAR = "HMS_COMMANDER_DSS_BACKEND"
#: Allowed backend names.
BACKENDS = ("java", "native", "shadow")
#: Default backend when the engine imports (``"java"`` when it does not).
DEFAULT_BACKEND = "native"
#: Backend used by default when the engine is missing or fails to load.
FALLBACK_BACKEND = "java"

#: HEC missing markers that the Java path returns raw (-901, -902, -FLT_MAX).
JAVA_MISSING_MARKERS = np.array([-901.0, -902.0, float(-np.finfo(np.float32).max)])

_NATIVE_INSTALL_HINT = (
    "The 'native' DSS backend requires the ras-commander-fast-dss engine "
    "(import name ras_commander_fast_dss). Install it with 'pip install "
    "ras-commander-fast-dss', or use "
    "HmsDss.backend = 'java'."
)


class DssCapabilityError(RuntimeError):
    """The requested backend cannot perform this operation (no Java fallback)."""


_lock = threading.Lock()
_fallback_warned = False
#: (backend, source) last logged by ``effective_backend`` (logged once per change).
_logged_selection: Optional[Tuple[str, str]] = None

#: Outcome counts of shadow comparisons: key (operation, outcome, label).
SHADOW_STATS: Counter = Counter()
#: Most recent shadow comparison records (diagnostics and tests).
SHADOW_RECORDS: Deque[Dict[str, Any]] = deque(maxlen=5000)


# ---------------------------------------------------------------------------
# Backend selection
# ---------------------------------------------------------------------------


def normalize_backend(value: Any, source: str) -> str:
    """Validate a backend name and return it lower-cased."""
    name = str(value).strip().lower()
    if name not in BACKENDS:
        raise ValueError(
            f"Invalid DSS backend {value!r} from {source}; expected one of {', '.join(BACKENDS)}"
        )
    return name


def backend_selection(attribute_value: Any) -> Tuple[str, str]:
    """``(backend, source)``: the requested backend and what selected it.

    ``source`` is ``"environment variable HMS_COMMANDER_DSS_BACKEND"``,
    ``"HmsDss.backend"`` or ``"default"``. The default is ``"native"`` when the engine
    imports and ``"java"`` otherwise.
    """
    env_value = os.environ.get(ENV_VAR, "").strip()
    if env_value:
        source = f"environment variable {ENV_VAR}"
        return normalize_backend(env_value, source), source
    if attribute_value is None or str(attribute_value).strip() == "":
        return default_backend(), "default"
    return normalize_backend(attribute_value, "HmsDss.backend"), "HmsDss.backend"


def default_backend() -> str:
    """``"native"`` when ``ras_commander_fast_dss`` imports, else ``"java"``."""
    return DEFAULT_BACKEND if native_available() else FALLBACK_BACKEND


def requested_backend(attribute_value: Any) -> str:
    """Backend requested by ``HMS_COMMANDER_DSS_BACKEND`` or ``HmsDss.backend``, or
    the default (``"native"`` when the engine imports, else ``"java"``)."""
    return backend_selection(attribute_value)[0]


def _maybe_native():
    """The engine module or None. Never raises: a broken wheel counts as absent."""
    try:
        return importlib.import_module(ENGINE_MODULE)
    except Exception:
        return None


def native_available() -> bool:
    """True when ``ras_commander_fast_dss`` imports (a broken wheel counts as absent)."""
    return _maybe_native() is not None


def import_native():
    """Import the engine or raise an ``ImportError`` that says how to install it.

    A wheel that fails to load (for example an ``OSError`` from its extension) also
    raises ``ImportError``, with the original error chained.
    """
    try:
        return importlib.import_module(ENGINE_MODULE)
    except ImportError as exc:
        raise ImportError(_NATIVE_INSTALL_HINT) from exc
    except Exception as exc:  # broken native wheel
        raise ImportError(
            f"ras-commander-fast-dss is installed but failed to load "
            f"({type(exc).__name__}: {exc}). " + _NATIVE_INSTALL_HINT
        ) from exc


def effective_backend(attribute_value: Any) -> str:
    """Backend to use for this call.

    ``native`` without the engine raises ``ImportError``. ``shadow`` without the engine
    runs Java only and logs one warning per process.
    """
    global _fallback_warned
    backend, source = backend_selection(attribute_value)
    if backend == "native":
        import_native()
    elif backend == "shadow" and not native_available():
        with _lock:
            if not _fallback_warned:
                _fallback_warned = True
                logger.warning(
                    "DSS backend 'shadow' requested but ras-commander-fast-dss is not "
                    "installed; using the Java backend only. %s",
                    _NATIVE_INSTALL_HINT,
                )
        backend = "java"
    _log_selection(backend, source)
    return backend


def _log_selection(backend: str, source: str) -> None:
    """Log the backend in use at INFO, once per process and again only if it changes."""
    global _logged_selection
    if _logged_selection == (backend, source):
        return
    with _lock:
        if _logged_selection == (backend, source):
            return
        _logged_selection = (backend, source)
    if source == "default" and backend == "native":
        logger.info("DSS backend: native (ras-commander-fast-dss %s, the default). "
                    "Set HmsDss.backend = 'java' or %s=java to use HEC Monolith.",
                    engine_version() or "version unknown", ENV_VAR)
    elif source == "default":
        logger.info("DSS backend: java (HEC Monolith), the default because "
                    "ras-commander-fast-dss is not installed or failed to load.")
    else:
        logger.info("DSS backend: %s (set by %s).", backend, source)


def engine_version() -> Optional[str]:
    """Installed ``ras-commander-fast-dss`` version, or None. Never raises."""
    try:
        from importlib.metadata import version

        return version("ras-commander-fast-dss")
    except Exception:
        return None


def reset_fallback_warning() -> None:
    """Allow the shadow-fallback warning and the backend INFO line to be logged
    again (tests)."""
    global _fallback_warned, _logged_selection
    with _lock:
        _fallback_warned = False
        _logged_selection = None


# ---------------------------------------------------------------------------
# Capability gates
# ---------------------------------------------------------------------------

#: Feature an engine advertises (in ``FEATURES``) once its grid CRS strings are
#: qualified against HEC Monolith.
NATIVE_GRID_FEATURE = "grid_srs_monolith_parity"

#: Engine attributes that make up the writer API (DSS6 and DSS7 time series, paired
#: data and grids). ``native_writes_available`` requires all of them.
NATIVE_WRITE_API = (
    "create",
    "write_timeseries",
    "write_paired_data",
    "write_grid",
    "HEC_MISSING_DSS6",
    "GRID_NODATA",
)
_NATIVE_WRITE_CALLABLES = ("create", "write_timeseries", "write_paired_data", "write_grid")


def engine_features() -> frozenset:
    """Feature names the installed engine advertises (empty when absent or unknown)."""
    dc = _maybe_native()
    if dc is None:
        return frozenset()
    try:
        features = getattr(dc, "FEATURES", None)
        if isinstance(features, Mapping):
            return frozenset(str(k) for k, v in features.items() if v)
        if isinstance(features, (set, frozenset, tuple, list)):
            return frozenset(f for f in features if isinstance(f, str))
    except Exception:
        pass
    return frozenset()


def native_grid_qualified() -> bool:
    """True when the engine advertises ``grid_srs_monolith_parity``.

    A capability check, not a version pin: wheels without ``FEATURES`` (or an engine
    that fails to import) are not qualified.
    """
    return NATIVE_GRID_FEATURE in engine_features()


NATIVE_GRID_GATE_MESSAGE = (
    "Native DSS grid reads are not qualified: the installed ras-commander-fast-dss does "
    "not advertise the 'grid_srs_monolith_parity' feature, so its CRS strings can differ "
    "from HEC Monolith's. hms-commander does not fall back to Java. Use "
    "HmsDss.backend = 'java' (or 'shadow')."
)


def require_native_grid_reads():
    """The engine with qualified grid reads, or ``DssCapabilityError`` (never Java)."""
    dc = import_native()
    if not native_grid_qualified():
        raise DssCapabilityError(NATIVE_GRID_GATE_MESSAGE)
    return dc


def native_writes_available() -> bool:
    """True when the installed engine provides every name in ``NATIVE_WRITE_API``.

    A capability check, not a version pin. Never raises.
    """
    dc = _maybe_native()
    if dc is None:
        return False
    try:
        for name in NATIVE_WRITE_API:
            value = getattr(dc, name, None)
            if value is None:
                return False
            if name in _NATIVE_WRITE_CALLABLES and not callable(value):
                return False
    except Exception:
        return False
    return True


NATIVE_WRITES_GATE_MESSAGE = (
    "The installed ras-commander-fast-dss does not provide the native DSS writers "
    "(create, write_timeseries, write_paired_data and write_grid with DSS6 support). "
    "hms-commander does not fall back to Java. Upgrade the engine "
    f"('pip install -U \"{ENGINE_REQUIREMENT}\"'; check "
    "HmsDss.get_capabilities().attrs['native_writes_available']), or use "
    "HmsDss.backend = 'java'."
)


def require_native_writes():
    """The engine with its writers, or ``DssCapabilityError`` (never Java)."""
    dc = import_native()
    if not native_writes_available():
        raise DssCapabilityError(NATIVE_WRITES_GATE_MESSAGE)
    return dc


#: Feature the engine advertises when it has the gridded importer (``gridded.import_arrays``).
NATIVE_GRIDDED_FEATURE = "gridded_import"

NATIVE_GRIDDED_GATE_MESSAGE = (
    "A warped grid write (target_crs='SHG') needs the gridded importer of "
    "ras-commander-fast-dss, and the installed engine does not advertise the "
    "'gridded_import' feature. HEC Monolith has no equivalent route, so there is no "
    f"Java fallback. Upgrade the engine ('pip install -U \"{ENGINE_REQUIREMENT}\"'), or leave "
    "target_crs unset to write the WGS 84 grid."
)


def native_gridded_import_available() -> bool:
    """True when the installed engine advertises its gridded importer. Never raises."""
    return NATIVE_GRIDDED_FEATURE in engine_features()


def require_native_gridded_import():
    """The engine's ``gridded`` module, or ``ImportError``/``DssCapabilityError`` (never Java)."""
    import_native()
    if not native_gridded_import_available():
        raise DssCapabilityError(NATIVE_GRIDDED_GATE_MESSAGE)
    return importlib.import_module(ENGINE_MODULE + ".gridded")


def require_native_feature(name: str, what: str):
    """The engine advertising ``name``, or ``DssCapabilityError`` (never Java).

    ``what`` names the operation in the message. ``ImportError`` without the engine.
    A capability check, not a version pin.
    """
    dc = import_native()
    if name not in engine_features():
        raise DssCapabilityError(
            f"The installed ras-commander-fast-dss does not provide {what} "
            f"(feature {name!r} is not in its FEATURES). Upgrade the engine "
            f"('pip install -U \"{ENGINE_REQUIREMENT}\"')."
        )
    return dc


def require_engine_function(name: str, feature: Optional[str] = None):
    """``ras_commander_fast_dss.<name>``, or ``DssCapabilityError`` when the installed
    engine has no such function or does not advertise ``feature``."""
    dc = require_native_feature(feature, name) if feature else import_native()
    function = getattr(dc, name, None)
    if not callable(function):
        raise DssCapabilityError(
            f"The installed ras-commander-fast-dss has no {name}. Upgrade the engine "
            f"('pip install -U \"{ENGINE_REQUIREMENT}\"')."
        )
    return function


#: Engine FEATURES flags behind the engine-only wrappers.
NATIVE_REPAIR_FEATURE = "repair_copy_out"
NATIVE_PROFILE_WRITE_FEATURE = "write_profile"
NATIVE_LOCATION_WRITE_FEATURE = "write_location"
#: Engine FEATURES flag for the writers' ``sync=`` option.
NATIVE_SYNC_FEATURE = "write_sync_policy"
#: Engine FEATURES flag for the named ``sync=`` modes ``"end"``, ``"step"`` and
#: ``"none"`` (ras-commander-fast-dss 0.1.2 and later).
NATIVE_SYNC_MODES_FEATURE = "write_sync_modes"

#: The ``sync=`` value a public writer was called with. ``None`` means the caller
#: stated nothing and the engine's own default applies: hms-commander never names
#: that default, because the engine may change it between releases.
_WRITE_SYNC: contextvars.ContextVar = contextvars.ContextVar("hmsdss_write_sync", default=None)


def native_sync_available() -> bool:
    """True when the installed engine's writers take ``sync=``. Never raises."""
    return NATIVE_SYNC_FEATURE in engine_features()


@contextmanager
def write_sync(sync: Any, backend: str):
    """State ``sync`` for the native writes made inside the block.

    ``None`` changes nothing, so a public writer called from inside another keeps the
    outer caller's value. Under ``native`` a stated value needs an engine with
    ``NATIVE_SYNC_FEATURE`` (``DssCapabilityError`` before any file is touched). The
    Java writers have no such option: under ``java`` the value is not used. Under
    ``shadow`` it reaches only the native repeat on the temporary copy.
    """
    if sync is None:
        yield
        return
    if backend == "native":
        require_native_feature(NATIVE_SYNC_FEATURE, "the writers' sync= flush option")
        require_sync_mode(sync)
    elif backend == "java":
        logger.debug("sync=%r is not used by the java DSS backend (HEC's library "
                     "manages its own flushing)", sync)
    token = _WRITE_SYNC.set(sync)
    try:
        yield
    finally:
        _WRITE_SYNC.reset(token)


def require_sync_mode(sync: Any) -> None:
    """``DssCapabilityError`` when ``sync`` is a named mode (``"end"``, ``"step"``,
    ``"none"``) and the installed engine does not provide named modes. Booleans and
    ``None`` pass; the engine itself validates the value."""
    if isinstance(sync, str):
        require_native_feature(NATIVE_SYNC_MODES_FEATURE,
                               f"the named sync= mode {sync!r}")


def native_sync_kwargs(sync: Any = None) -> Dict[str, Any]:
    """Keyword arguments that pass a stated ``sync`` to an engine writer unchanged.

    ``sync`` is the value given directly; when it is ``None`` the value stated by an
    enclosing :func:`write_sync` block is used. Empty when nothing was stated.
    """
    value = sync if sync is not None else _WRITE_SYNC.get()
    return {} if value is None else {"sync": value}


def takes_keyword(function: Any, name: str) -> bool:
    """True when ``function`` accepts the keyword ``name`` (or any keyword). Never raises."""
    try:
        parameters = inspect.signature(function).parameters
    except (TypeError, ValueError):
        return True
    return name in parameters or any(
        p.kind is inspect.Parameter.VAR_KEYWORD for p in parameters.values()
    )


def engine_sync_kwargs(function: Any, sync: Any, what: str) -> Dict[str, Any]:
    """``{"sync": sync}`` for an engine function that takes it; empty when unstated.

    ``DssCapabilityError`` when ``sync`` is stated and the installed engine's function
    has no such option (a capability check on the function itself).
    """
    if sync is None:
        return {}
    if not takes_keyword(function, "sync"):
        raise DssCapabilityError(
            f"The installed ras-commander-fast-dss {what} takes no sync= option; omit "
            "sync, or upgrade the engine."
        )
    require_sync_mode(sync)
    return {"sync": sync}


#: ``HmsDssGrid`` engine tool -> the FEATURES flag it needs.
GRIDDED_FEATURES = {
    "import_gridded": "gridded_import",
    "import_arrays": "gridded_import",
    "list_variables": "gridded_import",
    "import_zarr": "gridded_zarr",
    "read_zarr": "gridded_zarr",
    "zarr_variables": "gridded_zarr",
    "shift_times": "gridded_time_tools",
    "resample_times": "gridded_time_tools",
    "time_steps": "gridded_time_tools",
    "series_info": "gridded_time_tools",
    "read_window": "gridded_time_tools",
    "read_nearest": "gridded_time_tools",
    "read_min_max": "gridded_time_tools",
    "calculate": "grid_tools",
    "calculate_raster": "grid_tools",
    "sanitize": "grid_tools",
    "clip": "grid_tools",
    "normalize": "grid_tools",
    "grid_to_point": "grid_to_point",
    "zonal_statistics": "grid_to_point",
    "zone_masks": "grid_to_point",
}


def require_gridded(method: str):
    """The engine's ``gridded`` function behind ``HmsDssGrid.<method>``.

    ``ImportError`` without the engine; ``DssCapabilityError`` when the installed
    engine does not advertise the feature or has no such function.
    """
    require_native_feature(GRIDDED_FEATURES[method], f"gridded.{method}")
    module = importlib.import_module(ENGINE_MODULE + ".gridded")
    function = getattr(module, method, None)
    if not callable(function):
        raise DssCapabilityError(
            f"The installed ras-commander-fast-dss has no gridded.{method}; upgrade the engine."
        )
    return function


#: Backend support per public DSS operation. Values: "yes"; "gated" (needs a
#: qualified or writer-capable engine); "java" (runs on Java whatever the backend).
CAPABILITIES = (
    # operation, java, native, shadow, note
    ("get_catalog", "yes", "yes", "yes",
     "shadow (all reads): returns the native result and compares Java"),
    ("read_timeseries", "yes", "yes", "yes",
     "start_date/end_date are inclusive stamp filters on every backend"),
    ("read_multiple_timeseries", "yes", "yes", "yes", ""),
    ("get_peak_value", "yes", "yes", "yes", "HmsDss.get_peak_flows_batched uses it"),
    ("read_paired_data", "yes", "yes", "yes", "curve 0 only (the HMS dict contract)"),
    ("read_grid", "yes", "gated", "yes",
     "native requires an engine advertising 'grid_srs_monolith_parity'; shadow returns "
     "Java's grid and only compares the native result"),
    ("get_file_version", "yes", "yes", "yes", ""),
    ("write_timeseries", "yes", "gated", "yes",
     "regular intervals only; native requires the engine writers; shadow writes with "
     "Java and repeats the write natively on a temporary copy"),
    ("write_paired_data", "yes", "gated", "yes",
     "arguments of RasDss.write_paired_data: curves, labels, precision, value_type; NaN "
     "as stored bits; DSS6 units/types at most 8 characters on native"),
    ("write_multiple_paired_data", "yes", "gated", "yes",
     "one curve per record, stored as float32 (PD); per-record results"),
    ("import_atlas14_temporal", "yes", "gated", "yes",
     "y type CUMULATIVE on DSS7, CUMULATI on DSS6 (both backends)"),
    ("write_grid_timeseries", "yes", "gated", "yes",
     "period grids get D = start, E = end; a period with no length or an unknown type "
     "is refused on every backend"),
    ("write_grid_timeseries(target_crs='SHG')", "gated", "gated", "gated",
     "warped to SHG by the engine's gridded importer whatever the backend; needs the "
     "'gridded_import' engine feature; no Java route and no shadow comparison"),
    ("repair", "gated", "gated", "gated",
     "DSS7 copy-out recovery into a new file; runs on the engine whatever the backend; "
     "needs the 'repair_copy_out' engine feature"),
    ("read_paired_data_all", "gated", "gated", "gated",
     "every curve, labels and stored precision; runs on the engine whatever the backend"),
    ("read_profile", "gated", "gated", "gated",
     "DSS7 regular profiles (102/107); runs on the engine whatever the backend"),
    ("write_profile", "gated", "gated", "gated",
     "runs on the engine whatever the backend; needs 'write_profile'"),
    ("read_location", "gated", "gated", "gated",
     "DSS7 location records; runs on the engine whatever the backend"),
    ("read_associated_location", "gated", "gated", "gated",
     "location of a data record; runs on the engine whatever the backend"),
    ("write_location", "gated", "gated", "gated",
     "runs on the engine whatever the backend; needs 'write_location'"),
    ("HmsDssGrid engine tools", "gated", "gated", "gated",
     "import_gridded, import_arrays, import_zarr, calculate, calculate_raster, sanitize, "
     "clip, normalize, shift_times, resample_times, grid_to_point and their readers; run "
     "on the engine whatever the backend (HmsDssGrid.get_features())"),
)


# ---------------------------------------------------------------------------
# Shadow records
# ---------------------------------------------------------------------------


def _err(exc: Optional[BaseException]) -> Optional[str]:
    if exc is None:
        return None
    return f"{type(exc).__name__}: {str(exc)[:300]}"


def record(
    operation: str,
    outcome: str,
    label: str,
    *,
    dss_file: Any,
    pathname: Optional[str] = None,
    diffs: Optional[List[str]] = None,
    java_seconds: Optional[float] = None,
    native_seconds: Optional[float] = None,
    java_error: Optional[BaseException] = None,
    native_error: Optional[BaseException] = None,
    detail: Optional[Dict[str, Any]] = None,
) -> None:
    """Count, store and log one shadow comparison. Never raises."""
    try:
        rec = {
            "operation": operation,
            "outcome": outcome,
            "label": label,
            "dss_file": str(dss_file),
            "pathname": pathname,
            "diffs": list(diffs or []),
            "java_seconds": java_seconds,
            "native_seconds": native_seconds,
            "java_error": _err(java_error),
            "native_error": _err(native_error),
        }
        if detail:
            rec.update(detail)
        with _lock:
            SHADOW_STATS[(operation, outcome, label)] += 1
            SHADOW_RECORDS.append(rec)
        where = f"{dss_file}" + (f" {pathname}" if pathname else "")
        if outcome == "identical":
            logger.debug("DSS shadow %s identical: %s", operation, where)
        elif outcome in ("expected", "skipped"):
            level = logging.DEBUG if label.startswith("D1") else logging.INFO
            logger.log(
                level,
                "DSS shadow %s %s [%s]: %s (diffs=%s, java_error=%s, native_error=%s)",
                operation, outcome, label, where, rec["diffs"], rec["java_error"],
                rec["native_error"],
            )
        else:
            logger.warning(
                "DSS shadow %s UNEXPECTED difference [%s]: %s (diffs=%s, java_error=%s, "
                "native_error=%s)",
                operation, label, where, rec["diffs"], rec["java_error"], rec["native_error"],
            )
    except Exception as exc:  # pragma: no cover - logging must never break I/O
        logger.debug("DSS shadow record failed: %s", exc)


def reset_shadow_stats() -> None:
    """Clear shadow counters and records."""
    with _lock:
        SHADOW_STATS.clear()
        SHADOW_RECORDS.clear()


def summary() -> Dict[str, int]:
    """Shadow outcome counts as ``{"operation|outcome|label": n}``."""
    with _lock:
        return {"|".join(k): v for k, v in sorted(SHADOW_STATS.items())}


def java_unavailable(exc: Optional[BaseException]) -> bool:
    """True when the Java path could not run at all (no pyjnius, Java or Monolith)."""
    if exc is None:
        return False
    if isinstance(exc, ImportError):
        return True
    return isinstance(exc, RuntimeError) and str(exc).startswith("Java not found")


def _not_found_types() -> tuple:
    dc = _maybe_native()
    return tuple(
        t for t in (
            getattr(dc, "DssPathnameNotFoundError", None) if dc else None,
            getattr(dc, "DssUnsupportedRecordError", None) if dc else None,
        ) if t is not None
    )


# ---------------------------------------------------------------------------
# Comparison helpers
# ---------------------------------------------------------------------------


def java_missing(values: np.ndarray) -> np.ndarray:
    """Missing mask for Java-path values: NaN or a raw HEC marker."""
    v = np.asarray(values, dtype=np.float64)
    return np.isnan(v) | np.isin(v, JAVA_MISSING_MARKERS)


def _bits_equal(a: Any, b: Any) -> bool:
    a = np.ascontiguousarray(np.asarray(a, dtype=np.float64))
    b = np.ascontiguousarray(np.asarray(b, dtype=np.float64))
    return a.shape == b.shape and bool(np.array_equal(a.view(np.int64), b.view(np.int64)))


def _attr_diffs(java_attrs: Dict[str, Any], native_attrs: Dict[str, Any],
                skip: Tuple[str, ...] = ()) -> List[str]:
    diffs: List[str] = []
    for key in sorted(set(java_attrs) | set(native_attrs)):
        if key in skip:
            continue
        jv = java_attrs.get(key, "<absent>")
        nv = native_attrs.get(key, "<absent>")
        if jv != nv:
            if isinstance(jv, str) and isinstance(nv, str) and jv.strip() == nv.strip():
                diffs.append(f"attr_ws:{key}")
            else:
                diffs.append(f"attr:{key}")
    return diffs


def compare_frames(java_df: pd.DataFrame, native_df: pd.DataFrame,
                   skip_attrs: Tuple[str, ...] = ()) -> List[str]:
    """Differences between a Java and a native ``read_timeseries`` frame.

    Rules: columns, index name and dtype, value dtype, length, stamps, missing positions (Java markers or NaN
    against native NaN), the remaining values bitwise, and every ``attrs`` key.
    ``attr_ws:<key>`` marks string attributes that differ only in surrounding blanks.
    """
    diffs: List[str] = []
    if list(java_df.columns) != list(native_df.columns):
        diffs.append("columns")
    if java_df.index.name != native_df.index.name:
        diffs.append("index_name")
    if java_df.index.dtype != native_df.index.dtype:
        diffs.append(f"index_dtype:{java_df.index.dtype}->{native_df.index.dtype}")
    if "value" in java_df and "value" in native_df \
            and java_df["value"].dtype != native_df["value"].dtype:
        diffs.append(f"value_dtype:{java_df['value'].dtype}->{native_df['value'].dtype}")
    if len(java_df) != len(native_df):
        diffs.append("length")
    elif "value" in java_df and "value" in native_df:
        js = java_df.index.to_numpy(dtype="datetime64[s]").astype(np.int64)
        ns = native_df.index.to_numpy(dtype="datetime64[s]").astype(np.int64)
        if not np.array_equal(js, ns):
            diffs.append("index_values")
        jv = java_df["value"].to_numpy(dtype=np.float64)
        nv = native_df["value"].to_numpy(dtype=np.float64)
        jm, nm = java_missing(jv), np.isnan(nv)
        if not np.array_equal(jm, nm):
            diffs.append("missing_positions")
        both = ~jm & ~nm
        if not _bits_equal(jv[both], nv[both]):
            diffs.append("values_bits")
    diffs += _attr_diffs(java_df.attrs, native_df.attrs, skip_attrs)
    return diffs


def java_marker_count(java_df: pd.DataFrame) -> int:
    """Number of raw HEC markers in a Java frame (native frames hold NaN there)."""
    if "value" not in java_df:
        return 0
    v = java_df["value"].to_numpy(dtype=np.float64)
    return int(np.isin(v, JAVA_MISSING_MARKERS).sum())


#: Shadow label for a native not-found error that HEC's DSS6 "no data" rule explains.
HEC_NO_DATA_LABEL = "D4 HEC DSS6 no-data rule (native refusal, status 4)"


def native_refuses_no_data(read, native_exc: Optional[BaseException]) -> bool:
    """True when HEC's DSS6 "no data" rule explains a native not-found error.

    For the shadow label only; never used for the value a read returns. ``read`` repeats
    the native read with extra keywords (``no_data="refuse"``). It runs only for a plain
    not-found error and an engine that provides ``DssNoDataError``. Never raises.
    """
    dc = _maybe_native()
    no_data_error = getattr(dc, "DssNoDataError", None) if dc else None
    not_found = getattr(dc, "DssPathnameNotFoundError", None) if dc else None
    if no_data_error is None or not_found is None:
        return False
    if isinstance(native_exc, no_data_error):
        return True
    if not isinstance(native_exc, not_found):
        return False
    try:
        read(no_data="refuse")
    except no_data_error:
        return True
    except Exception:
        return False
    return False


def _is_ascii(text: Optional[str]) -> bool:
    try:
        (text or "").encode("ascii")
    except UnicodeEncodeError:
        return False
    return True


def _with_attrs(df: pd.DataFrame, source: pd.DataFrame) -> pd.DataFrame:
    out = df.copy()
    out.attrs = dict(source.attrs)
    return out


def _values_prefix(java_df: pd.DataFrame, native_df: pd.DataFrame) -> bool:
    """True when ``java_df`` equals the start of ``native_df`` and stops at the last
    whole minute before the native end."""
    n = len(java_df)
    if not 0 < n < len(native_df):
        return False
    js = java_df.index.to_numpy(dtype="datetime64[s]").astype(np.int64)
    ns = native_df.index.to_numpy(dtype="datetime64[s]").astype(np.int64)
    if not np.array_equal(js, ns[:n]) or js[-1] % 60 != 0 or not 0 < ns[-1] - js[-1] < 60:
        return False
    jv = java_df["value"].to_numpy(dtype=np.float64)
    nv = native_df["value"].to_numpy(dtype=np.float64)[:n]
    jm, nm = java_missing(jv), np.isnan(nv)
    return bool(np.array_equal(jm, nm)) and _bits_equal(jv[~jm & ~nm], nv[~jm & ~nm])


def classify_timeseries(
    pathname: str,
    java_df: Optional[pd.DataFrame],
    java_exc: Optional[BaseException],
    native_df: Optional[pd.DataFrame],
    native_exc: Optional[BaseException],
    *,
    native_hec_no_data: bool = False,
) -> Tuple[str, str, List[str]]:
    """Classify one ``read_timeseries`` comparison: ``(outcome, label, diffs)``.

    Labels (``docs/user_guide/dss_native_backend.md``):

    - ``D1``: Java returns raw HEC missing markers; native returns NaN.
    - ``D5``: a time-series pattern (stamps in year 3000) that Java cannot read.
    - ``D7``: a non-ASCII pathname that Java cannot address.
    - ``D8``: weekly data: Java drops the first value.
    - ``D9``: units/type differ only in surrounding blanks.
    - ``J2b``: sub-minute data: Java cuts the tail to a whole minute.
    - ``D4``: all-missing data (Java data, native not-found), or no data on either
      backend (typed native error). ``native_hec_no_data`` (the engine's
      ``no_data="refuse"`` raised ``DssNoDataError``) selects the narrower DSS6 label.
    """
    if java_unavailable(java_exc):
        return "skipped", "java unavailable", []
    typed = _not_found_types()
    if java_df is not None and native_df is not None:
        diffs = compare_frames(java_df, native_df)
        if not diffs:
            if java_marker_count(java_df):
                return "expected", "D1 missing markers mapped to NaN", diffs
            return "identical", "identical", diffs
        dset = set(diffs)
        if dset <= {"attr_ws:type", "attr_ws:units"}:
            return "expected", "D9 blank units/type whitespace", diffs
        interval = native_df.attrs.get("interval")
        if (isinstance(interval, float) and not float(interval).is_integer()
                and dset == {"length"} and _values_prefix(java_df, native_df)):
            return "expected", "J2b Java sub-minute tail cut to whole minute", diffs
        if ("length" in dset and len(native_df) == len(java_df) + 1 and interval == 10080
                and not compare_frames(java_df, _with_attrs(native_df.iloc[1:], native_df))):
            return "expected", "D8 weekly data: Java drops first value", diffs
        return "unexpected", "frame difference", diffs
    if java_df is None and native_df is not None:
        no_data = (isinstance(java_exc, ValueError)
                   and str(java_exc).startswith("No data found"))
        parts = pathname.split("/")
        if (no_data and len(parts) == 8 and parts[4].upper() == "TS-PATTERN"
                and len(native_df) and native_df.index[0].year == 3000):
            return "expected", "D5 pattern record (Java cannot read)", []
        if no_data and not _is_ascii(pathname):
            return "expected", "D7 Latin-1 pathname (Java cannot address)", []
        return "unexpected", "native data, Java error", []
    if java_df is not None and native_df is None:
        if typed and isinstance(native_exc, typed) and "value" in java_df and \
                java_missing(java_df["value"].to_numpy()).all():
            if native_hec_no_data:
                return "expected", HEC_NO_DATA_LABEL, []
            return "expected", "D4 all-missing dataset (error type)", []
        return "unexpected", "Java data, native error", []
    if native_hec_no_data and typed and isinstance(native_exc, typed):
        return "expected", HEC_NO_DATA_LABEL, []
    if typed and isinstance(native_exc, typed):
        return "expected", "D4/D6 no data: typed native error", []
    return "unexpected", "both failed, untyped native error", []


def classify_catalog(
    java_list: Optional[List[str]], java_exc: Optional[BaseException], native_list: List[str]
) -> Tuple[str, str, List[str]]:
    """Classify one ``get_catalog`` comparison (lists of pathnames)."""
    if java_unavailable(java_exc):
        return "skipped", "java unavailable", []
    if java_list is None:
        return "unexpected", "native catalog, Java error", []
    if list(java_list) == list(native_list):
        return "identical", "identical", []
    if Counter(java_list) == Counter(native_list):
        return "expected", "D15 catalog order", ["order"]
    return "unexpected", "catalog difference", ["entries"]


def compare_peak(java: Optional[Dict[str, Any]], native: Optional[Dict[str, Any]]) -> List[str]:
    """Differences between two ``get_peak_value`` results."""
    if java is None or native is None:
        return [] if java is None and native is None else ["presence"]
    diffs = []
    for key in sorted(set(java) | set(native)):
        jv, nv = java.get(key), native.get(key)
        if isinstance(jv, float) and isinstance(nv, float):
            if not _bits_equal([jv], [nv]):
                diffs.append(key)
        elif jv != nv:
            diffs.append(key)
    return diffs


def compare_paired_data(java: Optional[Dict[str, Any]],
                        native: Optional[Dict[str, Any]]) -> List[str]:
    """Differences between two ``read_paired_data`` dicts (the HMS contract)."""
    if java is None or native is None:
        return [] if java is None and native is None else ["presence"]
    diffs = []
    for key in ("x_values", "y_values"):
        ja, na = np.asarray(java.get(key)), np.asarray(native.get(key))
        if ja.dtype != na.dtype:
            diffs.append(f"{key}_dtype")
        elif not _bits_equal(ja, na):
            diffs.append(key)
    for key in ("x_units", "y_units", "x_label", "y_label", "pathname"):
        jv, nv = java.get(key), native.get(key)
        if jv != nv:
            if isinstance(jv, str) and isinstance(nv, str) and jv.strip() == nv.strip():
                diffs.append(f"ws:{key}")
            else:
                diffs.append(key)
    return diffs


def classify_paired_data(java, java_exc, native, native_exc) -> Tuple[str, str, List[str]]:
    """Classify one ``read_paired_data`` comparison. Both readers return None when the
    record cannot be read. ``PD3`` labels blank-only differences in unit/type strings."""
    if java_unavailable(java_exc):
        return "skipped", "java unavailable", []
    if java_exc is not None or native_exc is not None:
        return "unexpected", "both failed" if (java_exc and native_exc) else (
            "Java data, native error" if native_exc else "native data, Java error"), []
    if java is None and native is None:
        return "expected", "not found on both backends", []
    if java is None:
        return "unexpected", "native data, Java error", []
    if native is None:
        return "unexpected", "Java data, native error", []
    diffs = compare_paired_data(java, native)
    if not diffs:
        return "identical", "identical", diffs
    if all(d.startswith("ws:") for d in diffs):
        return "expected", "PD3 unit/type whitespace", diffs
    return "unexpected", "paired-data difference", diffs


def _same(a: Any, b: Any) -> bool:
    a_missing = a is None or (isinstance(a, (pd.Timestamp, type(pd.NaT))) and pd.isna(a))
    b_missing = b is None or (isinstance(b, (pd.Timestamp, type(pd.NaT))) and pd.isna(b))
    if a_missing or b_missing:
        return a_missing and b_missing
    if isinstance(a, float) and isinstance(b, float):
        return _bits_equal([a], [b])
    try:
        return bool(a == b)
    except Exception:  # pragma: no cover - defensive
        return False


#: Grid dict keys compared by shadow reads (cells are compared separately).
GRID_META_KEYS = ("pathname", "shape", "units", "data_type", "grid_type", "cell_size",
                  "lower_left_cell", "cell_zero", "crs", "start_time", "end_time")


def compare_grids(java: Dict[str, Any], native: Dict[str, Any]) -> Tuple[List[str], bool]:
    """Differences between two ``read_grid`` dicts and whether extra native NaN cells
    are only -901/-902 or the specified null value (``G1``)."""
    diffs: List[str] = []
    for key in GRID_META_KEYS:
        jv, nv = java.get(key), native.get(key)
        if not _same(jv, nv):
            if isinstance(jv, str) and isinstance(nv, str) and jv.strip() == nv.strip():
                diffs.append(f"ws:{key}")
            else:
                diffs.append(key)
    jd = np.asarray(java.get("data"), dtype=np.float32)
    nd = np.asarray(native.get("data"), dtype=np.float32)
    extra_ok = False
    if jd.shape != nd.shape:
        diffs.append("cells_shape")
        return diffs, extra_ok
    jm, nm = np.isnan(jd), np.isnan(nd)
    if np.any(jm & ~nm):
        diffs.append("cells_missing_java_only")
    extra = nm & ~jm
    if np.any(extra):
        markers = [-901.0, -902.0]
        if native.get("null_value") is not None:
            markers.append(native["null_value"])
        extra_ok = bool(np.all(np.isin(jd[extra], np.asarray(markers, dtype=np.float32))))
        diffs.append("cells_missing_native_only")
    both = ~jm & ~nm
    if not np.array_equal(jd[both].view(np.int32), nd[both].view(np.int32)):
        diffs.append("cells_bits")
    return diffs, extra_ok


def classify_grid(java, java_exc, native, native_exc) -> Tuple[str, str, List[str]]:
    """Classify one ``read_grid`` comparison.

    - ``G1``: native maps -901/-902 and a specified grid's null value to NaN; Java maps
      only -FLT_MAX.
    - ``G2``: blank-only differences in strings.
    """
    if java_unavailable(java_exc):
        return "skipped", "java unavailable", []
    if isinstance(native_exc, DssCapabilityError):
        return "skipped", "native grid reads not qualified", []
    if java is not None and native is not None:
        diffs, extra_ok = compare_grids(java, native)
        if not diffs:
            return "identical", "identical", []
        rest = set(diffs)
        labels = []
        if "cells_missing_native_only" in rest and extra_ok:
            rest.discard("cells_missing_native_only")
            labels.append("G1 native maps grid null/-901/-902 to NaN")
        ws = {d for d in rest if d.startswith("ws:")}
        if ws:
            rest -= ws
            labels.append("G2 whitespace")
        if rest & {"cells_shape", "cells_missing_java_only", "cells_missing_native_only",
                   "cells_bits"}:
            return "unexpected", "grid cell difference", diffs
        if rest:
            return "unexpected", "grid metadata difference", diffs
        return "expected", "; ".join(labels), diffs
    if java is None and native is None:
        typed = _not_found_types()
        if typed and isinstance(native_exc, typed) and isinstance(java_exc, ValueError):
            return "expected", "not found on both backends", []
        return "unexpected", "both failed", []
    if native is not None:
        return "unexpected", "native grid, Java error", []
    return "unexpected", "Java grid, native error", []


def classify_file_version(java_v, java_exc, native_v, native_exc) -> Tuple[str, str, List[str]]:
    """Classify one ``get_file_version`` comparison."""
    if java_unavailable(java_exc):
        return "skipped", "java unavailable", []
    if java_exc is None and native_exc is None:
        if java_v == native_v:
            return "identical", "identical", []
        return "unexpected", "version difference", ["version"]
    if isinstance(java_exc, ValueError) and isinstance(native_exc, ValueError):
        return "expected", "invalid file on both backends", []
    return "unexpected", "error difference", []


# ---------------------------------------------------------------------------
# Shadow writes
# ---------------------------------------------------------------------------
#
# Under ``shadow`` every write runs on Java (its result and errors are what the caller
# gets). The native writer then repeats the write on a temporary copy of the target
# (or into a new temporary file), and both files are read back with the native reader
# and compared. Both read-backs use the same reader, so a difference comes from the
# writers. The comparison never raises.

#: Larger existing targets are not copied and the comparison is skipped.
SHADOW_COPY_LIMIT_MB_DEFAULT = 256.0
SHADOW_COPY_LIMIT_ENV = "HMS_COMMANDER_DSS_SHADOW_COPY_LIMIT_MB"

#: Known differences between a Java- and a native-written file. Logged as ``expected``.
WRITE_REFUSAL_LABEL = "W1 native writer refuses input the Java path accepts"
NATIVE_WRITERS_MISSING_LABEL = "native writers not available"


def shadow_copy_limit_bytes(attribute_mb: Any) -> int:
    """Byte limit for shadow-write copies (env var overrides the attribute)."""
    env_value = os.environ.get(SHADOW_COPY_LIMIT_ENV, "").strip()
    raw, source = ((env_value, f"environment variable {SHADOW_COPY_LIMIT_ENV}") if env_value
                   else (attribute_mb, "HmsDss.shadow_copy_limit_mb"))
    try:
        mb = float(raw)
    except (TypeError, ValueError):
        mb = float("nan")
    if not np.isfinite(mb) or mb < 0:
        raise ValueError(f"invalid shadow copy limit {raw!r} from {source}: expected MB >= 0")
    return int(mb * 1024 * 1024)


def shadow_snapshot(dss_file: Any, attribute_mb: Any) -> Dict[str, Any]:
    """Prepare a shadow write: copy an existing target to a temporary directory before
    the Java write changes it. Never raises."""
    import shutil
    import tempfile

    ctx: Dict[str, Any] = {"tmpdir": None, "copy": None, "existed": False, "skip": None}
    try:
        target = Path(dss_file)
        ctx["existed"] = target.is_file()
        tmpdir = Path(tempfile.mkdtemp(prefix="hmsdss_shadow_write_"))
        ctx["tmpdir"] = tmpdir
        ctx["copy"] = tmpdir / (target.name or "shadow.dss")
        if ctx["existed"]:
            size = target.stat().st_size
            limit = shadow_copy_limit_bytes(attribute_mb)
            if size > limit:
                ctx["skip"] = (f"target is {size} bytes, above the shadow copy limit "
                               f"({limit} bytes)")
            else:
                shutil.copy2(target, ctx["copy"])
    except Exception as exc:
        ctx["skip"] = f"snapshot failed: {type(exc).__name__}: {exc}"
    return ctx


def shadow_cleanup(ctx: Dict[str, Any]) -> None:
    """Remove a shadow snapshot directory. Never raises."""
    import shutil

    if ctx.get("tmpdir") is not None:
        shutil.rmtree(ctx["tmpdir"], ignore_errors=True)


def classify_write(native_exc: Optional[BaseException], diffs: List[str]
                   ) -> Tuple[str, str, List[str]]:
    """Classify one shadow write comparison.

    - The native writer refused the input (``ValueError``, ``DssUnsupportedRecordError``):
      ``expected`` ``W1``.
    - ``DssCapabilityError`` (no engine writers) or ``DssLockedError`` on the temporary
      copy: ``skipped``.
    - Any other native error, or any difference: ``unexpected``.
    """
    if native_exc is not None:
        if isinstance(native_exc, DssCapabilityError):
            return "skipped", NATIVE_WRITERS_MISSING_LABEL, list(diffs)
        dc = _maybe_native()
        unsupported = getattr(dc, "DssUnsupportedRecordError", None) if dc else None
        locked = getattr(dc, "DssLockedError", None) if dc else None
        if isinstance(native_exc, ValueError) or (
                unsupported is not None and isinstance(native_exc, unsupported)):
            return "expected", WRITE_REFUSAL_LABEL, list(diffs)
        if locked is not None and isinstance(native_exc, locked):
            return "skipped", "native write: temporary copy locked", list(diffs)
        return "unexpected", "native write error", list(diffs)
    if diffs:
        return "unexpected", "write difference", list(diffs)
    return "identical", "identical", []


def make_parents(path: Any) -> List[Path]:
    """Create the missing parent directories of ``path``; return them, deepest first."""
    created = []
    parent = Path(path).parent
    while not parent.exists():
        created.append(parent)
        if parent.parent == parent:
            break
        parent = parent.parent
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    return created


def remove_created_dirs(created: List[Path]) -> None:
    """Remove directories made by ``make_parents`` while they are empty. Never raises."""
    for directory in created:
        try:
            directory.rmdir()
        except OSError:
            break
