"""Checks for the example study records, independent of installed HMS versions."""

import hashlib
import json

import pytest

from examples._calibration_study import calibration_study


@pytest.mark.parametrize("failure", [False, True])
def test_study_receipts(tmp_path, failure):
    root = tmp_path / "study"
    design = {"role": "parameter replay"}
    script = tmp_path / "experiment.py"
    script.write_text("# original")

    def run():
        with calibration_study(root, script, [], design):
            receipt = json.loads((root / "study.json").read_text())
            assert receipt["design"] == design
            assert receipt["inputs"]["script_sha256"] == hashlib.sha256(script.read_bytes()).hexdigest()
            assert "HmsCalibration.py" in receipt["inputs"]["package_sources"]
            assert not (root / "outcome.json").exists()
            (root / "evidence.txt").write_text("partial" if failure else "finished")
            if failure:
                raise RuntimeError("incomplete run")

    if failure:
        with pytest.raises(RuntimeError, match="incomplete run"):
            run()
    else:
        run()
    result = json.loads((root / "outcome.json").read_text())
    assert result["status"] == ("failed" if failure else "complete")
    lines = (root / "SHA256SUMS.txt").read_text().splitlines()
    assert len(lines) == 3
    for line in lines:
        digest, path = line.split("  ", 1)
        assert hashlib.sha256((root / path).read_bytes()).hexdigest() == digest
    with pytest.raises(FileExistsError):
        run()


def test_study_refuses_changed_script(tmp_path):
    script = tmp_path / "experiment.py"
    script.write_text("# original")
    root = tmp_path / "study"
    with pytest.raises(RuntimeError, match="inputs changed"):
        with calibration_study(root, script, [], {}):
            script.write_text("# changed")
    assert json.loads((root / "outcome.json").read_text())["status"] == "failed"
