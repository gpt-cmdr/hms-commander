"""
Direct TauDEM CLI execution helpers.

This module provides a narrow, reusable wrapper around the core TauDEM tools
needed by the shared watershed delineation workflow. The emphasis is on
durable orchestration artifacts:

- deterministic run layout under `raw/taudem_runs/<run_name>/`
- machine-readable command manifest and run report
- per-step logs and output-path contracts

The implementation intentionally avoids GIS-heavy preprocessing or verification
logic. It focuses on executing TauDEM steps against prepared inputs.

Engines
-------
Each step runs on one of two engines, chosen per tool:

- ``taudem-fast`` (https://github.com/gpt-cmdr/TauDEM-fast), a Rust port of
  ``pitremove``, ``d8flowdir``, ``aread8``, ``threshold``, ``streamnet``,
  ``dinfflowdir`` and ``areadinf``. It runs in one process without MPI and
  matches TauDEM's outputs for those tools. It does not support every option:
  ``aread8 -o``/``-wg``, ``areadinf -o``, ``d8flowdir -sfdr`` and ``streamnet -o``
  are not ported.
- ``taudem``, the C++ TauDEM 5 command-line tools, optionally under ``mpiexec``.

With ``engine="auto"`` (the default), a step runs on ``taudem-fast`` when the
binary is found and supports the tool and every option passed to it. Otherwise
it runs on C++ TauDEM. ``engine="taudem"`` always uses C++ TauDEM.
``engine="taudem-fast"`` requires taudem-fast and fails a step it cannot run,
without falling back. Set ``TAUDEM_ENGINE`` to change the default and
``TAUDEM_FAST_EXE`` to point at the binary (or its folder). Every step records
the engine that ran it and the reason.
"""

from __future__ import annotations

import json
import math
import os
import shutil
import struct
import subprocess
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from functools import lru_cache
from importlib.metadata import PackageNotFoundError, distribution, version
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple, Union

from .Decorators import log_call
from .LoggingConfig import get_logger
from ._constants import DEFAULT_EXECUTION_TIMEOUT

logger = get_logger(__name__)

try:
    PACKAGE_VERSION = version("hms-commander")
except PackageNotFoundError:  # pragma: no cover - fallback for source-only runs
    PACKAGE_VERSION = "0.2.1"


class HmsTauDEM:
    """Static helpers for direct TauDEM CLI execution and manifesting."""

    TOOL_CANDIDATES: Mapping[str, Sequence[str]] = {
        "pitremove": ("pitremove", "PitRemove"),
        "d8flowdir": ("d8flowdir", "D8FlowDir"),
        "aread8": ("aread8", "AreaD8"),
        "threshold": ("threshold", "Threshold"),
        "moveoutletstostrm": ("MoveOutletsToStreams", "moveoutletstostrm"),
        "streamnet": ("streamnet", "StreamNet"),
        "gridnet": ("gridnet", "GridNet"),
        "dinfflowdir": ("dinfflowdir", "DinfFlowDir"),
        "dinfdistdown": ("dinfdistdown", "DinfDistDown"),
        "mpiexec": ("mpiexec",),
    }
    STANDARD_STEP_ORDER: Tuple[str, ...] = (
        "pitremove",
        "d8flowdir",
        "aread8",
        "threshold",
        "moveoutletstostrm",
        "streamnet",
    )

    ENGINE_AUTO = "auto"
    ENGINE_TAUDEM = "taudem"
    ENGINE_TAUDEM_FAST = "taudem-fast"
    ENGINES: Tuple[str, ...] = (ENGINE_AUTO, ENGINE_TAUDEM, ENGINE_TAUDEM_FAST)
    TAUDEM_ENGINE_ENV_VAR = "TAUDEM_ENGINE"
    TAUDEM_FAST_ENV_VAR = "TAUDEM_FAST_EXE"
    TAUDEM_FAST_NAMES: Tuple[str, ...] = ("taudem-fast", "taudem-fast.exe")
    # Tools ported to taudem-fast v0.1.0 and the options each accepts (from its CLI parser).
    # A tool or option missing here runs on C++ TauDEM.
    TAUDEM_FAST_TOOLS: Mapping[str, frozenset] = {
        "pitremove": frozenset({"-z", "-fel", "-4", "-4way", "-depmask"}),
        "d8flowdir": frozenset({"-fel", "-p", "-sd8"}),
        "aread8": frozenset({"-p", "-ad8", "-nc", "--ad8-nc", "--exact-area"}),
        "threshold": frozenset({"-ssa", "-src", "-thresh", "-mask"}),
        "streamnet": frozenset(
            {"-fel", "-p", "-ad8", "-src", "-ord", "-tree", "-coord", "-net", "-w", "-sw", "--emulate-ranks"}
        ),
        "dinfflowdir": frozenset({"-fel", "-ang", "-slp"}),
        "areadinf": frozenset({"-ang", "-sca", "-wg", "-nc", "--sca-nc"}),
    }
    TAUDEM_FAST_COMMON_OPTIONS: frozenset = frozenset(
        {"--profile-json", "--mode", "--max-memory", "--tile-size", "--scratch-dir"}
    )
    # Raster inputs of each ported tool; auto mode checks them before choosing taudem-fast.
    TAUDEM_FAST_INPUT_OPTIONS: Mapping[str, Tuple[str, ...]] = {
        "pitremove": ("-z", "-depmask"),
        "d8flowdir": ("-fel",),
        "aread8": ("-p",),
        "threshold": ("-ssa", "-mask"),
        "streamnet": ("-fel", "-p", "-ad8", "-src"),
        "dinfflowdir": ("-fel",),
        "areadinf": ("-ang", "-wg"),
    }
    _ALL_RASTER_INPUT_OPTIONS: Mapping[str, Tuple[str, ...]] = {
        **TAUDEM_FAST_INPUT_OPTIONS,
        "dinfdistdown": ("-ang", "-fel", "-src", "-wg"),
        "gridnet": ("-p",),
        "moveoutletstostrm": ("-p", "-src"),
    }
    # TIFF compression codes taudem-fast reads: none, LZW, Deflate (Adobe and old codes).
    TAUDEM_FAST_COMPRESSIONS: Mapping[int, str] = {1: "none", 5: "LZW", 8: "Deflate", 32946: "Deflate"}
    DINFDISTDOWN_STAT_METHODS: Tuple[str, ...] = ("ave", "min", "max")
    DINFDISTDOWN_DIST_METHODS: Tuple[str, ...] = ("h", "v", "p", "s")
    _TIFF_MAX_IFD_ENTRIES: int = 4096
    _PAM_MAX_BYTES: int = 2 * 1024 * 1024
    RAYON_THREADS_ENV_VAR = "RAYON_NUM_THREADS"
    THREADS_FROM_MPI = "mpi_processes"
    _ENGINE_ALIASES: Mapping[str, str] = {
        "auto": ENGINE_AUTO,
        "taudem": ENGINE_TAUDEM,
        "cpp": ENGINE_TAUDEM,
        "c++": ENGINE_TAUDEM,
        "taudem-fast": ENGINE_TAUDEM_FAST,
        "taudem_fast": ENGINE_TAUDEM_FAST,
        "fast": ENGINE_TAUDEM_FAST,
    }
    # Options the standard delineation passes, used to plan engines before running.
    _STANDARD_STEP_OPTIONS: Mapping[str, Tuple[str, ...]] = {
        "streamnet": ("-o",),
    }

    @staticmethod
    @log_call
    def normalize_engine(engine: Optional[str] = None) -> str:
        """Return the canonical engine name.

        ``None`` reads ``TAUDEM_ENGINE`` and defaults to ``"auto"``. Accepted
        values are ``"auto"``, ``"taudem"`` (C++ TauDEM; alias ``"cpp"``) and
        ``"taudem-fast"`` (aliases ``"taudem_fast"``, ``"fast"``).
        """
        source = "engine"
        if engine is None:
            engine = os.environ.get(HmsTauDEM.TAUDEM_ENGINE_ENV_VAR) or HmsTauDEM.ENGINE_AUTO
            source = HmsTauDEM.TAUDEM_ENGINE_ENV_VAR
        key = str(engine).strip().lower()
        if key not in HmsTauDEM._ENGINE_ALIASES:
            raise ValueError(
                f"{source}={engine!r} is not a TauDEM engine; use one of {', '.join(HmsTauDEM.ENGINES)}"
            )
        return HmsTauDEM._ENGINE_ALIASES[key]

    @staticmethod
    def _resolve_taudem_fast(
        taudem_fast_path: Optional[Union[str, Path]] = None,
        search_paths: Optional[Sequence[Union[str, Path]]] = None,
    ) -> Tuple[Optional[Path], str]:
        """Locate taudem-fast; return ``(path or None, source or reason)``."""

        def in_folder(folder: Path) -> Optional[Path]:
            for name in HmsTauDEM.TAUDEM_FAST_NAMES:
                candidate = folder / name
                if candidate.is_file():
                    return candidate.resolve()
            return None

        for value, source in (
            (taudem_fast_path, "taudem_fast_path"),
            (os.environ.get(HmsTauDEM.TAUDEM_FAST_ENV_VAR), HmsTauDEM.TAUDEM_FAST_ENV_VAR),
        ):
            if not value:
                continue
            path = Path(value).expanduser()
            found = path.resolve() if path.is_file() else in_folder(path) if path.is_dir() else None
            if found is None:
                # A named location that does not hold the binary is reported, not skipped silently.
                return None, f"{source} does not name a taudem-fast executable: {path}"
            return found, source

        for item in search_paths or ():
            folder = Path(item)
            found = in_folder(folder.parent if folder.is_file() else folder)
            if found is not None:
                return found, "search_paths"

        installed = HmsTauDEM._installed_taudem_fast()
        if installed is not None:
            return installed, "taudem-fast package"

        which_match = HmsTauDEM._which_taudem_fast()
        if which_match is not None:
            return which_match, "PATH"
        return None, "taudem-fast not found (taudem-fast package, PATH or TAUDEM_FAST_EXE)"

    @staticmethod
    def _installed_taudem_fast() -> Optional[Path]:
        """Find the executable installed by the ``taudem-fast`` PyPI package.

        The package is a dependency on Windows x64 and Linux x86_64. It is located from its
        install record; nothing from the GPL package is imported, and the executable only
        runs as a separate process.
        """
        try:
            files = distribution("taudem-fast").files or []
        except PackageNotFoundError:
            return None
        for record in files:
            if record.name in HmsTauDEM.TAUDEM_FAST_NAMES:
                path = Path(record.locate())
                if path.is_file():
                    return path.resolve()
        return None

    @staticmethod
    def _which_taudem_fast() -> Optional[Path]:
        """Find taudem-fast on PATH."""
        for name in HmsTauDEM.TAUDEM_FAST_NAMES:
            match = shutil.which(name)
            if match:
                return Path(match).resolve()
        return None

    @staticmethod
    @log_call
    def find_taudem_fast(
        taudem_fast_path: Optional[Union[str, Path]] = None,
        search_paths: Optional[Sequence[Union[str, Path]]] = None,
    ) -> Optional[Path]:
        """Find the taudem-fast executable.

        Search order: ``taudem_fast_path`` (file or folder), then the
        ``TAUDEM_FAST_EXE`` environment variable (file or folder), then
        ``search_paths``, then the installed ``taudem-fast`` package (a
        dependency on Windows x64 and Linux x86_64), then ``PATH``. A named location that does not hold the
        binary returns ``None`` and is not followed by the later locations.
        """
        path, _source = HmsTauDEM._resolve_taudem_fast(taudem_fast_path, search_paths)
        return path

    @staticmethod
    @log_call
    def taudem_fast_version(executable: Union[str, Path]) -> Optional[str]:
        """Return ``taudem-fast --version`` output (for example ``"taudem-fast 0.1.0"``), or ``None``."""
        return HmsTauDEM._cached_version(str(Path(executable).resolve()))

    @staticmethod
    @lru_cache(maxsize=16)
    def _cached_version(executable: str) -> Optional[str]:
        try:
            process = subprocess.run(
                [executable, "--version"], capture_output=True, text=True, timeout=60, check=False
            )
        except (OSError, subprocess.TimeoutExpired):
            return None
        text = (process.stdout or "").strip()
        return text.splitlines()[0] if process.returncode == 0 and text else None

    @staticmethod
    def _option_flags(args: Sequence[Union[str, Path, int, float]]) -> List[str]:
        """Return the option tokens in a TauDEM argument list (numbers are values, not options)."""
        flags: List[str] = []
        for arg in args:
            if isinstance(arg, Path) or not isinstance(arg, str) or not arg.startswith("-"):
                continue
            try:
                float(arg)
            except ValueError:
                flags.append(arg)
        return flags

    @staticmethod
    @log_call
    def taudem_fast_unsupported(
        tool_name: str, args: Sequence[Union[str, Path, int, float]] = ()
    ) -> Optional[str]:
        """Return why taudem-fast cannot run a tool with these arguments, or ``None`` if it can."""
        tool = str(tool_name).lower()
        supported = HmsTauDEM.TAUDEM_FAST_TOOLS.get(tool)
        if supported is None:
            return f"'{tool}' is not ported to taudem-fast"
        unsupported = [
            flag
            for flag in HmsTauDEM._option_flags(args)
            if flag not in supported and flag not in HmsTauDEM.TAUDEM_FAST_COMMON_OPTIONS
        ]
        if unsupported:
            return f"taudem-fast {tool} does not support {', '.join(unsupported)}"
        return None

    @staticmethod
    @log_call
    def resolve_engine(
        tool_name: str,
        args: Sequence[Union[str, Path, int, float]] = (),
        *,
        engine: Optional[str] = None,
        taudem_fast_path: Optional[Union[str, Path]] = None,
        search_paths: Optional[Sequence[Union[str, Path]]] = None,
        check_inputs: bool = True,
        working_dir: Optional[Union[str, Path]] = None,
        env: Optional[Mapping[str, str]] = None,
    ) -> Dict[str, Any]:
        """Choose the engine for one TauDEM tool call.

        Returns a dict with ``tool``, ``requested_engine``, ``engine`` (the engine
        that will run: ``"taudem-fast"`` or ``"taudem"``), ``reason``,
        ``taudem_fast_path`` and ``error``. ``error`` is set only when
        ``engine="taudem-fast"`` was requested and the call cannot run on it.

        In ``auto`` mode with ``check_inputs`` (the default), the raster inputs
        named in ``args`` that already exist are checked with
        ``taudem_fast_input_incompatibility``; if one is not a GeoTIFF that
        taudem-fast reads the way GDAL does, the call runs on C++ TauDEM and
        ``reason`` says why. Relative input paths resolve against
        ``working_dir`` (default: the current directory). ``engine="taudem-fast"``
        is not changed by this check; it logs a warning instead.
        """
        requested = HmsTauDEM.normalize_engine(engine)
        tool = str(tool_name).lower()
        selection: Dict[str, Any] = {
            "tool": tool,
            "requested_engine": requested,
            "engine": HmsTauDEM.ENGINE_TAUDEM,
            "reason": "engine='taudem' requested",
            "taudem_fast_path": None,
            "error": None,
        }
        if requested == HmsTauDEM.ENGINE_TAUDEM:
            return selection
        unsupported = HmsTauDEM.taudem_fast_unsupported(tool, args)
        fast_path, fast_source = (None, "")
        if unsupported is None:
            fast_path, fast_source = HmsTauDEM._resolve_taudem_fast(taudem_fast_path, search_paths)
        if unsupported is None and fast_path is not None and check_inputs:
            problem = HmsTauDEM._taudem_fast_input_problem(tool, args, working_dir, env=env)
            if problem and requested == HmsTauDEM.ENGINE_AUTO:
                selection["reason"] = f"C++ TauDEM fallback: {problem}"
                return selection
            if problem:
                logger.warning("taudem-fast %s requested although %s", tool, problem)
        if unsupported is None and fast_path is not None:
            selection.update(
                engine=HmsTauDEM.ENGINE_TAUDEM_FAST,
                reason=f"taudem-fast found via {fast_source}",
                taudem_fast_path=str(fast_path),
            )
            return selection
        why = unsupported or fast_source
        if requested == HmsTauDEM.ENGINE_TAUDEM_FAST:
            selection.update(
                engine=HmsTauDEM.ENGINE_TAUDEM_FAST,
                reason=why,
                error=f"engine='taudem-fast' cannot run '{tool}': {why}",
            )
            return selection
        selection["reason"] = f"C++ TauDEM fallback: {why}"
        return selection

    @staticmethod
    def _taudem_fast_input_problem(
        tool: str,
        args: Sequence[Union[str, Path, int, float]],
        working_dir: Optional[Union[str, Path]] = None,
        *,
        env: Optional[Mapping[str, str]] = None,
    ) -> Optional[str]:
        """Return the first reason an existing raster input of ``tool`` is unsafe for taudem-fast."""
        flags = HmsTauDEM.TAUDEM_FAST_INPUT_OPTIONS.get(str(tool).lower(), ())
        items = list(args)
        for index, arg in enumerate(items[:-1]):
            if not isinstance(arg, str) or arg not in flags:
                continue
            path = Path(items[index + 1])
            if not path.is_absolute() and working_dir is not None:
                path = Path(working_dir) / path
            if not path.is_file():
                continue  # produced by an earlier step or missing; nothing to check yet
            problem = HmsTauDEM.taudem_fast_input_incompatibility(path, env=env)
            if problem:
                return f"{arg} {path.name}: {problem}"
        return None

    @staticmethod
    def _lookup_env(
        mapping: Mapping[str, str],
        var_name: str,
    ) -> Tuple[bool, Optional[str]]:
        """Lookup an environment variable, case-insensitively on Windows."""
        if os.name == "nt":
            target = var_name.upper()
            found = False
            value: Optional[str] = None
            for key, val in mapping.items():
                if key.upper() == target:
                    found = True
                    value = str(val)
            return found, value
        if var_name in mapping:
            return True, str(mapping[var_name])
        return False, None

    @staticmethod
    def _worldfile_sidecars(path: Path) -> List[str]:
        candidates = [
            path.with_name(path.name + "w"),
            path.with_name(path.name + "W"),
            *(path.with_suffix(suffix) for suffix in (".tfw", ".tifw", ".tiffw", ".wld", ".TFW", ".TIFW", ".TIFFW", ".WLD")),
        ]
        found: List[str] = []
        seen = set()
        for sidecar in candidates:
            key = sidecar.name.lower() if os.name == "nt" else sidecar.name
            if key not in seen and sidecar.is_file():
                seen.add(key)
                found.append(sidecar.name)
        return found

    @staticmethod
    def _read_tiff_doubles(
        handle: Any,
        file_size: int,
        header_size: int,
        order: str,
        field_type: int,
        value_count: int,
        value_bytes: bytes,
        entry_size: int,
    ) -> Optional[Tuple[float, ...]]:
        """Read and validate a TIFF DOUBLE array tag within file bounds."""
        if field_type != 12 or value_count <= 0 or value_count > 6000:
            return None
        byte_len = value_count * 8
        if entry_size == 20 and byte_len <= 8:
            raw = value_bytes[:byte_len]
        else:
            offset_fmt = "I" if entry_size == 12 else "Q"
            val_offset = struct.unpack(order + offset_fmt, value_bytes[:4 if entry_size == 12 else 8])[0]
            if val_offset < header_size or val_offset + byte_len > file_size:
                return None
            handle.seek(val_offset)
            raw = handle.read(byte_len)
            if len(raw) != byte_len:
                return None
        values = struct.unpack(f"{order}{value_count}d", raw)
        if not all(math.isfinite(v) for v in values):
            return None
        return values

    @staticmethod
    def _inspect_tiff_georef(path: Path, *, check_taudem_fast: bool = True) -> Optional[str]:
        """Inspect a TIFF/BigTIFF header, first IFD, compression and GeoTIFF transform tags.

        When ``check_taudem_fast`` is ``True`` (the default), validates both
        taudem-fast compatibility (supported compression and complete next-IFD
        pointer) and embedded GeoTIFF transform tags. When ``False``, checks
        only whether the TIFF carries an embedded internal GeoTIFF transform
        that GDAL can read.
        """
        with open(path, "rb") as handle:
            file_size = os.fstat(handle.fileno()).st_size
            header = handle.read(16)
            if len(header) < 8 or header[:2] not in (b"II", b"MM"):
                return "not a GeoTIFF"
            order = "<" if header[:2] == b"II" else ">"
            magic = struct.unpack(order + "H", header[2:4])[0]
            if magic == 42:
                header_size = 8
                offset = struct.unpack(order + "I", header[4:8])[0]
                count_fmt, entry_size, count_fmt_size, next_ifd_size = "H", 12, 2, 4
            elif magic == 43:
                if len(header) < 16:
                    return "truncated BigTIFF header"
                offset_size, reserved = struct.unpack(order + "HH", header[4:8])
                if offset_size != 8 or reserved != 0:
                    return "invalid BigTIFF header"
                header_size = 16
                offset = struct.unpack(order + "Q", header[8:16])[0]
                count_fmt, entry_size, count_fmt_size, next_ifd_size = "Q", 20, 8, 8
            else:
                return "not a GeoTIFF"

            if offset < header_size or offset + count_fmt_size > file_size:
                return "malformed TIFF IFD offset"
            handle.seek(offset)
            raw_count = handle.read(count_fmt_size)
            if len(raw_count) != count_fmt_size:
                return "truncated TIFF IFD header"
            count = struct.unpack(order + count_fmt, raw_count)[0]
            if count > HmsTauDEM._TIFF_MAX_IFD_ENTRIES:
                return f"TIFF IFD has {count} entries (exceeds {HmsTauDEM._TIFF_MAX_IFD_ENTRIES}-entry guard)"
            required_tail = next_ifd_size if check_taudem_fast else 0
            if offset + count_fmt_size + count * entry_size + required_tail > file_size:
                return "truncated TIFF IFD"
            entries = handle.read(count * entry_size)
            if len(entries) != count * entry_size:
                return "truncated TIFF IFD"
            if check_taudem_fast:
                next_ifd = handle.read(next_ifd_size)
                if len(next_ifd) != next_ifd_size:
                    return "truncated TIFF IFD"

            seen_relevant: Dict[int, Tuple[int, int, bytes]] = {}
            relevant_tags = {259, 33550, 33922, 34264}
            for start in range(0, len(entries), entry_size):
                if entry_size == 12:
                    tag, field_type, value_count = struct.unpack(order + "HHI", entries[start:start + 8])
                    value_bytes = entries[start + 8:start + 12]
                else:
                    tag, field_type, value_count = struct.unpack(order + "HHQ", entries[start:start + 12])
                    value_bytes = entries[start + 12:start + 20]
                if tag in relevant_tags:
                    if tag in seen_relevant:
                        return f"duplicate TIFF tag {tag}"
                    seen_relevant[tag] = (field_type, value_count, value_bytes)

            if check_taudem_fast:
                if 259 in seen_relevant:
                    comp_type, comp_count, comp_bytes = seen_relevant[259]
                    if comp_type != 3 or comp_count != 1:
                        return "malformed TIFF Compression tag"
                    compression = struct.unpack(order + "H", comp_bytes[:2])[0]
                else:
                    compression = 1
                if compression not in HmsTauDEM.TAUDEM_FAST_COMPRESSIONS:
                    return f"TIFF compression {compression} is not none, LZW or Deflate"

            has_valid_transform = False
            if 34264 in seen_relevant:
                ft, vc, vb = seen_relevant[34264]
                matrix = HmsTauDEM._read_tiff_doubles(handle, file_size, header_size, order, ft, vc, vb, entry_size)
                if matrix is None or len(matrix) != 16:
                    return "malformed GeoTIFF ModelTransformationTag"
                det = matrix[0] * matrix[5] - matrix[1] * matrix[4]
                if det == 0.0:
                    return "degenerate GeoTIFF ModelTransformationTag"
                has_valid_transform = True

            has_scale = 33550 in seen_relevant
            has_tiepoint = 33922 in seen_relevant
            if has_scale and has_tiepoint:
                s_ft, s_vc, s_vb = seen_relevant[33550]
                t_ft, t_vc, t_vb = seen_relevant[33922]
                scale = HmsTauDEM._read_tiff_doubles(handle, file_size, header_size, order, s_ft, s_vc, s_vb, entry_size)
                tie = HmsTauDEM._read_tiff_doubles(handle, file_size, header_size, order, t_ft, t_vc, t_vb, entry_size)
                if scale is None or len(scale) != 3 or scale[0] <= 0.0 or scale[1] <= 0.0:
                    return "malformed GeoTIFF ModelPixelScaleTag"
                if tie is None or len(tie) < 6 or len(tie) % 6 != 0:
                    return "malformed GeoTIFF ModelTiepointTag"
                has_valid_transform = True

            if not has_valid_transform:
                sidecars = HmsTauDEM._worldfile_sidecars(path)
                where = f" (GDAL reads it from {sidecars[0]})" if sidecars else ""
                return f"georeferencing is not stored in the GeoTIFF{where}"
        return None

    @staticmethod
    def _pam_aux_geotransform_problem(aux_path: Path) -> Optional[str]:
        """Return a reason if a PAM ``.aux.xml`` sidecar supplies an effective GeoTransform."""
        try:
            size = aux_path.stat().st_size
            if size > HmsTauDEM._PAM_MAX_BYTES:
                return f"{aux_path.name} exceeds {HmsTauDEM._PAM_MAX_BYTES // (1024 * 1024)} MiB; falling back to C++ TauDEM"
            raw = aux_path.read_bytes()
        except OSError as exc:
            return f"cannot read {aux_path.name} ({exc})"
        try:
            root = ET.fromstring(raw)
        except (ET.ParseError, LookupError):
            return None  # GDAL ignores malformed or unrecognized-encoding PAM XML
        # GDAL's CPLXML ignores XML namespaces and compares element names case-insensitively.
        if root.tag.rsplit("}", 1)[-1].lower() != "pamdataset":
            return None
        for child in root:
            if child.tag.rsplit("}", 1)[-1].lower() != "geotransform":
                continue
            text = (child.text or "").strip()
            if not text:
                continue
            # Treat any non-empty <GeoTransform> conservatively: GDAL's CPLAtof accepts trailing
            # garbage (e.g. "400000junk") and still overrides the embedded geotransform.
            return f"{aux_path.name} overrides the GeoTIFF's geotransform"
        return None

    @staticmethod
    def _pam_enabled(merged_env: Mapping[str, str]) -> bool:
        """Return False when ``GDAL_PAM_ENABLED`` explicitly disables PAM sidecars."""
        has_pam, raw_pam = HmsTauDEM._lookup_env(merged_env, "GDAL_PAM_ENABLED")
        if has_pam and raw_pam is not None:
            # GDAL's CPLTestBool matches exact tokens without trimming surrounding whitespace.
            if raw_pam.upper() in {"NO", "FALSE", "0", "OFF"}:
                return False
        return True

    @staticmethod
    def _gdal_georef_sources_state(
        path: Path,
        env: Optional[Mapping[str, str]] = None,
    ) -> Tuple[Optional[str], bool, bool, bool, bool]:
        """Evaluate ``GDAL_GEOREF_SOURCES`` and ``GDAL_PAM_ENABLED`` for ``path``.

        Returns ``(conflict_reason, pam_before_internal, pam_in_sources, env_was_set, pam_enabled)``.
        ``conflict_reason`` is non-None when ``GDAL_GEOREF_SOURCES`` excludes or
        overrides ``INTERNAL`` GeoTIFF tags (which neither taudem-fast nor older
        bundled C++ TauDEM/GDAL builds can honor reliably).
        """
        merged_env = HmsTauDEM._runtime_env(env=env)
        pam_enabled = HmsTauDEM._pam_enabled(merged_env)
        has_sources, raw_sources = HmsTauDEM._lookup_env(merged_env, "GDAL_GEOREF_SOURCES")
        if not has_sources:
            return None, pam_enabled, pam_enabled, False, pam_enabled
        sources_text = raw_sources or ""
        if not sources_text:
            return "GDAL_GEOREF_SOURCES='' disables INTERNAL GeoTIFF georeferencing", False, False, True, pam_enabled
        # GDAL splits on commas without trimming spaces around tokens (e.g. " INTERNAL" does not match INTERNAL).
        tokens = [tok.upper() for tok in sources_text.split(",")]
        if "INTERNAL" not in tokens:
            return f"GDAL_GEOREF_SOURCES={sources_text!r} excludes INTERNAL GeoTIFF georeferencing", False, ("PAM" in tokens and pam_enabled), True, pam_enabled
        internal_idx = tokens.index("INTERNAL")
        preceding = tokens[:internal_idx]
        if "WORLDFILE" in preceding:
            sidecars = HmsTauDEM._worldfile_sidecars(path)
            if sidecars:
                return f"GDAL_GEOREF_SOURCES={sources_text!r} prefers {sidecars[0]} over INTERNAL GeoTIFF tags", False, ("PAM" in tokens and pam_enabled), True, pam_enabled
        if "TABFILE" in preceding:
            if any(path.with_suffix(ext).is_file() for ext in (".tab", ".TAB")):
                return f"GDAL_GEOREF_SOURCES={sources_text!r} prefers TAB sidecar over INTERNAL GeoTIFF tags", False, ("PAM" in tokens and pam_enabled), True, pam_enabled
        unknown_before = [tok for tok in preceding if tok not in {"PAM", "WORLDFILE", "TABFILE", "NONE"}]
        if unknown_before:
            return f"GDAL_GEOREF_SOURCES={sources_text!r} has unrecognized source before INTERNAL", False, ("PAM" in tokens and pam_enabled), True, pam_enabled
        pam_before = ("PAM" in preceding) and pam_enabled
        pam_in_sources = ("PAM" in tokens) and pam_enabled
        return None, pam_before, pam_in_sources, True, pam_enabled

    @staticmethod
    def _step_georef_sources_conflict(
        tool: str,
        args: Sequence[Union[str, Path, int, float]],
        working_dir: Optional[Union[str, Path]],
        selected_engine: str,
        env: Optional[Mapping[str, str]],
    ) -> Optional[str]:
        """Return an error if ``GDAL_GEOREF_SOURCES`` cannot be honored by ``selected_engine``."""
        flags = HmsTauDEM._ALL_RASTER_INPUT_OPTIONS.get(str(tool).lower(), ())
        items = list(args)
        for index, arg in enumerate(items[:-1]):
            if not isinstance(arg, str) or arg not in flags:
                continue
            path = Path(items[index + 1])
            if not path.is_absolute() and working_dir is not None:
                path = Path(working_dir) / path
            if not path.is_file():
                continue
            conflict, pam_before, pam_in_sources, env_was_set, pam_enabled = HmsTauDEM._gdal_georef_sources_state(
                path, env=env
            )
            if conflict:
                return (
                    f"{arg} {path.name}: {conflict}; TauDEM binaries cannot reliably honor "
                    "GDAL_GEOREF_SOURCES overrides without silently writing the embedded GeoTIFF grid"
                )
            if selected_engine == HmsTauDEM.ENGINE_TAUDEM:
                aux = path.with_name(path.name + ".aux.xml")
                if aux.is_file() and HmsTauDEM._pam_aux_geotransform_problem(aux):
                    if not pam_enabled or (env_was_set and not pam_in_sources):
                        return (
                            f"{arg} {path.name}: PAM georeferencing for {aux.name} is disabled by "
                            "GDAL_GEOREF_SOURCES/GDAL_PAM_ENABLED, which older C++ TauDEM GDAL builds may ignore"
                        )
                    if env_was_set and not pam_before:
                        try:
                            has_internal = HmsTauDEM._inspect_tiff_georef(path, check_taudem_fast=False) is None
                        except OSError:
                            has_internal = False
                        if has_internal:
                            return (
                                f"{arg} {path.name}: GDAL_GEOREF_SOURCES ranks INTERNAL ahead of PAM for "
                                f"{aux.name}, which older C++ TauDEM GDAL builds ignore"
                            )
        return None

    @staticmethod
    @log_call
    def taudem_fast_input_incompatibility(
        raster_path: Union[str, Path],
        *,
        env: Optional[Mapping[str, str]] = None,
    ) -> Optional[str]:
        """Return why taudem-fast may misread a raster input, or ``None`` if it reads it like GDAL.

        taudem-fast reads GeoTIFFs only and takes the georeferencing from the
        GeoTIFF tags. GDAL, and so C++ TauDEM, also reads a ``.tfw``/``.tiffw``/
        ``.wld`` world file when the tags are missing and a ``GeoTransform`` in
        a ``.aux.xml`` sidecar over the tags. Older taudem-fast versions exit 0
        on such inputs and write outputs on the wrong grid
        (gpt-cmdr/TauDEM-fast#14). The check reads only the TIFF header, first
        directory, transform tags, and any ``.aux.xml`` sidecar:

        - the file must be a valid TIFF or BigTIFF;
        - its compression must be none, LZW or Deflate;
        - it must carry a valid ``ModelTransformationTag`` or valid
          ``ModelPixelScaleTag`` + ``ModelTiepointTag``;
        - ``GDAL_GEOREF_SOURCES`` must not override or exclude ``INTERNAL``;
        - no ``.aux.xml`` sidecar may hold an effective PAM ``GeoTransform``
          ahead of ``INTERNAL`` (unless ``GDAL_PAM_ENABLED=NO``).

        Args:
            raster_path: Raster to check. It must exist.
            env: Optional child environment overrides (used to inspect
                ``GDAL_GEOREF_SOURCES`` and ``GDAL_PAM_ENABLED``).

        Returns:
            A short reason, or ``None`` when taudem-fast can read the raster.
        """
        path = Path(raster_path)
        try:
            tiff_problem = HmsTauDEM._inspect_tiff_georef(path)
        except OSError as exc:
            return f"cannot read the raster header ({exc})"
        if tiff_problem:
            return tiff_problem

        conflict, pam_before, _pam_in_sources, _env_was_set, _pam_enabled = HmsTauDEM._gdal_georef_sources_state(
            path, env=env
        )
        if conflict:
            return conflict

        if pam_before:
            aux = path.with_name(path.name + ".aux.xml")
            if aux.is_file():
                pam_problem = HmsTauDEM._pam_aux_geotransform_problem(aux)
                if pam_problem:
                    return pam_problem
        return None

    @staticmethod
    def _taudem_fast_threads(
        threads: Optional[Union[int, str]],
        mpi_processes: Optional[int],
        env: Optional[Mapping[str, str]],
    ) -> Tuple[Optional[int], str]:
        """Return ``(thread count to set or None, source)`` for a taudem-fast child process.

        Validates ``threads`` before checking caller environment overrides, and
        resolves ``RAYON_NUM_THREADS`` against the merged child environment
        (case-insensitively on Windows). Any explicit ``RAYON_NUM_THREADS``
        present in the merged child environment (including an empty string in
        ``env``) is preserved verbatim.
        """
        requested_threads: Optional[int]
        requested_source: str
        if threads is None:
            requested_threads = None
            requested_source = "not set; taudem-fast uses every core"
        elif threads == HmsTauDEM.THREADS_FROM_MPI:
            if mpi_processes is None or isinstance(mpi_processes, bool) or int(mpi_processes) < 1:
                requested_threads = None
                requested_source = "threads='mpi_processes' without mpi_processes; taudem-fast uses every core"
            else:
                requested_threads = max(int(mpi_processes), 1)
                requested_source = "mpi_processes"
        elif isinstance(threads, bool) or not isinstance(threads, int) or threads < 1:
            raise ValueError(
                f"threads={threads!r}: use a positive integer, {HmsTauDEM.THREADS_FROM_MPI!r} or None"
            )
        else:
            requested_threads = threads
            requested_source = "threads"

        var = HmsTauDEM.RAYON_THREADS_ENV_VAR
        merged_env = HmsTauDEM._runtime_env(env=env)
        present, caller_value = HmsTauDEM._lookup_env(merged_env, var)
        if present:
            shown = caller_value if caller_value else "''"
            return None, f"{var}={shown} set by the caller"
        return requested_threads, requested_source

    @staticmethod
    def _utc_now() -> str:
        """Return a compact UTC timestamp."""
        return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    @staticmethod
    def _json_default(value: Any) -> Any:
        """Serialize pathlib objects inside JSON payloads."""
        if isinstance(value, Path):
            return str(value)
        raise TypeError(f"Object of type {type(value).__name__} is not JSON serializable")

    @staticmethod
    def _write_json(path: Path, payload: Mapping[str, Any]) -> Dict[str, Any]:
        """Write JSON with stable formatting."""
        existed = path.exists()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(payload, indent=2, default=HmsTauDEM._json_default) + "\n",
            encoding="utf-8",
        )
        return {"status": "updated" if existed else "created", "bytes": path.stat().st_size}

    @staticmethod
    def _tool_names(tool_name: str) -> Sequence[str]:
        """Return executable name candidates for a TauDEM tool."""
        normalized = str(tool_name).lower()
        return HmsTauDEM.TOOL_CANDIDATES.get(normalized, (tool_name,))

    @staticmethod
    def _candidate_search_paths(search_paths: Optional[Sequence[Union[str, Path]]] = None) -> List[Path]:
        """Collect plausible TauDEM search directories."""
        explicit_candidates: List[Path] = []
        fallback_candidates: List[Path] = []

        def add_path(path_value: Optional[Union[str, Path]], bucket: List[Path]) -> None:
            if not path_value:
                return
            path = Path(path_value)
            if path.is_file():
                bucket.append(path.parent)
            else:
                bucket.append(path)

        for item in search_paths or ():
            add_path(item, explicit_candidates)

        for well_known_path in (
            Path(r"C:\Program Files\Microsoft MPI\Bin"),
            Path(r"C:\Program Files\TauDEM\TauDEM5Exe"),
            Path(r"C:\Program Files\TauDEM"),
        ):
            add_path(well_known_path, fallback_candidates)

        for env_name in ("TAUDEM_HOME", "HEC_HMS_HOME"):
            env_value = os.environ.get(env_name)
            if env_value:
                env_path = Path(env_value)
                add_path(env_path, fallback_candidates)
                add_path(env_path / "bin", fallback_candidates)
                add_path(env_path / "bin" / "taudem", fallback_candidates)

        try:
            from .HmsJython import HmsJython

            hms_install = HmsJython.find_hms_executable()
            if hms_install:
                add_path(hms_install, fallback_candidates)
                add_path(hms_install / "bin", fallback_candidates)
                add_path(hms_install / "bin" / "taudem", fallback_candidates)
        except Exception:  # pragma: no cover - defensive only
            pass

        path_env = os.environ.get("PATH", "")
        for item in path_env.split(os.pathsep):
            if item:
                add_path(item, fallback_candidates)

        candidates = explicit_candidates + fallback_candidates

        unique_candidates: List[Path] = []
        seen: set[str] = set()
        for candidate in candidates:
            candidate_str = str(candidate)
            if candidate_str not in seen:
                seen.add(candidate_str)
                unique_candidates.append(candidate)
        return unique_candidates

    @staticmethod
    @log_call
    def find_executable(
        tool_name: str,
        search_paths: Optional[Sequence[Union[str, Path]]] = None,
    ) -> Optional[Path]:
        """Find a TauDEM executable by name."""
        direct_path = Path(str(tool_name))
        if direct_path.exists():
            return direct_path.resolve()

        explicit_dirs: List[Path] = []
        for item in search_paths or ():
            path = Path(item)
            explicit_dirs.append(path.parent if path.is_file() else path)

        fallback_dirs = HmsTauDEM._candidate_search_paths(None)
        name_candidates: List[str] = []
        for base_name in HmsTauDEM._tool_names(tool_name):
            if Path(base_name).suffix:
                name_candidates.append(base_name)
            else:
                name_candidates.extend(
                    [base_name, f"{base_name}.exe", f"{base_name}.cmd", f"{base_name}.bat"]
                )

        for name in name_candidates:
            for directory in explicit_dirs:
                candidate = directory / name
                if candidate.exists():
                    return candidate.resolve()
        for name in name_candidates:
            for directory in fallback_dirs:
                candidate = directory / name
                if candidate.exists():
                    return candidate.resolve()
        for name in name_candidates:
            which_match = shutil.which(name)
            if which_match:
                return Path(which_match).resolve()
        return None

    @staticmethod
    @log_call
    def validate_environment(
        required_tools: Optional[Sequence[str]] = None,
        search_paths: Optional[Sequence[Union[str, Path]]] = None,
        mpi_processes: Optional[int] = None,
        *,
        engine: Optional[str] = None,
        taudem_fast_path: Optional[Union[str, Path]] = None,
        tool_options: Optional[Mapping[str, Sequence[Union[str, Path]]]] = None,
        working_dir: Optional[Union[str, Path]] = None,
        env: Optional[Mapping[str, str]] = None,
    ) -> Dict[str, Any]:
        """Validate TauDEM tool discovery for the requested workflow.

        Each tool is planned on an engine (see ``resolve_engine``). The returned
        ``engines`` map is a preflight plan: it inspects any existing raster
        inputs named in ``tool_options`` (such as ``{"pitremove": ("-z", dem)}``),
        while later intermediate rasters are checked when each step runs.
        ``tools`` maps a tool to the executable that will run it: taudem-fast
        for tools it runs, the C++ executable otherwise. ``mpiexec`` is required
        only when ``mpi_processes`` is set and at least one tool runs on C++
        TauDEM. ``tool_options`` lists options a tool will be called with (for
        example ``{"streamnet": ["-o"]}``) so the plan matches the run.
        """
        tools = list(required_tools or HmsTauDEM.STANDARD_STEP_ORDER)
        requested = HmsTauDEM.normalize_engine(engine)

        resolved_tools: Dict[str, Optional[Path]] = {}
        engines: Dict[str, Optional[str]] = {}
        engine_reasons: Dict[str, str] = {}
        missing_tools: List[str] = []
        for tool in tools:
            if str(tool).lower() == "mpiexec":
                executable = HmsTauDEM.find_executable(tool, search_paths=search_paths)
                resolved_tools[tool] = executable
                if executable is None:
                    missing_tools.append(tool)
                continue
            selection = HmsTauDEM.resolve_engine(
                tool,
                (tool_options or {}).get(str(tool).lower(), ()),
                engine=requested,
                taudem_fast_path=taudem_fast_path,
                search_paths=search_paths,
                working_dir=working_dir,
                env=env,
            )
            engine_reasons[tool] = selection["error"] or selection["reason"]
            if selection["error"]:
                engines[tool] = None
                resolved_tools[tool] = None
                missing_tools.append(tool)
                continue
            engines[tool] = selection["engine"]
            if selection["engine"] == HmsTauDEM.ENGINE_TAUDEM_FAST:
                executable = Path(selection["taudem_fast_path"])
            else:
                executable = HmsTauDEM.find_executable(tool, search_paths=search_paths)
            resolved_tools[tool] = executable
            if executable is None:
                missing_tools.append(tool)

        if (
            mpi_processes is not None
            and mpi_processes >= 1
            and "mpiexec" not in resolved_tools
            and any(value == HmsTauDEM.ENGINE_TAUDEM for value in engines.values())
        ):
            tools.append("mpiexec")
            executable = HmsTauDEM.find_executable("mpiexec", search_paths=search_paths)
            resolved_tools["mpiexec"] = executable
            if executable is None:
                missing_tools.append("mpiexec")

        fast_path, fast_source = HmsTauDEM._resolve_taudem_fast(taudem_fast_path, search_paths)
        return {
            "available": not missing_tools,
            "required_tools": tools,
            "search_paths": [str(path) for path in HmsTauDEM._candidate_search_paths(search_paths)],
            "tools": {tool: str(path) if path else None for tool, path in resolved_tools.items()},
            "missing_tools": missing_tools,
            "requested_engine": requested,
            "engines": engines,
            "engine_reasons": engine_reasons,
            "taudem_fast": {
                "path": str(fast_path) if fast_path else None,
                "source": fast_source,
                "version": HmsTauDEM.taudem_fast_version(fast_path) if fast_path else None,
            },
        }

    @staticmethod
    def create_workspace(workspace_root: Union[str, Path], run_name: str = "standard") -> Dict[str, Path]:
        """Create the standard TauDEM run layout under a study workspace."""
        workspace_root = Path(workspace_root)
        run_root = workspace_root / "raw" / "taudem_runs" / run_name
        logs_dir = run_root / "logs"
        run_root.mkdir(parents=True, exist_ok=True)
        logs_dir.mkdir(parents=True, exist_ok=True)
        return {
            "workspace_root": workspace_root,
            "run_root": run_root,
            "logs": logs_dir,
        }

    @staticmethod
    def _runtime_env(
        search_paths: Optional[Sequence[Union[str, Path]]] = None,
        env: Optional[Mapping[str, str]] = None,
    ) -> Dict[str, str]:
        """Build the runtime environment for TauDEM subprocesses."""
        runtime_env = os.environ.copy()
        if env:
            if os.name == "nt":
                upper_map = {k.upper(): k for k in runtime_env}
                for key, value in env.items():
                    existing = upper_map.get(key.upper())
                    if existing is not None and existing != key:
                        del runtime_env[existing]
                    runtime_env[key] = str(value)
                    upper_map[key.upper()] = key
            else:
                runtime_env.update({key: str(value) for key, value in env.items()})
        candidate_paths = [str(path) for path in HmsTauDEM._candidate_search_paths(search_paths)]
        if candidate_paths:
            path_key = "PATH"
            if os.name == "nt":
                for k in runtime_env:
                    if k.upper() == "PATH":
                        path_key = k
                        break
            runtime_env[path_key] = os.pathsep.join(candidate_paths + [runtime_env.get(path_key, "")])
        return runtime_env

    @staticmethod
    def _resolve_output_paths(
        expected_outputs: Optional[Mapping[str, Union[str, Path]]],
        run_root: Path,
    ) -> Dict[str, Path]:
        """Resolve expected step output paths against the subprocess working directory."""
        resolved: Dict[str, Path] = {}
        for name, raw_path in (expected_outputs or {}).items():
            path = Path(raw_path)
            if not path.is_absolute():
                path = run_root / path
            resolved[name] = path
        return resolved

    @staticmethod
    def _standard_output_paths(run_root: Path, outlet_path: Union[str, Path]) -> Dict[str, Path]:
        """Return the deterministic output layout for a standard TauDEM run."""
        outlet_suffix = Path(outlet_path).suffix or ".shp"
        return {
            "fel": run_root / "fel.tif",
            "p": run_root / "p.tif",
            "sd8": run_root / "sd8.tif",
            "ad8": run_root / "ad8.tif",
            "src": run_root / "src.tif",
            "outlet_snapped": run_root / f"outlet_snapped{outlet_suffix}",
            "ord": run_root / "ord.tif",
            "tree": run_root / "tree.dat",
            "coord": run_root / "coord.dat",
            "net": run_root / "net.shp",
            "w": run_root / "w.tif",
            "plen": run_root / "plen.tif",
            "tlen": run_root / "tlen.tif",
            "gord": run_root / "gord.tif",
            "command_manifest": run_root / "taudem_command_manifest.json",
            "run_report": run_root / "taudem_run_report.json",
        }

    @staticmethod
    def _artifact_catalog(
        output_paths: Mapping[str, Path],
        *,
        include_gridnet: bool = False,
    ) -> List[Dict[str, Any]]:
        """Build the artifact list for the standard TauDEM run."""
        specs = [
            ("fel", "raster", "tif", "Pit-removed DEM."),
            ("p", "raster", "tif", "D8 flow direction grid."),
            ("sd8", "raster", "tif", "D8 slope grid."),
            ("ad8", "raster", "tif", "D8 contributing area grid."),
            ("src", "raster", "tif", "Stream raster after thresholding."),
            ("outlet_snapped", "vector", output_paths["outlet_snapped"].suffix.lstrip("."), "Outlet snapped to the stream network."),
            ("ord", "raster", "tif", "Grid of stream order values."),
            ("tree", "table", "dat", "Stream topology tree output."),
            ("coord", "table", "dat", "Stream network coordinates table."),
            ("net", "vector", "shp", "Stream network vector output."),
            ("w", "raster", "tif", "Watershed grid output."),
        ]
        if include_gridnet:
            specs.extend(
                [
                    ("plen", "raster", "tif", "Longest path length grid."),
                    ("tlen", "raster", "tif", "Total path length grid."),
                    ("gord", "raster", "tif", "Grid network order output."),
                ]
            )
        specs.extend(
            [
                ("command_manifest", "report", "json", "Machine-readable TauDEM command manifest."),
                ("run_report", "report", "json", "High-level TauDEM run summary."),
            ]
        )

        artifacts: List[Dict[str, Any]] = []
        for artifact_id, artifact_type, fmt, description in specs:
            path = output_paths[artifact_id]
            entry = {
                "id": artifact_id,
                "artifact_type": artifact_type,
                "format": fmt,
                "description": description,
                "path": str(path),
                "status": "created" if path.exists() else "planned",
            }
            if path.exists():
                entry["bytes"] = path.stat().st_size
            artifacts.append(entry)
        return artifacts

    @staticmethod
    def _artifact_rows(artifacts: Sequence[Mapping[str, Any]]) -> List[Dict[str, Any]]:
        """Build compact report rows from artifact entries."""
        return [{"id": artifact["id"], "path": artifact["path"], "status": artifact["status"]} for artifact in artifacts]

    @staticmethod
    def _run_step(
        step_name: str,
        args: Sequence[Union[str, Path, int, float]],
        *,
        run_root: Union[str, Path],
        search_paths: Optional[Sequence[Union[str, Path]]] = None,
        executable_path: Optional[Union[str, Path]] = None,
        expected_outputs: Optional[Mapping[str, Union[str, Path]]] = None,
        timeout: int = DEFAULT_EXECUTION_TIMEOUT,
        mpi_processes: Optional[int] = None,
        mpiexec_path: Optional[Union[str, Path]] = None,
        env: Optional[Mapping[str, str]] = None,
        engine: Optional[str] = None,
        taudem_fast_path: Optional[Union[str, Path]] = None,
        threads: Optional[Union[int, str]] = None,
    ) -> Dict[str, Any]:
        """Execute one TauDEM step and capture logs plus machine-readable status.

        The step runs on the engine chosen by ``resolve_engine``. An explicit
        ``executable_path`` is a C++ TauDEM executable and is honored unless
        ``engine="taudem-fast"``. On taudem-fast, ``mpi_processes`` launches no
        MPI; ``streamnet`` receives ``--emulate-ranks mpi_processes`` so link
        numbering matches ``mpiexec -n mpi_processes streamnet``.

        ``threads`` caps taudem-fast's worker threads by setting
        ``RAYON_NUM_THREADS`` for the child process: a positive integer, or
        ``"mpi_processes"`` to use ``mpi_processes``. ``None`` (the default)
        sets nothing, so taudem-fast uses every core. A ``RAYON_NUM_THREADS``
        already set in ``env`` or the environment is never overridden. C++
        TauDEM steps ignore ``threads``.
        """
        run_root = Path(run_root)
        logs_dir = run_root / "logs"
        logs_dir.mkdir(parents=True, exist_ok=True)
        stdout_path = logs_dir / f"{step_name}.stdout.log"
        stderr_path = logs_dir / f"{step_name}.stderr.log"

        requested_engine = HmsTauDEM.normalize_engine(engine)
        if executable_path and requested_engine == HmsTauDEM.ENGINE_AUTO:
            selection = {
                "engine": HmsTauDEM.ENGINE_TAUDEM,
                "reason": "explicit executable_path",
                "error": None,
                "taudem_fast_path": None,
            }
        else:
            selection = HmsTauDEM.resolve_engine(
                step_name,
                args,
                engine=requested_engine,
                taudem_fast_path=taudem_fast_path,
                search_paths=search_paths,
                working_dir=run_root,
                env=env,
            )
        selected_engine = selection["engine"]
        engine_fields = {"engine": selected_engine, "engine_reason": selection["error"] or selection["reason"]}
        resolved_outputs = HmsTauDEM._resolve_output_paths(expected_outputs, run_root)

        def early_failure(error_message: str) -> Dict[str, Any]:
            stdout_path.write_text("", encoding="utf-8")
            stderr_path.write_text(error_message + "\n", encoding="utf-8")
            return {
                "step": step_name,
                "tool": step_name,
                "status": "failed",
                "started_at": HmsTauDEM._utc_now(),
                "finished_at": HmsTauDEM._utc_now(),
                "duration_seconds": 0.0,
                "exit_code": None,
                "command": [],
                "stdout_log": str(stdout_path),
                "stderr_log": str(stderr_path),
                "outputs": {name: str(path) for name, path in resolved_outputs.items()},
                "missing_outputs": list(resolved_outputs.keys()),
                "error": error_message,
                **engine_fields,
            }

        if selection["error"]:
            logger.error("TauDEM %s: %s", step_name, selection["error"])
            return early_failure(selection["error"])

        georef_conflict = HmsTauDEM._step_georef_sources_conflict(
            step_name, args, run_root, selected_engine, env
        )
        if georef_conflict:
            logger.error("TauDEM %s: %s", step_name, georef_conflict)
            return early_failure(georef_conflict)

        command: List[str] = []
        if selected_engine == HmsTauDEM.ENGINE_TAUDEM_FAST:
            command.extend([selection["taudem_fast_path"], str(step_name).lower()])
            command.extend(str(arg) for arg in args)
            if (
                str(step_name).lower() == "streamnet"
                and mpi_processes is not None
                and mpi_processes >= 1
                and "--emulate-ranks" not in command
            ):
                command.extend(["--emulate-ranks", str(max(int(mpi_processes), 1))])
            thread_count, thread_source = HmsTauDEM._taudem_fast_threads(threads, mpi_processes, env)
            fast_env = dict(env or {})
            if thread_count is not None:
                fast_env[HmsTauDEM.RAYON_THREADS_ENV_VAR] = str(thread_count)
            engine_fields = {**engine_fields, "threads": thread_count, "threads_source": thread_source}
            logger.info("TauDEM %s: taudem-fast (%s)", step_name, selection["reason"])
            return HmsTauDEM._execute(
                step_name,
                command,
                run_root=run_root,
                stdout_path=stdout_path,
                stderr_path=stderr_path,
                expected_outputs=expected_outputs,
                timeout=timeout,
                search_paths=search_paths,
                env=fast_env or None,
                engine_fields=engine_fields,
            )

        executable = Path(executable_path).resolve() if executable_path else HmsTauDEM.find_executable(step_name, search_paths=search_paths)
        if executable is None:
            return early_failure(f"Executable not found for step '{step_name}'.")

        if mpi_processes is not None and mpi_processes >= 1:
            mpi_executable = (
                Path(mpiexec_path).resolve()
                if mpiexec_path
                else HmsTauDEM.find_executable("mpiexec", search_paths=search_paths)
            )
            if mpi_executable is None:
                return early_failure("MPI execution requested but mpiexec could not be found.")
            command.extend([str(mpi_executable), "-n", str(max(int(mpi_processes), 1))])

        command.append(str(executable))
        command.extend(str(arg) for arg in args)
        logger.info("TauDEM %s: C++ TauDEM (%s)", step_name, selection["reason"])
        return HmsTauDEM._execute(
            step_name,
            command,
            run_root=run_root,
            stdout_path=stdout_path,
            stderr_path=stderr_path,
            expected_outputs=expected_outputs,
            timeout=timeout,
            search_paths=search_paths,
            env=env,
            engine_fields=engine_fields,
        )

    @staticmethod
    def _execute(
        step_name: str,
        command: List[str],
        *,
        run_root: Path,
        stdout_path: Path,
        stderr_path: Path,
        expected_outputs: Optional[Mapping[str, Union[str, Path]]],
        timeout: int,
        search_paths: Optional[Sequence[Union[str, Path]]],
        env: Optional[Mapping[str, str]],
        engine_fields: Mapping[str, Any],
    ) -> Dict[str, Any]:
        """Run one prepared TauDEM command and return its machine-readable step result."""
        started_at = datetime.now(timezone.utc)
        runtime_env = HmsTauDEM._runtime_env(search_paths=search_paths, env=env)
        output_paths = HmsTauDEM._resolve_output_paths(expected_outputs, run_root)

        try:
            process = subprocess.run(
                command,
                cwd=str(run_root),
                capture_output=True,
                text=True,
                timeout=timeout,
                env=runtime_env,
            )
            stdout_text = process.stdout or ""
            stderr_text = process.stderr or ""
            stdout_path.write_text(stdout_text, encoding="utf-8")
            stderr_path.write_text(stderr_text, encoding="utf-8")
            exit_code = process.returncode
        except subprocess.TimeoutExpired as exc:
            stdout_text = exc.stdout or ""
            stderr_text = (exc.stderr or "") + f"\nTimed out after {timeout} seconds."
            stdout_path.write_text(stdout_text, encoding="utf-8")
            stderr_path.write_text(stderr_text, encoding="utf-8")
            finished_at = datetime.now(timezone.utc)
            return {
                "step": step_name,
                "tool": step_name,
                "status": "failed",
                "started_at": started_at.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "finished_at": finished_at.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "duration_seconds": round((finished_at - started_at).total_seconds(), 3),
                "exit_code": None,
                "command": command,
                "stdout_log": str(stdout_path),
                "stderr_log": str(stderr_path),
                "outputs": {name: str(path) for name, path in output_paths.items()},
                "missing_outputs": list(output_paths.keys()),
                "error": f"Timed out after {timeout} seconds.",
                **engine_fields,
            }
        except Exception as exc:  # pragma: no cover - defensive only
            stderr_path.write_text(str(exc) + "\n", encoding="utf-8")
            stdout_path.write_text("", encoding="utf-8")
            finished_at = datetime.now(timezone.utc)
            return {
                "step": step_name,
                "tool": step_name,
                "status": "failed",
                "started_at": started_at.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "finished_at": finished_at.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "duration_seconds": round((finished_at - started_at).total_seconds(), 3),
                "exit_code": None,
                "command": command,
                "stdout_log": str(stdout_path),
                "stderr_log": str(stderr_path),
                "outputs": {name: str(path) for name, path in output_paths.items()},
                "missing_outputs": list(output_paths.keys()),
                "error": str(exc),
                **engine_fields,
            }

        finished_at = datetime.now(timezone.utc)
        missing_outputs = [name for name, path in output_paths.items() if not path.exists()]
        status = "completed" if exit_code == 0 and not missing_outputs else "failed"
        error = None
        if exit_code != 0:
            error = f"Step '{step_name}' exited with code {exit_code}."
        elif missing_outputs:
            error = f"Step '{step_name}' completed without creating expected outputs: {', '.join(missing_outputs)}."

        return {
            "step": step_name,
            "tool": step_name,
            "status": status,
            "started_at": started_at.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "finished_at": finished_at.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "duration_seconds": round((finished_at - started_at).total_seconds(), 3),
            "exit_code": exit_code,
            "command": command,
            "stdout_log": str(stdout_path),
            "stderr_log": str(stderr_path),
            "outputs": {name: str(path) for name, path in output_paths.items()},
            "missing_outputs": missing_outputs,
            "error": error,
            **engine_fields,
        }

    @staticmethod
    def pitremove(
        dem_path: Union[str, Path],
        fel_path: Union[str, Path],
        **kwargs: Any,
    ) -> Dict[str, Any]:
        """Run TauDEM `pitremove`."""
        return HmsTauDEM._run_step(
            "pitremove",
            ["-z", dem_path, "-fel", fel_path],
            expected_outputs={"fel": fel_path},
            **kwargs,
        )

    @staticmethod
    def d8flowdir(
        fel_path: Union[str, Path],
        p_path: Union[str, Path],
        sd8_path: Union[str, Path],
        **kwargs: Any,
    ) -> Dict[str, Any]:
        """Run TauDEM `d8flowdir`."""
        return HmsTauDEM._run_step(
            "d8flowdir",
            ["-fel", fel_path, "-p", p_path, "-sd8", sd8_path],
            expected_outputs={"p": p_path, "sd8": sd8_path},
            **kwargs,
        )

    @staticmethod
    def aread8(
        p_path: Union[str, Path],
        ad8_path: Union[str, Path],
        *,
        outlet_path: Optional[Union[str, Path]] = None,
        **kwargs: Any,
    ) -> Dict[str, Any]:
        """Run TauDEM `aread8`."""
        args: List[Union[str, Path]] = ["-p", p_path, "-ad8", ad8_path]
        if outlet_path is not None:
            args.extend(["-o", outlet_path])
        return HmsTauDEM._run_step(
            "aread8",
            args,
            expected_outputs={"ad8": ad8_path},
            **kwargs,
        )

    @staticmethod
    def threshold(
        ad8_path: Union[str, Path],
        src_path: Union[str, Path],
        threshold_value: Union[int, float],
        **kwargs: Any,
    ) -> Dict[str, Any]:
        """Run TauDEM `threshold`."""
        return HmsTauDEM._run_step(
            "threshold",
            ["-ssa", ad8_path, "-src", src_path, "-thresh", threshold_value],
            expected_outputs={"src": src_path},
            **kwargs,
        )

    @staticmethod
    def moveoutletstostrm(
        p_path: Union[str, Path],
        src_path: Union[str, Path],
        outlet_path: Union[str, Path],
        snapped_outlet_path: Union[str, Path],
        *,
        max_distance: Optional[Union[int, float]] = None,
        **kwargs: Any,
    ) -> Dict[str, Any]:
        """Run TauDEM `moveoutletstostrm`."""
        args: List[Union[str, Path, int, float]] = [
            "-p", p_path,
            "-src", src_path,
            "-o", outlet_path,
            "-om", snapped_outlet_path,
        ]
        if max_distance is not None:
            args.extend(["-md", max_distance])
        return HmsTauDEM._run_step(
            "moveoutletstostrm",
            args,
            expected_outputs={"outlet_snapped": snapped_outlet_path},
            **kwargs,
        )

    @staticmethod
    def streamnet(
        fel_path: Union[str, Path],
        p_path: Union[str, Path],
        ad8_path: Union[str, Path],
        src_path: Union[str, Path],
        outlet_path: Union[str, Path],
        ord_path: Union[str, Path],
        tree_path: Union[str, Path],
        coord_path: Union[str, Path],
        net_path: Union[str, Path],
        watershed_path: Union[str, Path],
        **kwargs: Any,
    ) -> Dict[str, Any]:
        """Run TauDEM `streamnet`."""
        return HmsTauDEM._run_step(
            "streamnet",
            [
                "-fel", fel_path,
                "-p", p_path,
                "-ad8", ad8_path,
                "-src", src_path,
                "-o", outlet_path,
                "-ord", ord_path,
                "-tree", tree_path,
                "-coord", coord_path,
                "-net", net_path,
                "-w", watershed_path,
            ],
            expected_outputs={
                "ord": ord_path,
                "tree": tree_path,
                "coord": coord_path,
                "net": net_path,
                "w": watershed_path,
            },
            **kwargs,
        )

    @staticmethod
    def gridnet(
        p_path: Union[str, Path],
        plen_path: Union[str, Path],
        tlen_path: Union[str, Path],
        gord_path: Union[str, Path],
        **kwargs: Any,
    ) -> Dict[str, Any]:
        """Run TauDEM `gridnet`."""
        return HmsTauDEM._run_step(
            "gridnet",
            ["-p", p_path, "-plen", plen_path, "-tlen", tlen_path, "-gord", gord_path],
            expected_outputs={"plen": plen_path, "tlen": tlen_path, "gord": gord_path},
            **kwargs,
        )

    @staticmethod
    @log_call
    def dinfflowdir(
        fel_path: Union[str, Path],
        ang_path: Union[str, Path],
        slp_path: Union[str, Path],
        **kwargs: Any,
    ) -> Dict[str, Any]:
        """Run TauDEM `dinfflowdir` (D-infinity flow angle and slope).

        Runs on taudem-fast in ``auto`` mode when it is found and can read
        ``fel_path``; otherwise on C++ TauDEM.

        Args:
            fel_path: Pit-filled DEM raster (``-fel``).
            ang_path: Output D-infinity flow angle raster (``-ang``).
            slp_path: Output D-infinity slope raster (``-slp``).
            **kwargs: Forwarded to ``_run_step`` (requires ``run_root``; optional
                ``engine``, ``taudem_fast_path``, ``search_paths``, ``threads``,
                ``mpi_processes``, ``timeout``, ``env``).

        Returns:
            Machine-readable step result dict (``status``, ``engine``,
            ``engine_reason``, ``command``, ``outputs``, ``missing_outputs``,
            ``stdout_log``, ``stderr_log``, ``error``).
        """
        return HmsTauDEM._run_step(
            "dinfflowdir",
            ["-fel", fel_path, "-ang", ang_path, "-slp", slp_path],
            expected_outputs={"ang": ang_path, "slp": slp_path},
            **kwargs,
        )

    @staticmethod
    @log_call
    def dinfdistdown(
        ang_path: Union[str, Path],
        fel_path: Union[str, Path],
        src_path: Union[str, Path],
        dd_path: Union[str, Path],
        *,
        stat_method: str = "ave",
        dist_method: str = "h",
        weight_path: Optional[Union[str, Path]] = None,
        edge_contamination: bool = True,
        **kwargs: Any,
    ) -> Dict[str, Any]:
        """Run TauDEM `dinfdistdown` (D-infinity distance down to streams).

        taudem-fast does not port this tool, so it runs on C++ TauDEM
        (``engine="taudem-fast"`` fails). Height Above Nearest Drainage is
        ``stat_method="min", dist_method="v"``.

        Args:
            ang_path: D-infinity flow angle grid (``dinfflowdir -ang``).
            fel_path: Pit-filled DEM.
            src_path: Stream raster (``threshold -src``).
            dd_path: Output distance-down grid.
            stat_method: ``"ave"`` (TauDEM's default), ``"min"`` or ``"max"``.
            dist_method: ``"h"`` (TauDEM's default, horizontal), ``"v"``
                (vertical), ``"p"`` (Pythagoras) or ``"s"`` (surface).
            weight_path: Optional weight grid (``-wg``); not supported with
                ``dist_method="v"`` (TauDEM ignores ``-wg`` for vertical distance).
            edge_contamination: ``False`` passes ``-nc`` (must be a bool).
            **kwargs: Forwarded to ``_run_step`` (requires ``run_root``; optional
                ``engine``, ``taudem_fast_path``, ``search_paths``,
                ``mpi_processes``, ``timeout``, ``env``).

        Returns:
            Machine-readable step result dict (``status``, ``engine``,
            ``engine_reason``, ``command``, ``outputs``, ``missing_outputs``,
            ``stdout_log``, ``stderr_log``, ``error``).
        """
        if not isinstance(stat_method, str) or stat_method not in HmsTauDEM.DINFDISTDOWN_STAT_METHODS:
            raise ValueError(
                f"stat_method={stat_method!r} is not supported; use one of {', '.join(HmsTauDEM.DINFDISTDOWN_STAT_METHODS)}"
            )
        if not isinstance(dist_method, str) or dist_method not in HmsTauDEM.DINFDISTDOWN_DIST_METHODS:
            raise ValueError(
                f"dist_method={dist_method!r} is not supported; use one of {', '.join(HmsTauDEM.DINFDISTDOWN_DIST_METHODS)}"
            )
        if not isinstance(edge_contamination, bool):
            raise TypeError(f"edge_contamination must be bool, not {type(edge_contamination).__name__}")
        if weight_path is not None and not str(weight_path).strip():
            raise ValueError("weight_path must be a non-empty path or None")
        if weight_path is not None and dist_method == "v":
            raise ValueError(
                "weight_path is not supported with dist_method='v'; TauDEM ignores -wg for vertical distance"
            )

        args: List[Union[str, Path]] = [
            "-ang", ang_path,
            "-fel", fel_path,
            "-src", src_path,
            "-dd", dd_path,
            "-m", stat_method, dist_method,
        ]
        if weight_path is not None:
            args.extend(["-wg", weight_path])
        if not edge_contamination:
            args.append("-nc")
        return HmsTauDEM._run_step(
            "dinfdistdown",
            args,
            expected_outputs={"dd": dd_path},
            **kwargs,
        )

    @staticmethod
    def _build_run_report(
        run_name: str,
        run_root: Path,
        manifest_path: Path,
        step_results: Sequence[Mapping[str, Any]],
        artifacts: Sequence[Mapping[str, Any]],
        status: str,
    ) -> Dict[str, Any]:
        """Build a compact TauDEM run report."""
        failed_steps = [step["step"] for step in step_results if step.get("status") != "completed"]
        completed_steps = [step["step"] for step in step_results if step.get("status") == "completed"]
        return {
            "study_type": "taudem_run",
            "run_name": run_name,
            "generated_at": HmsTauDEM._utc_now(),
            "run_root": str(run_root),
            "status": status,
            "step_count": len(step_results),
            "completed_step_count": len(completed_steps),
            "failed_step_count": len(failed_steps),
            "completed_steps": completed_steps,
            "failed_steps": failed_steps,
            "last_completed_step": completed_steps[-1] if completed_steps else None,
            "step_engines": {
                step["step"]: {"engine": step.get("engine"), "reason": step.get("engine_reason")}
                for step in step_results
                if step.get("engine")
            },
            "artifacts": HmsTauDEM._artifact_rows(artifacts),
            "manifest_path": str(manifest_path),
        }

    @staticmethod
    @log_call
    def run_standard_delineation(
        workspace_root: Union[str, Path],
        dem_path: Union[str, Path],
        outlet_path: Union[str, Path],
        threshold_value: Union[int, float],
        *,
        run_name: str = "standard",
        include_gridnet: bool = False,
        max_move_distance: Optional[Union[int, float]] = None,
        search_paths: Optional[Sequence[Union[str, Path]]] = None,
        timeout: int = DEFAULT_EXECUTION_TIMEOUT,
        mpi_processes: Optional[int] = None,
        mpiexec_path: Optional[Union[str, Path]] = None,
        env: Optional[Mapping[str, str]] = None,
        engine: Optional[str] = None,
        taudem_fast_path: Optional[Union[str, Path]] = None,
        threads: Optional[Union[int, str]] = None,
    ) -> Dict[str, Any]:
        """Run the standard TauDEM delineation sequence against prepared inputs.

        The sequence is PitRemove, D8FlowDir, AreaD8, Threshold,
        MoveOutletsToStreams, StreamNet (with the snapped outlets) and, if
        requested, GridNet. With ``engine="auto"`` (the default, or
        ``TAUDEM_ENGINE``), PitRemove, D8FlowDir, AreaD8 and Threshold run on
        taudem-fast when it is found; MoveOutletsToStreams, StreamNet with
        outlets (``-o``) and GridNet run on C++ TauDEM, which taudem-fast does
        not replace for these calls. ``engine="taudem"`` runs every step on C++
        TauDEM. ``engine="taudem-fast"`` fails at environment validation,
        because this sequence needs C++ steps. The manifest records the engine
        of every step under ``environment.engines`` and ``steps[].engine``,
        and the run report lists each step's engine and reason under
        ``step_engines``. In ``auto`` mode a step whose raster input
        taudem-fast cannot read correctly runs on C++ TauDEM (see
        ``taudem_fast_input_incompatibility``). ``threads`` is passed to each
        taudem-fast step (see ``_run_step``); the default ``None`` leaves the
        thread count to taudem-fast.
        """
        HmsTauDEM._taudem_fast_threads(threads, mpi_processes, env)
        dem_path = Path(dem_path)
        outlet_path = Path(outlet_path)
        workspace = HmsTauDEM.create_workspace(workspace_root, run_name=run_name)
        run_root = workspace["run_root"]
        output_paths = HmsTauDEM._standard_output_paths(run_root, outlet_path)
        manifest_path = output_paths["command_manifest"]
        report_path = output_paths["run_report"]

        required_tools = list(HmsTauDEM.STANDARD_STEP_ORDER)
        if include_gridnet:
            required_tools.append("gridnet")
        preflight_options: Dict[str, Tuple[Union[str, Path], ...]] = {
            **HmsTauDEM._STANDARD_STEP_OPTIONS,
            "pitremove": ("-z", dem_path),
        }
        environment = HmsTauDEM.validate_environment(
            required_tools=required_tools,
            search_paths=search_paths,
            mpi_processes=mpi_processes,
            engine=engine,
            taudem_fast_path=taudem_fast_path,
            tool_options=preflight_options,
            working_dir=run_root,
            env=env,
        )

        step_results: List[Dict[str, Any]] = []
        status = "running"

        def persist() -> Tuple[Dict[str, Any], Dict[str, Any]]:
            artifacts = HmsTauDEM._artifact_catalog(output_paths, include_gridnet=include_gridnet)
            manifest = {
                "schema_version": "1.0",
                "study_type": "taudem_run",
                "run_name": run_name,
                "generated_at": HmsTauDEM._utc_now(),
                "builder": {
                    "package": "hms-commander",
                    "class": "HmsTauDEM",
                    "method": "run_standard_delineation",
                    "version": PACKAGE_VERSION,
                },
                "workspace_root": str(Path(workspace_root)),
                "run_root": str(run_root),
                "inputs": {
                    "dem_path": str(dem_path),
                    "outlet_path": str(outlet_path),
                    "threshold": threshold_value,
                    "include_gridnet": include_gridnet,
                    "max_move_distance": max_move_distance,
                    "engine": environment["requested_engine"],
                    "threads": threads,
                },
                "environment": environment,
                "status": status,
                "steps": step_results,
                "artifacts": artifacts,
            }
            HmsTauDEM._write_json(manifest_path, manifest)
            report = HmsTauDEM._build_run_report(
                run_name=run_name,
                run_root=run_root,
                manifest_path=manifest_path,
                step_results=step_results,
                artifacts=artifacts,
                status=status,
            )
            HmsTauDEM._write_json(report_path, report)
            return manifest, report

        manifest, report = persist()
        if not environment["available"]:
            status = "failed"
            failure_step = {
                "step": "environment_validation",
                "tool": "environment_validation",
                "status": "failed",
                "started_at": HmsTauDEM._utc_now(),
                "finished_at": HmsTauDEM._utc_now(),
                "duration_seconds": 0.0,
                "exit_code": None,
                "command": [],
                "stdout_log": None,
                "stderr_log": None,
                "outputs": {},
                "missing_outputs": list(environment["missing_tools"]),
                "error": "Missing required TauDEM tools: "
                + "; ".join(
                    f"{tool} ({environment['engine_reasons'][tool]})"
                    if tool in environment["engine_reasons"]
                    else tool
                    for tool in environment["missing_tools"]
                ),
            }
            step_results.append(failure_step)
            manifest, report = persist()
            return {
                "status": status,
                "workspace": workspace,
                "run_root": run_root,
                "output_paths": output_paths,
                "environment": environment,
                "steps": step_results,
                "manifest": manifest,
                "report": report,
                "artifacts": manifest["artifacts"],
            }

        common_kwargs = {
            "run_root": run_root,
            "search_paths": search_paths,
            "timeout": timeout,
            "mpi_processes": mpi_processes,
            "mpiexec_path": mpiexec_path,
            "env": env,
            "engine": environment["requested_engine"],
            "taudem_fast_path": taudem_fast_path,
            "threads": threads,
        }

        step_results.append(HmsTauDEM.pitremove(dem_path, output_paths["fel"], **common_kwargs))
        manifest, report = persist()
        if step_results[-1]["status"] != "completed":
            status = "failed"
            manifest, report = persist()
            return {
                "status": status,
                "workspace": workspace,
                "run_root": run_root,
                "output_paths": output_paths,
                "environment": environment,
                "steps": step_results,
                "manifest": manifest,
                "report": report,
                "artifacts": manifest["artifacts"],
            }

        step_results.append(
            HmsTauDEM.d8flowdir(output_paths["fel"], output_paths["p"], output_paths["sd8"], **common_kwargs)
        )
        manifest, report = persist()
        if step_results[-1]["status"] != "completed":
            status = "failed"
            manifest, report = persist()
            return {
                "status": status,
                "workspace": workspace,
                "run_root": run_root,
                "output_paths": output_paths,
                "environment": environment,
                "steps": step_results,
                "manifest": manifest,
                "report": report,
                "artifacts": manifest["artifacts"],
            }

        step_results.append(HmsTauDEM.aread8(output_paths["p"], output_paths["ad8"], **common_kwargs))
        manifest, report = persist()
        if step_results[-1]["status"] != "completed":
            status = "failed"
            manifest, report = persist()
            return {
                "status": status,
                "workspace": workspace,
                "run_root": run_root,
                "output_paths": output_paths,
                "environment": environment,
                "steps": step_results,
                "manifest": manifest,
                "report": report,
                "artifacts": manifest["artifacts"],
            }

        step_results.append(
            HmsTauDEM.threshold(output_paths["ad8"], output_paths["src"], threshold_value, **common_kwargs)
        )
        manifest, report = persist()
        if step_results[-1]["status"] != "completed":
            status = "failed"
            manifest, report = persist()
            return {
                "status": status,
                "workspace": workspace,
                "run_root": run_root,
                "output_paths": output_paths,
                "environment": environment,
                "steps": step_results,
                "manifest": manifest,
                "report": report,
                "artifacts": manifest["artifacts"],
            }

        step_results.append(
            HmsTauDEM.moveoutletstostrm(
                output_paths["p"],
                output_paths["src"],
                outlet_path,
                output_paths["outlet_snapped"],
                max_distance=max_move_distance,
                **common_kwargs,
            )
        )
        manifest, report = persist()
        if step_results[-1]["status"] != "completed":
            status = "failed"
            manifest, report = persist()
            return {
                "status": status,
                "workspace": workspace,
                "run_root": run_root,
                "output_paths": output_paths,
                "environment": environment,
                "steps": step_results,
                "manifest": manifest,
                "report": report,
                "artifacts": manifest["artifacts"],
            }

        step_results.append(
            HmsTauDEM.streamnet(
                output_paths["fel"],
                output_paths["p"],
                output_paths["ad8"],
                output_paths["src"],
                output_paths["outlet_snapped"],
                output_paths["ord"],
                output_paths["tree"],
                output_paths["coord"],
                output_paths["net"],
                output_paths["w"],
                **common_kwargs,
            )
        )
        manifest, report = persist()
        if step_results[-1]["status"] != "completed":
            status = "failed"
            manifest, report = persist()
            return {
                "status": status,
                "workspace": workspace,
                "run_root": run_root,
                "output_paths": output_paths,
                "environment": environment,
                "steps": step_results,
                "manifest": manifest,
                "report": report,
                "artifacts": manifest["artifacts"],
            }

        if include_gridnet:
            step_results.append(
                HmsTauDEM.gridnet(
                    output_paths["p"],
                    output_paths["plen"],
                    output_paths["tlen"],
                    output_paths["gord"],
                    **common_kwargs,
                )
            )
            manifest, report = persist()
            if step_results[-1]["status"] != "completed":
                status = "failed"
                manifest, report = persist()
                return {
                    "status": status,
                    "workspace": workspace,
                    "run_root": run_root,
                    "output_paths": output_paths,
                    "environment": environment,
                    "steps": step_results,
                    "manifest": manifest,
                    "report": report,
                    "artifacts": manifest["artifacts"],
                }

        status = "completed"
        manifest, report = persist()
        return {
            "status": status,
            "workspace": workspace,
            "run_root": run_root,
            "output_paths": output_paths,
            "environment": environment,
            "steps": step_results,
            "manifest": manifest,
            "report": report,
            "artifacts": manifest["artifacts"],
        }
