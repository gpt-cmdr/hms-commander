"""Guard the upstream license notices and their distribution metadata."""

from hashlib import sha256
from pathlib import Path
import tomllib

import pytest


ROOT = Path(__file__).resolve().parents[1]
NOTICE_FILE = ROOT / "THIRD_PARTY_NOTICES.md"


# Hashes of the upstream files with LF line endings and no final newline.
@pytest.mark.parametrize(
    ("project", "license_url", "upstream_sha256"),
    [
        (
            "HEC-Vortex",
            "https://github.com/HydrologicEngineeringCenter/Vortex/blob/v1.1.0/LICENSE.md",
            "49ce447f7002b1acaa6387b0d374639d8a76cfbcbc2b6f0c24bb726265e682c9",
        ),
        (
            "dssrip2",
            "https://github.com/mkoohafkan/dssrip2/blob/master/LICENSE.md",
            "b470a399c3ad9ac5c18a6309cfa44729a893c8b2c24c2dc6c19fe817aeff8c25",
        ),
        (
            "RAS Commander",
            "https://github.com/gpt-cmdr/ras-commander/blob/"
            "60f99ba4fd80aab9400ef6556c43f01c536f3848/LICENSE",
            "3a48092db807d491e81f2cec16b7e232ac4069d0b38cb73ab64455c3b127df7c",
        ),
    ],
    ids=["hec-vortex", "dssrip2", "ras-commander"],
)
def test_notice_reproduces_upstream_license(project, license_url, upstream_sha256):
    assert NOTICE_FILE.is_file()
    notices = NOTICE_FILE.read_text(encoding="utf-8")
    _, heading, section = notices.partition(f"\n## {project}\n")
    assert heading, f"Missing notice for {project}"
    section = section.split("\n## ", 1)[0]
    source, opening_fence, block = section.partition("\n```text\n")
    assert f"]({license_url})" in source
    license_text, closing_fence, _ = block.partition("\n```\n")
    assert opening_fence and closing_fence, f"Missing license block for {project}"
    assert sha256(license_text.encode("utf-8")).hexdigest() == upstream_sha256


def test_notices_are_configured_as_distribution_license_files():
    with (ROOT / "pyproject.toml").open("rb") as pyproject:
        license_files = tomllib.load(pyproject)["project"].get("license-files", [])
    assert "LICENSE" in license_files
    assert NOTICE_FILE.name in license_files
