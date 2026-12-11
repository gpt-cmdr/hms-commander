"""Offline checks for the JOSS paper in ``paper/``.

These tests keep the manuscript consistent with the repository: valid JOSS
front matter, a valid ORCID iD, citations that match the bibliography in both
directions, an existing architecture figure, a word count within JOSS
guidelines, and no API names that ``hms_commander`` does not define. The
package is inspected with ``ast``, so nothing is imported and no HEC-HMS, Java
or network access is needed.
"""

from __future__ import annotations

import ast
import os
import re
import struct
from datetime import datetime
from functools import lru_cache
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
PAPER_DIR = REPO / "paper"
PAPER = PAPER_DIR / "paper.md"
BIB = PAPER_DIR / "paper.bib"
FIGURE = PAPER_DIR / "figures" / "architecture.png"
FIGURE_SCRIPT = PAPER_DIR / "figures" / "generate_architecture.py"
PACKAGE = REPO / "hms_commander"

CANONICAL_ORCID = "0009-0009-3288-8204"
MIN_WORDS, MAX_WORDS = 800, 1800
REQUIRED_FIELDS = ("title", "tags", "authors", "affiliations", "date", "bibliography")
REQUIRED_SECTIONS = (
    "Summary",
    "Statement of need",
    "State of the field",
    "AI usage disclosure",
    "Acknowledgements",
    "References",
)


def _split_front_matter(text: str):
    m = re.match(r"^---\r?\n(.*?)\r?\n---\r?\n(.*)$", text, re.DOTALL)
    assert m, "paper/paper.md must start with a YAML front-matter block"
    return m.group(1), m.group(2)


@lru_cache(maxsize=None)
def _paper():
    return _split_front_matter(PAPER.read_text(encoding="utf-8"))


def _body() -> str:
    return _paper()[1]


def _bib_keys():
    text = BIB.read_text(encoding="utf-8")
    return re.findall(r"^@(?!comment\b)\w+\s*\{\s*([^,\s]+)\s*,", text, re.MULTILINE | re.IGNORECASE)


def _cited_keys():
    body = _body()
    keys = set()
    for group in re.findall(r"\[([^\[\]]*@[^\[\]]*)\]", body):
        keys.update(re.findall(r"@([A-Za-z0-9_:-]+)", group))
    # Narrative citations written as @key outside brackets.
    keys.update(re.findall(r"(?<![\w@.`/-])@([A-Za-z][A-Za-z0-9_:-]*)", body))
    return {k for k in keys if not k.startswith(("fig:", "sec:", "tbl:", "eq:"))}


def orcid_checksum_ok(orcid: str) -> bool:
    """ISO 7064 MOD 11-2 check character of a 16-character ORCID iD."""
    digits = orcid.replace("-", "").upper()
    if not re.fullmatch(r"\d{15}[\dX]", digits):
        return False
    total = 0
    for ch in digits[:15]:
        total = (total + int(ch)) * 2
    check = (12 - total % 11) % 11
    return digits[15] == ("X" if check == 10 else str(check))


@lru_cache(maxsize=None)
def _package_api():
    """Map every top-level class in hms_commander to its method names, plus public functions."""
    classes, functions = {}, set()
    for path in sorted(PACKAGE.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in tree.body:
            if isinstance(node, ast.ClassDef):
                methods = {
                    n.name for n in node.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
                }
                classes.setdefault(node.name, set()).update(methods)
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                functions.add(node.name)
    return classes, functions


@lru_cache(maxsize=None)
def _exported_names():
    tree = ast.parse((PACKAGE / "__init__.py").read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id == "__all__" for t in node.targets
        ):
            return set(ast.literal_eval(node.value))
    raise AssertionError("hms_commander/__init__.py defines no __all__")


def _project_version() -> str:
    m = re.search(r'^version\s*=\s*"([^"]+)"', (REPO / "pyproject.toml").read_text(encoding="utf-8"), re.M)
    assert m, "pyproject.toml has no [project] version"
    return m.group(1)


def test_front_matter_is_valid_joss_yaml():
    if os.environ.get("CI") in ("1", "true", "TRUE"):
        import yaml
    else:
        yaml = pytest.importorskip("yaml")
    meta = yaml.safe_load(_paper()[0])
    assert isinstance(meta, dict)
    for field in REQUIRED_FIELDS:
        assert meta.get(field), f"missing JOSS front-matter field: {field}"
    assert meta["bibliography"] == "paper.bib"
    datetime.strptime(str(meta["date"]), "%d %B %Y")
    assert isinstance(meta["tags"], list) and len(meta["tags"]) >= 3
    indices = {a["index"] for a in meta["affiliations"]}
    for author in meta["authors"]:
        assert author.get("name")
        assert str(author.get("orcid")) == CANONICAL_ORCID
        affiliations = str(author.get("affiliation")).split(",")
        assert all(int(a) in indices for a in affiliations)


def test_orcid_checksum():
    assert orcid_checksum_ok(CANONICAL_ORCID)
    assert not orcid_checksum_ok(CANONICAL_ORCID[:-1] + "5")  # wrong check character
    assert orcid_checksum_ok("0000-0002-1694-233X")  # check character X
    found = re.findall(r"\b\d{4}-\d{4}-\d{4}-\d{3}[\dX]\b", PAPER.read_text(encoding="utf-8"))
    assert found and set(found) == {CANONICAL_ORCID}
    assert all(orcid_checksum_ok(o) for o in found)


def test_required_sections_present():
    headings = re.findall(r"^#\s+(.+?)\s*$", _body(), re.MULTILINE)
    for section in REQUIRED_SECTIONS:
        assert section in headings, f"missing section: {section}"
    assert headings[-1] == "References"


def test_bibliography_has_no_duplicate_keys():
    keys = _bib_keys()
    duplicates = sorted({k for k in keys if keys.count(k) > 1})
    assert not duplicates, f"duplicate BibTeX keys: {duplicates}"


def test_citations_and_bibliography_match_both_ways():
    cited, keys = _cited_keys(), set(_bib_keys())
    assert not sorted(cited - keys), f"cited but missing from paper.bib: {sorted(cited - keys)}"
    assert not sorted(keys - cited), f"in paper.bib but never cited: {sorted(keys - cited)}"


def test_every_doi_is_well_formed():
    dois = re.findall(r"doi\s*=\s*\{([^}]*)\}", BIB.read_text(encoding="utf-8"))
    assert dois
    for doi in dois:
        assert re.fullmatch(r"10\.\d{4,9}/\S+", doi), f"malformed DOI: {doi}"


def test_figure_exists_and_is_referenced():
    images = re.findall(r"!\[[^\]]*\]\(([^)\s]+)\)", _body())
    assert "figures/architecture.png" in images
    for image in images:
        assert (PAPER_DIR / image).is_file(), f"missing figure: {image}"
    header = FIGURE.read_bytes()[:24]
    assert header[:8] == b"\x89PNG\r\n\x1a\n"
    width, height = struct.unpack(">II", header[16:24])
    assert (width, height) == (2400, 1200), f"unexpected figure size: {width}x{height}"
    assert FIGURE_SCRIPT.is_file()


def test_word_count_within_joss_guidelines():
    body = re.sub(r"^#\s+References\s*$.*", "", _body(), flags=re.MULTILINE | re.DOTALL)
    words = len(body.split())
    assert MIN_WORDS <= words <= MAX_WORDS, f"{words} words; JOSS papers are about {MIN_WORDS}-{MAX_WORDS}"


def test_version_matches_package_metadata():
    version = _project_version()
    assert f"Version {version}" in _body()
    bib = BIB.read_text(encoding="utf-8")
    entry = re.search(r"@software\{hmscommander,(.*?)\n\}", bib, re.DOTALL)
    assert entry and f"version = {{{version}}}" in entry.group(1)
    assert f"(version {version})" in FIGURE_SCRIPT.read_text(encoding="utf-8")


def test_named_classes_exist_in_hms_commander():
    classes, _ = _package_api()
    exported = _exported_names()
    text = PAPER.read_text(encoding="utf-8") + FIGURE_SCRIPT.read_text(encoding="utf-8")
    names = set(re.findall(r"\b(Hms[A-Z][A-Za-z0-9]*|[A-Z][A-Za-z0-9]*Storm)\b", text))
    assert names
    missing = sorted(n for n in names if n not in classes or n not in exported)
    assert not missing, f"named in the paper or figure but not exported by hms_commander: {missing}"


def test_named_methods_and_functions_exist():
    classes, functions = _package_api()
    exported = _exported_names()
    body = _body()
    checked = 0
    for cls, method in re.findall(r"`([A-Z][A-Za-z0-9]*)\.([a-z_][A-Za-z0-9_]*)`", body):
        assert cls in classes and cls in exported, f"`{cls}.{method}`: {cls} is not exported by hms_commander"
        assert method in classes[cls], f"`{cls}.{method}` is not defined in hms_commander"
        checked += 1
    assert checked >= 5
    for func in re.findall(r"`([a-z_][A-Za-z0-9_]*)\(\)`", body):
        assert func in functions and func in exported, f"`{func}()` is not exported"
    for module in re.findall(r"`([a-z_][A-Za-z0-9_]*)\.py`", body):
        assert (PACKAGE / f"{module}.py").is_file(), f"`{module}.py` is not a hms_commander module"


def test_cited_workflow_and_notebook_counts_exist():
    body = _body()
    for workflow in re.findall(r"`(\.github/workflows/[A-Za-z0-9_.-]+)`", body):
        assert (REPO / workflow).is_file(), f"missing workflow: {workflow}"
    notebooks = len(list((REPO / "examples").glob("*.ipynb")))
    assert "Thirty-two" in body and notebooks >= 32, f"{notebooks} notebooks in examples/"
