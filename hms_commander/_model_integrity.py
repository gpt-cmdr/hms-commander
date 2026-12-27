"""Check for incomplete HEC-HMS component rewrites after a managed compute."""

import re
import time
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from ._parsing import HmsFileParser
from ._project_registry import iter_project_blocks
from .LoggingConfig import get_logger

logger = get_logger(__name__)

# Another compute in the folder can be part-way through rewriting a shared file.
_SETTLE_SECONDS = 1.5

# Headers that newer HEC-HMS versions write under another name.
_RENAMED = {
    "met": "meteorology",
    "precip": "meteorology",
    "precipitation": "meteorology",
    "method parameters": "precip method parameters",
    "short-wave radiation method parameters": "shortwave radiation method parameters",
    "long-wave radiation method parameters": "longwave radiation method parameters",
}


def _sections(text: str) -> Counter[tuple[str, str]]:
    """Count closed top-level blocks, ignoring order and editable parameter values.

    The usual block parser skips incomplete tails. Here a partial final block
    invalidates the whole file, even if all earlier sections are present.
    """
    blocks = Counter()
    header = None
    if "\x00" in text:
        return blocks
    for line in text.lstrip("\ufeff").splitlines():
        if not line.strip():
            continue
        if header is None:
            kind, colon, name = line.partition(":")
            if not colon:
                return Counter()
            header = kind.strip().casefold()
            name = name.strip().casefold()
        elif not line[0].isspace() and line.rstrip().casefold() in ("end:", f"end {header}:"):
            # Computation Point and Zone Configuration have named terminators.
            blocks[_RENAMED.get(header, header), name] += 1
            header = None
    return blocks if header is None else Counter()


def _settled(path: Path, good, deadline: float) -> str:
    """Read ``path``, waiting briefly while another compute may be rewriting it."""
    while True:
        try:
            text, error = HmsFileParser.read_file(path), None
        except OSError as exc:
            text, error = "", exc
        if (error is None and good(text)) or time.monotonic() >= deadline or not path.exists():
            if error is not None:
                raise error
            return text
        time.sleep(min(0.1, max(0, deadline - time.monotonic())))


def _version(text: str) -> tuple[int, ...]:
    match = re.search(r"^\s*Version:\s*(\d+)\.(\d+)", text, re.MULTILINE)
    return tuple(map(int, match.groups())) if match else ()


def _lost(
    suffix: str, expected: Counter, current: Counter, text: str,
    legacy_project: bool, prior: tuple[int, ...],
) -> Counter:
    """Sections gone from ``text``, except those HEC-HMS itself removes."""
    lost = expected - current
    if not lost or not current:
        return lost
    version = _version(text)
    if suffix == ".hms" and legacy_project and version[:1] == (4,):
        lost.pop(("projectsettings", ""), None)
    if suffix == ".met" and version[:1] == (4,):
        # 4.x keeps only the Subbasin blocks of linked basin models. The links are in
        # the first block, so a truncated linked model still fails this check.
        legacy_met = prior < (4,) if prior else legacy_project
        if legacy_met and not re.search(r"^\s*Use Basin Model:", text, re.MULTILINE | re.IGNORECASE):
            lost = Counter({k: n for k, n in lost.items() if k[0] != "subbasin"})
        if prior and prior < (4, 10) <= version:  # snow parameters moved to the basin model
            lost = Counter({k: n for k, n in lost.items() if k[0] != "snow method parameters"})
    return lost


def _component_paths(project: Path, text: str) -> set[Path]:
    """Follow the registry and the project stem, even in a renamed working copy."""
    paths = {project.with_suffix(ext) for ext in (".run", ".gage", ".pdata", ".grid")}
    # Older projects also use flat entries, for example "Met File: storm.met".
    names = re.findall(
        r"^[ \t]*(?:Basin|Precipitation|Meteorology|Meteorologic Model|Met|Control"
        r"|Control Specifications) File:[ \t]*(.+)$",
        text, re.MULTILINE | re.IGNORECASE,
    )
    for _, _, _, attrs in iter_project_blocks(text):
        names.append(attrs.get("Filename") or attrs.get("FileName", ""))
    for name in names:
        path = Path(name.strip().replace("\\", "/"))
        if "\x00" not in name and path.suffix.lower() in (
            ".basin", ".met", ".control", ".run", ".gage", ".pdata", ".grid"
        ):
            paths.add(project.parent / path)
    return paths


@dataclass
class _ModelFiles:
    """Record only initially readable, complete files. Never modify the project."""

    before: dict[Path, Counter[tuple[str, str]]] = field(default_factory=dict)
    intact: bool = True
    legacy_project: bool = False
    versions: dict[Path, tuple[int, ...]] = field(default_factory=dict)
    stale_runs: dict[Path, dict[str, set]] = field(default_factory=dict)

    def capture(self, folder: Path, run_names: list[str]) -> None:
        project = next(folder.glob("*.hms"), None)
        if project is None:
            return
        deadline = time.monotonic() + _SETTLE_SECONDS
        stale = set()
        try:
            text = _settled(project, _sections, deadline).lstrip("\ufeff")
        except OSError as exc:
            self.intact = False
            logger.error("Could not check %s before compute (%s).", project.name, exc)
            return
        if blocks := _sections(text):
            # HEC-HMS drops an entry when its component file is missing or empty.
            for _, kind, name, attrs in iter_project_blocks(text):
                file = attrs.get("Filename") or attrs.get("FileName")
                if file and kind.casefold() in ("basin", "precipitation", "meteorology", "met", "control"):
                    file = project.parent / file.strip().replace("\\", "/")
                    try:
                        empty = file.stat().st_size == 0
                    except FileNotFoundError:
                        empty = True
                    except OSError:
                        continue
                    if empty:
                        kind = kind.strip().casefold()
                        key = (_RENAMED.get(kind, kind), name.strip().casefold())
                        stale.add(key)
                        blocks.pop(key, None)
            self.before[project] = blocks
            self.legacy_project = bool(re.search(r"^\s*Version:\s*3\.", text, re.MULTILINE))
        else:
            logger.warning("Cannot inventory incomplete project sections in %s", project)
        paths = _component_paths(project, text)
        # Match the first .run file defining each requested run, as _run_output_files does.
        pending = set(run_names)
        for path in sorted(folder.glob("*.run")):
            if not pending:
                break
            try:
                runs = HmsFileParser.parse_blocks(HmsFileParser.read_file(path), "Run")
            except OSError:
                continue
            if found := pending.intersection(runs):
                paths.add(path)
                pending -= found
        for path in paths:
            try:
                content = _settled(path, _sections, deadline)
                blocks = _sections(content)
            except FileNotFoundError:
                continue
            except OSError as exc:
                logger.warning("Cannot inventory %s before compute (%s)", path, exc)
                continue
            if blocks:
                self.before[path] = blocks
                if path.suffix.lower() == ".met":
                    self.versions[path] = _version(content)
                if stale and path.suffix.lower() == ".run":
                    self.stale_runs[path] = {}
                    requested = {n.casefold() for n in run_names}
                    for name, attrs in HmsFileParser.parse_blocks(content, "Run").items():
                        if name.casefold() in requested:
                            continue
                        refs = {(_RENAMED.get(k.casefold(), k.casefold()), v.casefold())
                                for k, v in attrs.items()}
                        if refs & stale:
                            self.stale_runs[path][name.casefold()] = refs & stale
            else:
                logger.warning("%s is empty or has an unclosed section, so it is not checked "
                               "after compute.", path)

    def verify(self) -> bool:
        """A truncated prefix can end with a valid End: and still lose whole blocks."""
        deadline = time.monotonic() + _SETTLE_SECONDS
        registry = Counter()
        # The project is captured first. Only disregard an unrequested run
        # if HMS also removed its already broken registry reference.
        for path, expected in self.before.items():
            if path in self.stale_runs:
                expected = expected.copy()
                for name, refs in self.stale_runs[path].items():
                    if refs.difference(registry):
                        expected.pop(("run", name), None)

            def complete(text):
                current = _sections(text)
                missing = _lost(path.suffix.lower(), expected, current, text,
                                self.legacy_project, self.versions.get(path, ()))
                return current and not missing

            try:
                text = _settled(path, complete, deadline)
            except OSError as exc:
                problem = f"missing or unreadable ({exc})"
            else:
                current = _sections(text)
                if path.suffix.lower() == ".hms":
                    registry = current
                missing = _lost(path.suffix.lower(), expected, current, text,
                                self.legacy_project, self.versions.get(path, ()))
                if current and not missing:
                    continue
                names = ", ".join(f"{k}: {n}".strip() for k, n in list(missing)[:5])
                problem = (f"missing {sum(missing.values())} section(s) ({names})" if current
                           else "empty or incomplete")
            logger.error(
                "Project file %s is %s after compute. Start again from a verified copy.",
                path, problem,
            )
            self.intact = False
        return self.intact
