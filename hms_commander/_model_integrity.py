"""Check for incomplete HEC-HMS component rewrites after a managed compute."""

import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from ._parsing import HmsFileParser
from ._project_registry import iter_project_blocks
from .LoggingConfig import get_logger

logger = get_logger(__name__)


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
            if header in ("precipitation", "met"):
                header = "meteorology"
            blocks[header, name] += 1
            header = None
    return blocks if header is None else Counter()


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

    def capture(self, folder: Path, run_names: list[str]) -> None:
        project = next(folder.glob("*.hms"), None)
        if project is None:
            return
        try:
            text = HmsFileParser.read_file(project).lstrip("\ufeff")
        except OSError as exc:
            self.intact = False
            logger.error("Could not check %s before compute (%s).", project.name, exc)
            return
        if blocks := _sections(text):
            self.before[project] = blocks
            self.legacy_project = bool(re.search(r"^\s*Version:\s*3\.", text, re.MULTILINE))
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
                blocks = _sections(HmsFileParser.read_file(path))
            except OSError:
                continue
            if blocks:
                self.before[path] = blocks

    def verify(self) -> bool:
        """A truncated prefix can end with a valid End: and still lose whole blocks."""
        for path, expected in self.before.items():
            try:
                text = HmsFileParser.read_file(path)
            except OSError as exc:
                problem = f"missing or unreadable ({exc})"
            else:
                current = _sections(text)
                missing = expected - current
                # The 4.x conversion drops the 3.x ProjectSettings block.
                if (self.legacy_project and path.suffix.lower() == ".hms"
                        and re.search(r"^\s*Version:\s*4\.", text, re.MULTILINE)):
                    missing.pop(("projectsettings", ""), None)
                if not missing:
                    continue
                problem = "empty or incomplete" if not current else "missing one or more sections"
            logger.error(
                "Project file %s is %s after compute. Start again from a verified copy.",
                path, problem,
            )
            self.intact = False
        return self.intact
