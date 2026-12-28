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
    "meteorologic model": "meteorology",
    "control specifications": "control",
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
            kind = _RENAMED.get(header, header)
            # HMS names these after the current method and has renamed methods, so only the kind is stable.
            blocks[kind, "" if kind.endswith(" method parameters") else name] += 1
            header = None
    return blocks if header is None else Counter()


def _run_inventory(text: str) -> tuple[Counter, set[str]]:
    """Recognize the missing outer End: in older clone_run output in memory only."""
    parts = re.split(r"(?im)(?=^Run:)", text.lstrip("\ufeff"))
    legacy = set()
    blocks = Counter()
    for index, block in enumerate(parts):
        if not block.strip():
            continue
        if (block.rstrip().endswith("Time Series Results Manager End:")
                and "Time Series Results Manager Start:" in block):
            name = block.splitlines()[0].partition(":")[2].strip().casefold()
            legacy.add(name)
            if index == len(parts) - 1:
                block = block.rstrip() + "\nEnd:\n"
        # A later run's End: must never close an earlier truncated run.
        closed = _sections(block)
        if not closed:
            return Counter(), legacy
        blocks.update(closed)
    return blocks, legacy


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
    if suffix == ".hms" and legacy_project and version >= (3, 4):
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


def _run_refs(attrs: dict[str, str]) -> set[tuple[str, str]]:
    refs = set()
    for key, value in attrs.items():
        kind = _RENAMED.get(key.casefold(), key.casefold())
        if kind in ("basin", "meteorology", "control"):
            refs.add((kind, value.strip().casefold()))
    return refs


def _file_stem(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9_+.]", "_", name)


def _flat_components(project: Path, text: str) -> dict[tuple[str, str], Path]:
    """Index legacy file references by component kind and physical file stem."""
    entries = {}
    for label, filename in re.findall(
        r"^[ \t]*(Basin|Precip|Precipitation|Meteorology|Meteorologic Model|Met|Control"
        r"|Control Specifications) File:[ \t]*([^\r\n]+)$",
        text, re.MULTILINE | re.IGNORECASE,
    ):
        kind = _RENAMED.get(label.casefold(), label.casefold())
        path = Path(filename.strip().replace("\\", "/"))
        ext = {"basin": ".basin", "meteorology": ".met", "control": ".control"}[kind]
        if "\x00" not in filename and path.suffix.casefold() == ext:
            entries[kind, path.stem.casefold()] = project.parent / path
    return entries


def _component_paths(project: Path, text: str) -> set[Path]:
    """Follow the registry and the project stem, even in a renamed working copy."""
    title = re.search(r"^Project:[ \t]*(.+?)[ \t]*$", text, re.MULTILINE)
    stems = {project.stem} | ({_file_stem(title[1])} if title else set())
    paths = {project.with_name(stem + ext) for stem in stems for ext in (".run", ".gage", ".pdata", ".grid")}
    names = []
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
    met_cleanup: dict[Path, tuple[set, set]] = field(default_factory=dict)
    versions: dict[Path, tuple[int, ...]] = field(default_factory=dict)
    legacy_runs: dict[Path, set[str]] = field(default_factory=dict)
    stale_runs: dict[Path, dict[str, set]] = field(default_factory=dict)

    def capture(self, folder: Path, run_names: list[str], *, engine_version: tuple[int, ...] = ()) -> None:
        project = next(folder.glob("*.hms"), None)
        if project is None:
            return
        self.met_cleanup.clear()
        basins, links, registered = {}, {}, {}
        required = set()
        deadline = time.monotonic() + _SETTLE_SECONDS
        stale = set()
        try:
            text = _settled(project, _sections, deadline).lstrip("\ufeff")
        except OSError as exc:
            self.intact = False
            logger.error("Could not check %s before compute (%s).", project.name, exc)
            return
        flat = _flat_components(project, text)
        registered.update(flat)
        basins.update({name: path for (kind, name), path in flat.items() if kind == "basin"})
        if blocks := _sections(text):
            # HEC-HMS drops an entry when its component file is missing or empty.
            for _, kind, name, attrs in iter_project_blocks(text):
                file = attrs.get("Filename") or attrs.get("FileName")
                if file and _RENAMED.get(kind.casefold(), kind.casefold()) in ("basin", "meteorology", "control"):
                    file = project.parent / file.strip().replace("\\", "/")
                    kind = kind.casefold()
                    key = (_RENAMED.get(kind, kind), name.casefold())
                    registered[key] = file
                    try:
                        empty = file.stat().st_size == 0 and not _settled(file, str.strip, deadline)
                    except FileNotFoundError:
                        empty = True
                    except OSError:
                        continue
                    if not empty and kind.casefold() == "basin":
                        basins[name.strip().casefold()] = file
                    if empty:
                        stale.add(key)
                        blocks.pop(key, None)
            self.before[project] = blocks
            self.legacy_project = bool(re.search(r"^\s*Version:\s*3\.", text, re.MULTILINE))
        else:
            logger.warning("Cannot inventory incomplete project sections in %s", project)
        paths = _component_paths(project, text) | set(flat.values())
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
                required.add(path)
                for name in found:
                    for kind, ref in _run_refs(runs[name]):
                        # Prefer the explicit logical name over the legacy HMS filename.
                        target = registered.get((kind, ref)) or flat.get((kind, _file_stem(ref)))
                        if target is not None:
                            required.add(target)
                pending -= found
        for path in paths:
            try:
                if path.suffix.lower() == ".run":
                    content = _settled(path, lambda t: _run_inventory(t)[0], deadline)
                    blocks, legacy = _run_inventory(content)
                    self.legacy_runs[path] = legacy
                    if legacy and not blocks:
                        self.intact = False
                        logger.error("Missing outer End: before the next Run: in %s after %s", path, sorted(legacy))
                        continue
                    if legacy:
                        logger.warning("Legacy run terminators in %s for %s", path, sorted(legacy))
                else:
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
                    links[path] = [n.strip().casefold() for n in re.findall(
                        r"^\s*Use Basin Model:(.*)$", content, re.MULTILINE | re.IGNORECASE)]
                if registered and path.suffix.lower() == ".run":
                    self.stale_runs[path] = {}
                    requested = {n.casefold() for n in run_names}
                    kinds = {kind for kind, _ in registered}
                    for name, attrs in HmsFileParser.parse_blocks(content, "Run").items():
                        if name.casefold() in requested:
                            continue
                        refs = _run_refs(attrs)
                        broken = refs & stale
                        # Only these engines prune runs with never-registered references.
                        if (4, 1) <= engine_version < (4, 11):
                            broken.update(k for k in refs if k[0] in kinds and k not in registered
                                          and (k[0], _file_stem(k[1])) not in flat)
                        if broken:
                            self.stale_runs[path][name.casefold()] = broken
            elif path in required:
                self.intact = False
                logger.error("Requested run uses an empty or incomplete file: %s", path)
            else:
                logger.warning("%s is empty or has an unclosed section, so it is not checked "
                               "after compute.", path)

        for path, names in links.items():
            linked = [basins[n] for n in names if n in basins]
            # HMS drops links to every basin that is not registered or has no file.
            obsolete = {("basin", n) for n in names if n not in basins}
            if not obsolete:
                continue
            if linked and all(b in self.before for b in linked):
                kept = {k for b in linked for k in self.before[b] if k[0] == "subbasin"}
                unused = {k for k in self.before[path] if k[0] == "subbasin" and k not in kept}
                self.met_cleanup[path] = obsolete, unused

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

            def inspect(text):
                if path in self.legacy_runs:
                    current, legacy = _run_inventory(text)
                    if legacy - self.legacy_runs[path]:
                        return Counter(), expected
                else:
                    current = _sections(text)
                missing = _lost(path.suffix.lower(), expected, current, text,
                                self.legacy_project, self.versions.get(path, ()))
                if current and missing and path in self.met_cleanup:
                    obsolete, unused = self.met_cleanup[path]
                    links = {("basin", n.strip().casefold()) for n in re.findall(
                        r"^\s*Use Basin Model:(.*)$", text, re.MULTILINE | re.IGNORECASE)}
                    if obsolete.isdisjoint(registry) and obsolete.isdisjoint(links):
                        for key in unused:
                            missing.pop(key, None)
                return current, missing

            def complete(text):
                current, missing = inspect(text)
                return current and not missing

            try:
                text = _settled(path, complete, deadline)
            except OSError as exc:
                problem = f"missing or unreadable ({exc})"
            else:
                current, missing = inspect(text)
                if path.suffix.lower() == ".hms":
                    registry = current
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
