"""Regression tests: HmsCmdr must not report an aborted HEC-HMS run as a success.

The run logs under ``tests/fixtures/hms_run_logs`` were captured from real
HEC-HMS computes of the 4.13 ``tenk`` and ``castro`` samples, and the ``.run``
files are the shipped sample files (see the README there). HEC-HMS 4.10
aborts ``tenk``, yet the process exits normally and, before this fix,
``HmsCmdr.compute_run`` returned True. Without ``hms_exe_path`` the old
discovery also picked 4.10 first, because folder names sorted as text.
"""

from __future__ import annotations

import ast
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from hms_commander import HmsCmdr, HmsExamples, HmsJython, HmsPrj
from hms_commander import _run_lock
from hms_commander._run_lock import OutputLock, lock_path_for, move_no_replace

TESTS_DIR = Path(__file__).parent
LOGS = TESTS_DIR / "fixtures" / "hms_run_logs"
RUN_FILES = LOGS / "run_files"
TENK_ABORTED = LOGS / "tenk_hms410_aborted_run_log.txt"
TENK_FINISHED = LOGS / "tenk_hms413_finished_run_log.txt"
TENK_ABORTED_STDOUT = LOGS / "tenk_hms410_aborted_stdout.txt"
CASTRO_FUTURE_FINISHED = LOGS / "castro_hms413_future_finished_run_log.txt"
CASTRO_FUTURE_ABORTED = LOGS / "castro_hms413_future_aborted_run_log.txt"
PROJECT_411 = TESTS_DIR / "projects" / "2014.08_HMS" / "A1000000_upgrade_411"
PROJECT_33 = TESTS_DIR / "projects" / "2014.08_HMS" / "A1000000_baseline_33"
TENK = "Jan 96 storm"   # Log File: Jan_96_storm.log, DSS File: Jan_96_storm.dss
FUTURE = "Future"       # Log File: Future.log, DSS File: Future.dss


def _text(path: Path) -> str:
    return path.read_bytes().decode("latin-1")


def _bytes(*paths: Path) -> bytes:
    return b"".join(p.read_bytes() for p in paths)


# ---------------------------------------------------------------------------
# Run-log judgement on real logs
# ---------------------------------------------------------------------------

def test_aborted_log_is_a_failure():
    ok, reason, lines = HmsCmdr._check_run_log(_text(TENK_ABORTED), TENK)
    assert ok is False
    assert "15303" in reason
    assert any(line.startswith("ERROR 20137:") for line in lines)
    assert any(line.startswith("WARNING 15303:") for line in lines)


def test_finished_log_with_warnings_is_a_success():
    text = _text(TENK_FINISHED)
    assert "WARNING 40503" in text  # warnings alone do not fail a run
    ok, reason, lines = HmsCmdr._check_run_log(text, TENK)
    assert ok is True, reason
    assert lines == []


def test_a_log_of_another_run_is_not_evidence():
    # A finished "Jan 96 storm" log says nothing about run "Future"
    ok, reason, _ = HmsCmdr._check_run_log(_text(TENK_FINISHED), FUTURE)
    assert ok is False and "Future" in reason


def test_only_the_last_attempt_of_the_run_counts():
    assert HmsCmdr._check_run_log(_text(TENK_ABORTED) + _text(TENK_FINISHED), TENK)[0] is True
    assert HmsCmdr._check_run_log(_text(TENK_FINISHED) + _text(TENK_ABORTED), TENK)[0] is False


def test_log_without_finish_note_is_a_failure():
    began_only = _text(TENK_FINISHED).split("NOTE 15302")[0]
    ok, reason, _ = HmsCmdr._check_run_log(began_only, TENK)
    assert ok is False and "15302" in reason
    assert HmsCmdr._check_run_log("", TENK)[0] is False


# Review 1, finding 2: two real run blocks of different runs in one log


@pytest.mark.parametrize("order", ["target_first", "target_last"])
def test_finished_target_is_not_failed_by_another_runs_abort(order):
    blocks = [_text(TENK_FINISHED), _text(CASTRO_FUTURE_ABORTED)]
    text = "".join(blocks if order == "target_first" else blocks[::-1])
    assert HmsCmdr._check_run_log(text, TENK)[0] is True
    assert HmsCmdr._check_run_log(text, FUTURE)[0] is False


@pytest.mark.parametrize("order", ["target_first", "target_last"])
def test_aborted_target_is_not_credited_with_another_runs_success(order):
    blocks = [_text(TENK_ABORTED), _text(CASTRO_FUTURE_FINISHED)]
    text = "".join(blocks if order == "target_first" else blocks[::-1])
    ok, _, lines = HmsCmdr._check_run_log(text, TENK)
    assert ok is False
    assert any(line.startswith("ERROR 20137:") for line in lines)
    assert HmsCmdr._check_run_log(text, FUTURE)[0] is True


def test_sample_run_logs_name_their_run():
    """Every shipped sample run log quotes its own run name in NOTE 15301 and 15302."""
    for path, name in [(TENK_FINISHED, TENK), (CASTRO_FUTURE_FINISHED, FUTURE)]:
        text = _text(path)
        assert re.search(rf'^NOTE 15301:\s+Began computing simulation run "{name}"', text, re.M)
        assert re.search(rf'^NOTE 15302:\s+Finished computing simulation run "{name}"', text, re.M)


# ---------------------------------------------------------------------------
# The generated script's failure line, through the HMS 4.x execution path
# ---------------------------------------------------------------------------

def test_execute_via_java_fails_on_the_script_failure_line(tmp_path, monkeypatch):
    """HEC-HMS exits with 0 after the 4.10 abort; the stdout line decides."""
    install = tmp_path / "4.10"
    (install / "jre" / "bin").mkdir(parents=True)
    (install / "jre" / "bin" / "java.exe").write_bytes(b"")
    (install / "hms.jar").write_bytes(b"")
    script = tmp_path / "hms_script.py"
    script.write_text("# script")
    captured = TENK_ABORTED_STDOUT.read_text()

    def fake_run(cmd, **kwargs):
        return subprocess.CompletedProcess(cmd, 0, stdout=captured, stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    ok, stdout, _ = HmsJython._execute_via_java(script, install)
    assert ok is False and stdout == captured

    finished = "Project opened successfully: tenk\nComputation completed for: Jan 96 storm\n"
    monkeypatch.setattr(
        subprocess, "run",
        lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, stdout=finished, stderr=""),
    )
    assert HmsJython._execute_via_java(script, install)[0] is True


# ---------------------------------------------------------------------------
# _verify_run against a pre-launch snapshot (review 1, finding 1)
# ---------------------------------------------------------------------------

@pytest.fixture
def project(tmp_path):
    """A folder with the shipped tenk.run and castro.run sample files."""
    folder = tmp_path / "project"
    folder.mkdir()
    for name in ("tenk.run", "castro.run"):
        shutil.copy(RUN_FILES / name, folder / name)
    return folder


def _paths(folder, run=TENK):
    log, dss, problem = HmsCmdr._run_output_files(folder, run)
    assert problem == ""
    return log, dss


def _set_mtime_ns(path: Path, mtime_ns: int):
    os.utime(path, ns=(mtime_ns, mtime_ns))


def test_output_names_come_from_the_run_file(project):
    log, dss = _paths(project)
    assert (log.name, dss.name) == ("Jan_96_storm.log", "Jan_96_storm.dss")


def test_new_finished_log_and_new_dss_are_verified(project):
    snap = HmsCmdr._snapshot_run(project, TENK)
    log, dss = _paths(project)
    log.write_bytes(TENK_FINISHED.read_bytes())
    dss.write_bytes(b"results")
    assert HmsCmdr._verify_run(True, snap) is True


def test_aborted_run_fails_even_with_a_new_dss(project):
    # HEC-HMS 4.10 created the results DSS before it aborted
    snap = HmsCmdr._snapshot_run(project, TENK)
    log, dss = _paths(project)
    log.write_bytes(TENK_ABORTED.read_bytes())
    dss.write_bytes(b"results")
    assert HmsCmdr._verify_run(True, snap) is False


def _no_backups(log: Path) -> bool:
    return HmsCmdr._log_backups(log) == []


def test_unchanged_recent_outputs_fail(project):
    # Written a moment before launch and not touched by the run
    log, dss = _paths(project)
    log.write_bytes(TENK_FINISHED.read_bytes())
    dss.write_bytes(b"results")
    snap = HmsCmdr._snapshot_run(project, TENK)
    assert HmsCmdr._verify_run(True, snap) is False
    # The prior log is put back when the run wrote none
    assert log.read_bytes() == TENK_FINISHED.read_bytes()
    assert _no_backups(log)


# Review 2, finding 2: a run log replaced by identical bytes


def test_byte_identical_log_replacement_is_new_evidence(project):
    """A short repeated run can write exactly the same log bytes."""
    log, dss = _paths(project)
    log.write_bytes(TENK_FINISHED.read_bytes())
    dss.write_bytes(b"results A")
    stamp = log.stat().st_mtime_ns
    snap = HmsCmdr._snapshot_run(project, TENK)
    assert not log.exists()                                  # moved aside
    (backup,) = HmsCmdr._log_backups(log)
    assert backup == snap["log_backup"]
    assert backup.read_bytes() == TENK_FINISHED.read_bytes()
    log.write_bytes(TENK_FINISHED.read_bytes())              # same bytes
    _set_mtime_ns(log, stamp)                                # and the same time
    dss.write_bytes(b"results B")
    assert HmsCmdr._verify_run(True, snap) is True
    assert _no_backups(log)                                  # backup removed
    assert log.read_bytes() == TENK_FINISHED.read_bytes()


def test_prior_log_is_put_back_after_a_failed_run_without_a_log(project):
    log, dss = _paths(project)
    log.write_bytes(TENK_FINISHED.read_bytes())
    snap = HmsCmdr._snapshot_run(project, TENK)
    assert HmsCmdr._verify_run(False, snap) is False
    assert log.read_bytes() == TENK_FINISHED.read_bytes()
    assert _no_backups(log)


def test_a_failed_run_keeps_its_own_new_log(project):
    log, dss = _paths(project)
    log.write_bytes(TENK_FINISHED.read_bytes())
    snap = HmsCmdr._snapshot_run(project, TENK)
    log.write_bytes(TENK_ABORTED.read_bytes())
    dss.write_bytes(b"results")
    assert HmsCmdr._verify_run(True, snap) is False
    assert log.read_bytes() == TENK_ABORTED.read_bytes()
    assert _no_backups(log)


def test_prior_log_is_put_back_when_launch_raises(project, monkeypatch):
    log, _ = _paths(project)
    log.write_bytes(TENK_FINISHED.read_bytes())

    def boom(**kwargs):
        raise FileNotFoundError("HMS path not found")

    monkeypatch.setattr(HmsJython, "execute_script", staticmethod(boom))
    with pytest.raises(FileNotFoundError):
        HmsCmdr._execute_and_verify(TENK, project, "# script", hms_exe_path=project)
    assert log.read_bytes() == TENK_FINISHED.read_bytes()
    assert _no_backups(log)


# Review 3, finding 2: backups never replace a file, and interrupted calls are recovered


@pytest.mark.parametrize("name_suffix", [".hms-commander-prev", ".hms-commander-prev-mine", ".hms-commander-prev-" + "0" * 31])
def test_an_existing_file_with_a_backup_like_name_is_never_touched(project, name_suffix):
    """A user's file, including the fixed name earlier versions of this PR used."""
    log, dss = _paths(project)
    user_file = log.with_name(log.name + name_suffix)
    user_file.write_bytes(b"user-owned file")
    log.write_bytes(TENK_ABORTED.read_bytes())
    for writes_log in (True, False):
        snap = HmsCmdr._snapshot_run(project, TENK)
        assert snap["log_backup"] != user_file
        if writes_log:
            log.write_bytes(TENK_FINISHED.read_bytes())
            dss.write_bytes(b"results")
        HmsCmdr._verify_run(True, snap)
        assert user_file.read_bytes() == b"user-owned file"
    assert log.read_bytes() == TENK_FINISHED.read_bytes()
    assert _no_backups(log)


def test_backup_names_are_unique_per_call(project):
    log, _ = _paths(project)
    names = set()
    for _ in range(3):
        log.write_bytes(TENK_FINISHED.read_bytes())
        snap = HmsCmdr._snapshot_run(project, TENK)
        names.add(snap["log_backup"].name)
        HmsCmdr._release_snapshot(snap)          # puts the log back
    assert len(names) == 3
    assert all(re.fullmatch(r"Jan_96_storm\.log\.hms-commander-prev-[0-9a-f]{32}", n) for n in names)


def _interrupt_before_any_new_log(project):
    """A call that moved the log aside and then died (its finally never ran)."""
    log, _ = _paths(project)
    log.write_bytes(TENK_FINISHED.read_bytes())
    abandoned = HmsCmdr._snapshot_run(project, TENK)
    assert not log.exists() and abandoned["log_backup"].exists()
    return abandoned["log_backup"]


def test_interrupted_call_without_a_new_log_is_recovered(project, caplog):
    log, dss = _paths(project)
    orphan = _interrupt_before_any_new_log(project)
    logger = logging.getLogger("hms_commander.HmsCmdr")
    logger.addHandler(caplog.handler)
    try:
        with caplog.at_level(logging.WARNING, logger="hms_commander.HmsCmdr"):
            snap = HmsCmdr._snapshot_run(project, TENK)    # the next call
    finally:
        logger.removeHandler(caplog.handler)
    assert "Restored Jan_96_storm.log" in caplog.text and orphan.name in caplog.text
    assert not orphan.exists()
    # The user's log was recovered and is now this call's own backup
    assert snap["log_backup"].read_bytes() == TENK_FINISHED.read_bytes()
    # The recovered log is not evidence: this call writes nothing and fails
    dss.write_bytes(b"results")
    assert HmsCmdr._verify_run(True, snap) is False
    assert log.read_bytes() == TENK_FINISHED.read_bytes()
    assert _no_backups(log)


def test_interrupted_call_with_a_new_log_keeps_its_backup(project, caplog):
    log, dss = _paths(project)
    orphan = _interrupt_before_any_new_log(project)
    log.write_bytes(TENK_ABORTED.read_bytes())       # the interrupted run's own log
    logger = logging.getLogger("hms_commander.HmsCmdr")
    logger.addHandler(caplog.handler)
    try:
        with caplog.at_level(logging.WARNING, logger="hms_commander.HmsCmdr"):
            snap = HmsCmdr._snapshot_run(project, TENK)
    finally:
        logger.removeHandler(caplog.handler)
    assert "Kept 1 backup" in caplog.text and orphan.name in caplog.text
    assert orphan.read_bytes() == TENK_FINISHED.read_bytes()       # kept, unchanged
    log.write_bytes(TENK_FINISHED.read_bytes())
    dss.write_bytes(b"results")
    assert HmsCmdr._verify_run(True, snap) is True
    assert HmsCmdr._log_backups(log) == [orphan]                    # still kept


def test_an_orphan_backup_is_never_evidence(project):
    log, dss = _paths(project)
    _interrupt_before_any_new_log(project)
    _interrupt_before_any_new_log(project)           # two orphans: ambiguous, kept
    snap = HmsCmdr._snapshot_run(project, TENK)
    dss.write_bytes(b"results")
    assert HmsCmdr._verify_run(True, snap) is False
    assert len(HmsCmdr._log_backups(log)) == 2


@pytest.mark.parametrize("skew_s", [-10, +10])
def test_changed_outputs_pass_whatever_the_file_server_clock(project, skew_s):
    """A share whose clock is 10 s behind or ahead of this computer."""
    log, dss = _paths(project)
    log.write_bytes(TENK_ABORTED.read_bytes())
    dss.write_bytes(b"old results")
    snap = HmsCmdr._snapshot_run(project, TENK)
    log.write_bytes(TENK_FINISHED.read_bytes())
    dss.write_bytes(b"new results, written by the run")
    for path in (log, dss):
        _set_mtime_ns(path, path.stat().st_mtime_ns + skew_s * 1_000_000_000)
    assert HmsCmdr._verify_run(True, snap) is True


def test_unchanged_outputs_fail_even_with_a_future_time(project):
    log, dss = _paths(project)
    log.write_bytes(TENK_FINISHED.read_bytes())
    dss.write_bytes(b"results")
    ahead = log.stat().st_mtime_ns + 3600 * 1_000_000_000
    for path in (log, dss):
        _set_mtime_ns(path, ahead)
    snap = HmsCmdr._snapshot_run(project, TENK)
    assert HmsCmdr._verify_run(True, snap) is False


def test_rewrites_with_equal_size_and_time_are_detected(project):
    """Coarse (FAT, network) timestamps: the content decides."""
    log, dss = _paths(project)
    old_log = TENK_FINISHED.read_bytes().replace(b"19:29:", b"18:29:")  # same length
    log.write_bytes(old_log)
    dss.write_bytes(b"results A")
    stamp_log, stamp_dss = log.stat().st_mtime_ns, dss.stat().st_mtime_ns
    snap = HmsCmdr._snapshot_run(project, TENK)
    log.write_bytes(TENK_FINISHED.read_bytes())
    dss.write_bytes(b"results B")
    _set_mtime_ns(log, stamp_log)
    _set_mtime_ns(dss, stamp_dss)
    assert len(old_log) == log.stat().st_size
    assert HmsCmdr._verify_run(True, snap) is True


def test_unchanged_dss_fails_although_the_log_changed(project):
    log, dss = _paths(project)
    dss.write_bytes(b"results")
    snap = HmsCmdr._snapshot_run(project, TENK)
    log.write_bytes(TENK_FINISHED.read_bytes())
    assert HmsCmdr._verify_run(True, snap) is False


def test_a_finished_section_followed_by_a_new_abort_fails(project):
    log, dss = _paths(project)
    log.write_bytes(TENK_FINISHED.read_bytes())     # an earlier, finished run
    snap = HmsCmdr._snapshot_run(project, TENK)
    log.write_bytes(TENK_FINISHED.read_bytes() + TENK_ABORTED.read_bytes())
    dss.write_bytes(b"results")
    assert HmsCmdr._verify_run(True, snap) is False


def test_missing_log_fails(project):
    snap = HmsCmdr._snapshot_run(project, TENK)
    _, dss = _paths(project)
    dss.write_bytes(b"results")
    assert HmsCmdr._verify_run(True, snap) is False


def test_failed_script_stays_a_failure(project):
    snap = HmsCmdr._snapshot_run(project, TENK)
    log, dss = _paths(project)
    log.write_bytes(TENK_FINISHED.read_bytes())
    dss.write_bytes(b"results")
    assert HmsCmdr._verify_run(False, snap) is False


def test_failure_reason_and_log_lines_are_logged(project, caplog):
    snap = HmsCmdr._snapshot_run(project, TENK)
    log, dss = _paths(project)
    log.write_bytes(TENK_ABORTED.read_bytes())
    dss.write_bytes(b"results")
    logger = logging.getLogger("hms_commander.HmsCmdr")
    logger.addHandler(caplog.handler)
    try:
        with caplog.at_level(logging.ERROR, logger="hms_commander.HmsCmdr"):
            HmsCmdr._verify_run(True, snap)
    finally:
        logger.removeHandler(caplog.handler)
    assert "aborted the run" in caplog.text
    assert "ERROR 20137" in caplog.text


# Review 1, finding 2: a log file shared by two runs


@pytest.fixture
def shared_project(project):
    """tenk.run and castro.run with "Jan 96 storm" and "Future" writing shared.log."""
    for name in ("tenk.run", "castro.run"):
        path = project / name
        path.write_text(re.sub(r"Log File: .*", "Log File: shared.log", path.read_text()))
    return project


def test_shared_log_runs_are_detected(shared_project):
    groups = HmsCmdr._shared_log_runs(shared_project, [TENK, FUTURE, "Current"])
    assert list(groups.values()) == [[TENK, FUTURE, "Current"]]


@pytest.mark.parametrize(
    "target_block, other_block, target_ok",
    [(TENK_FINISHED, CASTRO_FUTURE_ABORTED, True), (TENK_ABORTED, CASTRO_FUTURE_FINISHED, False)],
)
def test_shared_log_credits_each_run_with_its_own_block(shared_project, target_block, other_block, target_ok):
    log, tenk_dss = _paths(shared_project, TENK)
    _, future_dss = _paths(shared_project, FUTURE)
    for order in ([target_block, other_block], [other_block, target_block]):
        snaps = {run: HmsCmdr._snapshot_run(shared_project, run) for run in (TENK, FUTURE)}
        log.write_bytes(_bytes(*order))
        tenk_dss.write_bytes(b"tenk results")
        future_dss.write_bytes(b"castro results")
        assert HmsCmdr._verify_run(True, snaps[TENK]) is target_ok
        assert HmsCmdr._verify_run(True, snaps[FUTURE]) is (not target_ok)
        for path in (log, tenk_dss, future_dss):
            path.unlink()


def test_a_log_holding_only_another_runs_section_is_not_evidence(shared_project):
    # Observed with HEC-HMS 4.13: in one session, a shared Log File holds only
    # the last run's section. compute_batch therefore runs such runs in
    # separate sessions (see the wrapper tests below).
    snaps = {run: HmsCmdr._snapshot_run(shared_project, run) for run in (TENK, FUTURE)}
    log, tenk_dss = _paths(shared_project, TENK)
    _, future_dss = _paths(shared_project, FUTURE)
    log.write_bytes(CASTRO_FUTURE_FINISHED.read_bytes())
    tenk_dss.write_bytes(b"tenk results")
    future_dss.write_bytes(b"castro results")
    assert HmsCmdr._verify_run(True, snaps[TENK]) is False
    assert HmsCmdr._verify_run(True, snaps[FUTURE]) is True


# Review 2, finding 1: compute_batch keeps each shared-log run's evidence


def _batch_project(tmp_path, shared: bool):
    """The committed A1000000 project plus the shipped tenk.run and castro.run."""
    folder = tmp_path / "batch"
    shutil.copytree(PROJECT_411, folder)
    for name in ("tenk.run", "castro.run"):
        text = (RUN_FILES / name).read_text()
        if shared:
            text = re.sub(r"Log File: .*", "Log File: shared.log", text)
        (folder / name).write_text(text)
    install = tmp_path / "HEC-HMS" / "4.13"
    install.mkdir(parents=True)
    (install / "hms.jar").write_bytes(b"")
    return HmsPrj().initialize(folder, hms_exe_path=install)


def _fake_hms(monkeypatch, sections, after_compute=None):
    """
    Stand in for HEC-HMS: for each run named in the script, in order, rewrite
    that run's log with its real captured section (as HEC-HMS 4.13 rewrites a
    shared log for every run) and write its results DSS. Records each session.
    """
    sessions = []

    def execute_script(script_content, hms_exe_path, working_dir=None, **kwargs):
        names = re.findall(r'^run_name = "(.*)"$', script_content, re.M) or ast.literal_eval(
            re.search(r"^run_names = (\[.*\])$", script_content, re.M).group(1))
        sessions.append(list(names))
        stdout = ""
        for name in names:
            log, dss, _ = HmsCmdr._run_output_files(working_dir, name)
            log.write_bytes(sections[name].read_bytes())
            dss.write_bytes(f"results of {name}, session {len(sessions)}".encode())
            stdout += f"Completed: {name}\n"
        if after_compute:
            after_compute(Path(working_dir), names)
        return True, stdout, ""

    monkeypatch.setattr(HmsJython, "execute_script", staticmethod(execute_script))
    return sessions


def test_batch_with_a_shared_log_verifies_every_successful_run(tmp_path, monkeypatch):
    prj = _batch_project(tmp_path, shared=True)
    sessions = _fake_hms(monkeypatch, {TENK: TENK_FINISHED, FUTURE: CASTRO_FUTURE_FINISHED})
    assert HmsCmdr.compute_batch([TENK, FUTURE], hms_object=prj) == {TENK: True, FUTURE: True}
    assert sessions == [[TENK], [FUTURE]]          # one session per run, in order


def test_batch_with_a_shared_log_still_fails_an_aborted_run(tmp_path, monkeypatch):
    prj = _batch_project(tmp_path, shared=True)
    _fake_hms(monkeypatch, {TENK: TENK_ABORTED, FUTURE: CASTRO_FUTURE_FINISHED})
    assert HmsCmdr.compute_batch([TENK, FUTURE], hms_object=prj) == {TENK: False, FUTURE: True}
    _fake_hms(monkeypatch, {TENK: TENK_FINISHED, FUTURE: CASTRO_FUTURE_ABORTED})
    assert HmsCmdr.compute_batch([TENK, FUTURE], hms_object=prj) == {TENK: True, FUTURE: False}


def test_batch_without_shared_logs_uses_one_session(tmp_path, monkeypatch):
    prj = _batch_project(tmp_path, shared=False)
    sessions = _fake_hms(monkeypatch, {TENK: TENK_FINISHED, FUTURE: CASTRO_FUTURE_ABORTED})
    assert HmsCmdr.compute_batch([TENK, FUTURE], hms_object=prj) == {TENK: True, FUTURE: False}
    assert sessions == [[TENK, FUTURE]]


@pytest.mark.parametrize("filename,damage", [
    ("A100_1PCT.basin", "empty"),
    ("1__24HR.met", "empty"),
    ("Control_5.control", "missing"),
    ("A1000000.hms", "prefix"),
    ("A1000000.run", "prefix"),
    ("A1000000.gage", "prefix"),
    ("A100_1PCT.basin", "partial"),
    ("A100_1PCT.basin", "prefix"),
    ("A100_1PCT.basin", "open_tail"),
    ("1__24HR.met", "prefix"),
    ("tenk.run", "missing"),  # the run file can differ from the project stem
])
def test_finished_run_rejects_damaged_model(tmp_path, monkeypatch, caplog, filename, damage):
    prj = _batch_project(tmp_path, shared=False)
    dest = tmp_path / "copy"
    original = (prj.project_folder / filename).read_bytes()
    log, _, _ = HmsCmdr._run_output_files(prj.project_folder, TENK)
    log.write_bytes(TENK_ABORTED.read_bytes())

    def damage_copy(folder, names):
        path = folder / filename
        if damage == "missing":
            path.unlink()
        elif damage == "empty":
            path.write_bytes(b"")
        elif damage == "partial":
            path.write_bytes(original[:16384])
        elif damage == "open_tail":
            path.write_bytes(original.rstrip()[:-1])
        else:
            # A perfectly closed first block, with every later block gone.
            header, end, rest = original.partition(b"\nEnd:")
            assert end and rest.strip()
            path.write_bytes(header + end + b"\n")

    _fake_hms(monkeypatch, {TENK: TENK_FINISHED}, damage_copy)
    assert HmsCmdr.compute_run(TENK, hms_object=prj, dest_folder=dest, save_project=False) is False
    assert (prj.project_folder / filename).read_bytes() == original
    assert filename in caplog.text
    assert (dest / log.name).read_bytes() == TENK_FINISHED.read_bytes()
    assert _no_backups(dest / log.name)


@pytest.mark.parametrize("shared,damage_on", [(False, TENK), (True, TENK), (True, FUTURE)])
def test_batch_stops_using_a_damaged_project(tmp_path, monkeypatch, shared, damage_on):
    prj = _batch_project(tmp_path, shared)

    def truncate(folder, names):
        if damage_on in names:
            (folder / "1__24HR.met").write_bytes(b"")

    sessions = _fake_hms(monkeypatch, {TENK: TENK_FINISHED, FUTURE: CASTRO_FUTURE_FINISHED}, truncate)
    assert HmsCmdr.compute_batch([TENK, FUTURE], hms_object=prj) == {TENK: False, FUTURE: False}
    if shared:
        assert sessions == ([[TENK]] if damage_on == TENK else [[TENK], [FUTURE]])
    else:
        assert sessions == [[TENK, FUTURE]]


def test_shared_log_checks_later_run_file_before_second_session(tmp_path, monkeypatch):
    prj = _batch_project(tmp_path, shared=True)

    def truncate(folder, names):
        if TENK in names:
            (folder / "castro.run").write_bytes(b"")

    sessions = _fake_hms(monkeypatch, {TENK: TENK_FINISHED, FUTURE: CASTRO_FUTURE_FINISHED}, truncate)
    assert HmsCmdr.compute_batch([TENK, FUTURE], hms_object=prj) == {TENK: False, FUTURE: False}
    assert sessions == [[TENK]]


@pytest.mark.parametrize("shared", [True, False])
def test_batch_rejects_unreadable_project_before_launch(tmp_path, monkeypatch, shared):
    from hms_commander._parsing import HmsFileParser

    prj = _batch_project(tmp_path, shared)
    read = HmsFileParser.read_file

    def unavailable(path, *args, **kwargs):
        if Path(path).suffix == ".hms":
            raise PermissionError("unavailable for integrity check")
        return read(path, *args, **kwargs)

    monkeypatch.setattr(HmsFileParser, "read_file", staticmethod(unavailable))
    sessions = _fake_hms(monkeypatch, {TENK: TENK_FINISHED, FUTURE: CASTRO_FUTURE_FINISHED})
    assert HmsCmdr.compute_batch([TENK, FUTURE], hms_object=prj) == {TENK: False, FUTURE: False}
    assert sessions == []


def test_parallel_and_parameter_checks_use_only_the_working_copy(tmp_path, monkeypatch):
    prj = _batch_project(tmp_path, shared=False)

    def truncate(folder, names):
        if TENK in names:
            (folder / "A100_1PCT.basin").write_bytes(b"")

    _fake_hms(monkeypatch, {TENK: TENK_FINISHED, FUTURE: CASTRO_FUTURE_FINISHED}, truncate)
    assert HmsCmdr.compute_parallel([TENK, FUTURE], hms_object=prj) == {TENK: False, FUTURE: True}
    dest = tmp_path / "modified"
    assert HmsCmdr.compute_with_parameters(
        TENK, "A100_1PCT", {}, hms_object=prj, dest_folder=dest
    ) == (False, dest)
    assert (prj.project_folder / "A100_1PCT.basin").stat().st_size > 0


def test_valid_conversion_and_unregistered_files_do_not_fail_a_run(tmp_path, monkeypatch):
    prj = _batch_project(tmp_path, shared=False)
    folder = prj.project_folder
    # Use the real 3.3 and 4.11 versions of the same project. Only a subset
    # of the registered files ships with the 4.11 fixture.
    files = ("A1000000.hms", "A100_1PCT.basin", "1__24HR.met", "Control_5.control",
             "A1000000.gage", "A1000000.run")
    for name in files:
        shutil.copyfile(PROJECT_33 / name, folder / name)
    shutil.copyfile(PROJECT_33 / "A100_1PCT.basin", folder / "unregistered.basin")

    def convert(folder, names):
        for name in files:
            shutil.copyfile(PROJECT_411 / name, folder / name)
        (folder / "unregistered.basin").unlink()

    _fake_hms(monkeypatch, {TENK: TENK_FINISHED}, convert)
    assert HmsCmdr.compute_run(TENK, hms_object=prj) is True


@pytest.mark.parametrize("legacy", [False, True])
def test_component_paths_come_from_the_working_registry(tmp_path, monkeypatch, legacy):
    prj = _batch_project(tmp_path, shared=False)
    folder = prj.project_folder
    # The logical model name and its physical file name need not match.
    target = folder / "models" / "storm event.met"
    target.parent.mkdir()
    (folder / "1__24HR.met").rename(target)
    registry = prj.project_file
    reference = "1%_24HR_Atlas14.met" if legacy else "1__24HR.met"
    registry.write_text(registry.read_text().replace(reference, r"models\storm event.met"))
    _fake_hms(monkeypatch, {TENK: TENK_FINISHED}, lambda folder, names: target.unlink())
    assert HmsCmdr.compute_run(TENK, hms_object=prj) is False


# ---------------------------------------------------------------------------
# Review 3, finding 1: overlapping computes, with real processes and stubbed HMS
# ---------------------------------------------------------------------------

REPO_ROOT = TESTS_DIR.parent

_CHILD = r'''
import os, sys, time
from pathlib import Path
from hms_commander import HmsCmdr, HmsJython

project, run, label, mode, hold, timeout, events, log_src = sys.argv[1:9]
project, hold, timeout, events = Path(project), float(hold), float(timeout), Path(events)

def event(text):
    with open(events, "a", encoding="utf-8") as f:
        f.write(f"{text} {label}\n")
        f.flush()

def fake_execute_script(script_content, hms_exe_path, working_dir=None, **kwargs):
    event("exec-start")
    if mode == "hold-until-B":
        # Include interpreter startup in the test watchdog, not the lock race.
        deadline = time.monotonic() + 45
        while not any(line.startswith("result-") and line.endswith(" B")
                      for line in events.read_text().splitlines()):
            if time.monotonic() >= deadline:
                raise TimeoutError("B did not finish while A held the lock")
            time.sleep(0.05)
        mode_write = True
    else:
        time.sleep(hold)
        mode_write = mode == "write"
    if mode == "crash":
        os._exit(3)                      # dies holding the lock, log moved aside
    if mode_write:
        log, dss, _ = HmsCmdr._run_output_files(working_dir, run)
        log.write_bytes(Path(log_src).read_bytes())
        dss.write_bytes(f"results of {label}".encode())
    event("exec-end")
    return True, "", ""                  # HEC-HMS exits normally either way

HmsJython.execute_script = staticmethod(fake_execute_script)
event(f"pid-{os.getpid()}")   # the interpreter's pid (a venv launcher may sit above it)
try:
    ok = HmsCmdr._execute_and_verify(run, project, "# script", hms_exe_path=project, timeout=timeout)[0]
    event(f"result-{ok}")
except TimeoutError as e:
    event("result-timeout")
    print(e, file=sys.stderr)
'''


def _child(tmp_path, project, run, label, mode, hold, events, timeout=60, log_src=TENK_FINISHED):
    script = tmp_path / "child.py"
    script.write_text(_CHILD)
    env = dict(os.environ, PYTHONPATH=str(REPO_ROOT), PYTHONDONTWRITEBYTECODE="1")
    return subprocess.Popen(
        [sys.executable, str(script), str(project), run, label, mode,
         str(hold), str(timeout), str(events), str(log_src)],
        env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )


def _wait_for(events: Path, text: str, limit: float = 60.0):
    deadline = time.monotonic() + limit
    while time.monotonic() < deadline:
        if events.exists() and text in events.read_text():
            return
        time.sleep(0.05)
    raise AssertionError(f"'{text}' not seen in {events}")


def _released(lock_file: Path) -> bool:
    """A lock file left behind after release: kept (never deleted), record cleared."""
    return lock_file.exists() and lock_file.stat().st_size == 0


def _events(events: Path):
    return events.read_text().split("\n")[:-1]


def _pid(events: Path, label: str) -> int:
    """The child's own process id, as it recorded it."""
    return next(int(e.split()[0][4:]) for e in _events(events)
                if e.startswith("pid-") and e.endswith(f" {label}"))


def test_overlapping_computes_of_the_same_run_are_serialized(project, tmp_path):
    """The reviewer's overlap: A writes nothing, B succeeds while A is running."""
    log, dss = _paths(project)
    log.write_bytes(TENK_ABORTED.read_bytes())
    dss.write_bytes(b"old results")
    events = tmp_path / "events.txt"
    a = _child(tmp_path, project, TENK, "A", "nothing", 2.0, events)
    _wait_for(events, "exec-start A")                       # A holds the outputs
    b = _child(tmp_path, project, TENK, "B", "write", 0.2, events)
    for proc in (a, b):
        out, err = proc.communicate(timeout=120)
        assert proc.returncode == 0, err
    seq = _events(events)
    # B did not start until A had finished and verified
    assert seq.index("exec-start B") > seq.index("exec-end A")
    assert "result-False A" in seq                            # A is not credited with B's outputs
    assert "result-True B" in seq
    assert log.read_bytes() == TENK_FINISHED.read_bytes()
    assert _released(lock_path_for(log)) and _released(lock_path_for(dss))


def test_independent_runs_in_one_project_are_not_serialized(project, tmp_path):
    """Jan 96 storm and Future have their own log and DSS files."""
    events = tmp_path / "events.txt"
    a = _child(tmp_path, project, TENK, "A", "hold-until-B", 0, events, log_src=TENK_FINISHED)
    _wait_for(events, "exec-start A")
    b = _child(tmp_path, project, FUTURE, "B", "write", 0.2, events, log_src=CASTRO_FUTURE_FINISHED)
    for proc in (a, b):
        out, err = proc.communicate(timeout=120)
        assert proc.returncode == 0, err
    seq = _events(events)
    assert seq.index("exec-end B") < seq.index("exec-end A")   # B ran while A ran
    assert {"result-True A", "result-True B"} <= set(seq)


def test_two_runs_sharing_a_log_are_serialized(shared_project, tmp_path):
    events = tmp_path / "events.txt"
    a = _child(tmp_path, shared_project, TENK, "A", "write", 2.0, events, log_src=TENK_FINISHED)
    _wait_for(events, "exec-start A")
    b = _child(tmp_path, shared_project, FUTURE, "B", "write", 0.2, events, log_src=CASTRO_FUTURE_FINISHED)
    for proc in (a, b):
        out, err = proc.communicate(timeout=120)
        assert proc.returncode == 0, err
    seq = _events(events)
    assert seq.index("exec-start B") > seq.index("exec-end A")
    assert {"result-True A", "result-True B"} <= set(seq)


def test_waiting_longer_than_the_timeout_fails_clearly(project, tmp_path):
    events = tmp_path / "events.txt"
    a = _child(tmp_path, project, TENK, "A", "hold-until-B", 0, events)
    _wait_for(events, "exec-start A")
    b = _child(tmp_path, project, TENK, "B", "write", 0.0, events, timeout=1)
    out, err = b.communicate(timeout=120)
    _, a_err = a.communicate(timeout=120)
    assert a.returncode == 0, a_err
    assert "result-timeout B" in _events(events)
    assert "exec-start B" not in _events(events)
    assert "Timed out waiting for another compute" in err and f'"pid": {_pid(events, "A")}' in err


def test_a_crashed_holder_does_not_block_and_its_backup_is_recovered(project, tmp_path, caplog):
    log, dss = _paths(project)
    log.write_bytes(TENK_ABORTED.read_bytes())               # the user's earlier log
    events = tmp_path / "events.txt"
    a = _child(tmp_path, project, TENK, "A", "crash", 0.0, events)
    a.communicate(timeout=120)
    assert a.returncode == 3
    # A died between moving the log aside and verifying
    assert not log.exists() and len(HmsCmdr._log_backups(log)) == 1
    assert lock_path_for(log).stat().st_size > 0              # its record is still there

    def fake(script_content, hms_exe_path, working_dir=None, **kwargs):
        log.write_bytes(TENK_FINISHED.read_bytes())
        dss.write_bytes(b"results")
        return True, "", ""

    logger = logging.getLogger("hms_commander")
    logger.addHandler(caplog.handler)
    try:
        with caplog.at_level(logging.WARNING):
            with pytest.MonkeyPatch.context() as mp:
                mp.setattr(HmsJython, "execute_script", staticmethod(fake))
                ok = HmsCmdr._execute_and_verify(TENK, project, "# script", hms_exe_path=project, timeout=5)[0]
    finally:
        logger.removeHandler(caplog.handler)
    assert ok is True
    assert "Taking over a stale lock" in caplog.text and f'"pid": {_pid(events, "A")}' in caplog.text
    assert "Restored Jan_96_storm.log" in caplog.text
    assert _no_backups(log) and _released(lock_path_for(log))


def test_a_nested_compute_on_the_same_outputs_is_refused(project, monkeypatch):
    """The reviewer's in-thread probe: B starts inside A's execution."""
    log, dss = _paths(project)
    log.write_bytes(TENK_ABORTED.read_bytes())
    inner_error = []

    def outer(script_content, hms_exe_path, working_dir=None, **kwargs):
        try:
            HmsCmdr._execute_and_verify(TENK, project, "# B", hms_exe_path=project, timeout=5)
        except RuntimeError as e:
            inner_error.append(str(e))
        return True, "", ""                                    # A writes nothing

    monkeypatch.setattr(HmsJython, "execute_script", staticmethod(outer))
    assert HmsCmdr._execute_and_verify(TENK, project, "# A", hms_exe_path=project, timeout=5)[0] is False
    assert inner_error and "already computing" in inner_error[0]
    assert log.read_bytes() == TENK_ABORTED.read_bytes()       # prior log put back


def test_parallel_workers_never_share_a_folder(tmp_path, monkeypatch):
    """compute_parallel used worker_(i % max_workers); a later run could reuse a busy folder."""
    prj = _batch_project(tmp_path, shared=False)
    durations = {TENK: 1.0, FUTURE: 0.1, "Current": 0.6, "1%(100YR)RUN": 0.1}
    active, clashes, guard = {}, [], threading.Lock()

    def fake(script_content, hms_exe_path, working_dir=None, **kwargs):
        run = re.search(r'^run_name = "(.*)"$', script_content, re.M).group(1)
        folder = str(working_dir)
        with guard:
            if folder in active:
                clashes.append((run, active[folder]))
            active[folder] = run
        time.sleep(durations[run])
        with guard:
            active.pop(folder, None)
        return True, "", ""

    monkeypatch.setattr(HmsJython, "execute_script", staticmethod(fake))
    results = HmsCmdr.compute_parallel(list(durations), max_workers=2, hms_object=prj,
                                       dest_folder=tmp_path / "workers")
    assert set(results) == set(durations)
    assert clashes == []



# ---------------------------------------------------------------------------
# Review 4, finding 1: lock files are never deleted, so no two holders
# ---------------------------------------------------------------------------

@pytest.mark.skipif(os.name == "nt", reason="the unlink race is a POSIX (fcntl) race")
def test_posix_release_never_lets_two_processes_hold_the_lock(tmp_path, monkeypatch):
    """
    The reviewer's interleaving. A unlocks and pauses where it used to delete
    the lock file; B locks the old file; A resumes. C must still be refused
    while B holds the lock. When A deleted the file, C created and locked a new
    file of the same name and held it together with B.
    """
    target = tmp_path / "Jan_96_storm.dss"
    lock_file = lock_path_for(target)
    a_unlocked, a_resume = threading.Event(), threading.Event()
    real_unlock = _run_lock._unlock

    def unlock_and_pause(fd):
        real_unlock(fd)
        if threading.current_thread().name == "A":
            a_unlocked.set()
            assert a_resume.wait(10)

    monkeypatch.setattr(_run_lock, "_unlock", unlock_and_pause)
    errors, b_holds, b_release = [], threading.Event(), threading.Event()

    def holder_a():
        try:
            with OutputLock([target], time.monotonic() + 5, "A"):
                pass
        except BaseException as e:      # pragma: no cover - reported below
            errors.append(e)

    def holder_b():
        try:
            assert a_unlocked.wait(10)
            with OutputLock([target], time.monotonic() + 5, "B"):
                b_holds.set()
                assert b_release.wait(10)
        except BaseException as e:      # pragma: no cover - reported below
            errors.append(e)

    a = threading.Thread(target=holder_a, name="A")
    b = threading.Thread(target=holder_b, name="B")
    a.start()
    b.start()
    assert b_holds.wait(10)
    inode_held_by_b = os.stat(lock_file).st_ino
    a_resume.set()                      # A finishes its release now
    a.join(10)
    assert lock_file.exists() and os.stat(lock_file).st_ino == inode_held_by_b
    with pytest.raises(TimeoutError):   # C, while B still holds the lock
        with OutputLock([target], time.monotonic() + 0.5, "C"):
            pass
    b_release.set()
    b.join(10)
    assert errors == []
    with OutputLock([target], time.monotonic() + 1, "D"):   # free again afterwards
        pass
    assert _released(lock_file)


def test_release_keeps_the_lock_file_and_clears_its_record(tmp_path):
    target = tmp_path / "Jan_96_storm.log"
    with OutputLock([target], time.monotonic() + 1, "probe"):
        assert '"purpose": "probe"' in lock_path_for(target).read_text()
    assert _released(lock_path_for(target))
    with OutputLock([target], time.monotonic() + 1, "again"):   # reused, no stale warning
        pass
    assert _released(lock_path_for(target))


def test_a_lock_file_deleted_while_waiting_is_recreated(tmp_path):
    """Deleting a lock file by hand between computes does no harm."""
    target = tmp_path / "Jan_96_storm.log"
    with OutputLock([target], time.monotonic() + 1, "first"):
        pass
    lock_path_for(target).unlink()
    with OutputLock([target], time.monotonic() + 1, "second"):
        assert lock_path_for(target).exists()


# ---------------------------------------------------------------------------
# Review 4, finding 2: one time budget for waiting and running
# ---------------------------------------------------------------------------

_HOLDER = r"""
import sys, time
from pathlib import Path
from hms_commander._run_lock import OutputLock
hold = float(sys.argv[1])
with OutputLock([Path(p) for p in sys.argv[2:]], time.monotonic() + 30, "holder"):
    print("READY", flush=True)
    time.sleep(hold)
"""


def _hold(tmp_path, paths, seconds):
    script = tmp_path / "holder.py"
    script.write_text(_HOLDER)
    env = dict(os.environ, PYTHONPATH=str(REPO_ROOT), PYTHONDONTWRITEBYTECODE="1")
    proc = subprocess.Popen([sys.executable, str(script), str(seconds), *map(str, paths)],
                            env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    assert proc.stdout.readline().strip() == "READY", proc.stderr.read()
    return proc


def _recording_hms(monkeypatch, project, sections=None):
    calls = []

    def fake(script_content, hms_exe_path, working_dir=None, timeout=None, **kwargs):
        calls.append({"timeout": timeout, "at": time.monotonic()})
        names = re.findall(r'^run_name = "(.*)"$', script_content, re.M) or ast.literal_eval(
            re.search(r"^run_names = (\[.*\])$", script_content, re.M).group(1))
        for name in names:
            log, dss, _ = HmsCmdr._run_output_files(working_dir, name)
            log.write_bytes((sections or {}).get(name, TENK_FINISHED).read_bytes())
            dss.write_bytes(f"results of {name}".encode())
        return True, "", ""

    monkeypatch.setattr(HmsJython, "execute_script", staticmethod(fake))
    return calls


def test_lock_wait_comes_out_of_the_execution_timeout(project, tmp_path, monkeypatch):
    """The reviewer's probe: a 1.2 s wait used to be followed by the full 2 s."""
    log, dss = _paths(project)
    holder = _hold(tmp_path, [log, dss], 1.2)
    calls = _recording_hms(monkeypatch, project)
    start = time.monotonic()
    ok = HmsCmdr._execute_and_verify(TENK, project, "run_name = \"Jan 96 storm\"\n",
                                     hms_exe_path=project, timeout=2)[0]
    holder.communicate(timeout=30)
    waited = calls[0]["at"] - start
    assert ok is True and waited >= 0.9
    assert calls[0]["timeout"] <= 2 - waited + 0.05


def test_a_wait_longer_than_the_budget_never_starts_hms(project, tmp_path, monkeypatch):
    log, dss = _paths(project)
    log.write_bytes(TENK_ABORTED.read_bytes())
    holder = _hold(tmp_path, [log, dss], 2.5)
    calls = _recording_hms(monkeypatch, project)
    with pytest.raises(TimeoutError, match="Timed out waiting"):
        HmsCmdr._execute_and_verify(TENK, project, "# script", hms_exe_path=project, timeout=1)
    holder.communicate(timeout=30)
    assert calls == []


def test_no_time_left_after_locking_refuses_to_start(project, monkeypatch):
    log, _ = _paths(project)
    log.write_bytes(TENK_ABORTED.read_bytes())
    calls = _recording_hms(monkeypatch, project)
    with pytest.raises(TimeoutError, match="not started"):
        HmsCmdr._execute_and_verify(TENK, project, "# script", hms_exe_path=project,
                                    deadline=time.monotonic() - 0.001)
    assert calls == []
    assert log.read_bytes() == TENK_ABORTED.read_bytes() and _no_backups(log)


def test_batch_shares_one_budget_across_waits_and_sessions(tmp_path, monkeypatch):
    prj = _batch_project(tmp_path, shared=True)
    log, tenk_dss, _ = HmsCmdr._run_output_files(prj.project_folder, TENK)
    holder = _hold(tmp_path, [log, tenk_dss], 1.2)
    calls = _recording_hms(monkeypatch, prj.project_folder,
                           {TENK: TENK_FINISHED, FUTURE: CASTRO_FUTURE_FINISHED})
    start = time.monotonic()
    results = HmsCmdr.compute_batch([TENK, FUTURE], hms_object=prj, timeout=3)
    holder.communicate(timeout=30)
    assert results == {TENK: True, FUTURE: True}
    for call in calls:   # each session gets only what is left of the 3 s
        assert call["timeout"] <= 3 - (call["at"] - start) + 0.05
    assert calls[0]["timeout"] <= 3 - 0.9


def test_compute_run_dest_folder_wait_counts_against_timeout(tmp_path, monkeypatch):
    prj = _batch_project(tmp_path, shared=False)
    dest = tmp_path / "copy"
    holder = _hold(tmp_path, [dest], 1.2)
    calls = _recording_hms(monkeypatch, dest)
    start = time.monotonic()
    assert HmsCmdr.compute_run(TENK, hms_object=prj, dest_folder=dest, timeout=2) is True
    holder.communicate(timeout=30)
    waited = calls[0]["at"] - start
    assert waited >= 0.9 and calls[0]["timeout"] <= 2 - waited + 0.05


# ---------------------------------------------------------------------------
# Review 4, finding 3: moves never replace an existing destination
# ---------------------------------------------------------------------------

def _link_fails_after_dst_appears(monkeypatch, dst: Path, content: bytes = b"user file"):
    """No hard links here, and another process creates dst just before the move."""
    def link(src, target, *args, **kwargs):
        Path(target).write_bytes(content)
        raise PermissionError(1, "hard links not supported here")

    monkeypatch.setattr(_run_lock.os, "link", link)


def test_move_refuses_a_destination_that_appears_when_hard_links_fail(tmp_path, monkeypatch):
    src, dst = tmp_path / "log", tmp_path / "log.backup"
    src.write_bytes(b"prior log")
    _link_fails_after_dst_appears(monkeypatch, dst)
    with pytest.raises(FileExistsError):
        move_no_replace(src, dst)
    assert src.read_bytes() == b"prior log" and dst.read_bytes() == b"user file"


@pytest.mark.skipif(os.name == "nt", reason="the exclusive-copy fallback is POSIX only")
def test_exclusive_copy_fallback_refuses_a_destination_that_appears(tmp_path, monkeypatch):
    src, dst = tmp_path / "log", tmp_path / "log.backup"
    src.write_bytes(b"prior log")
    _link_fails_after_dst_appears(monkeypatch, dst)
    monkeypatch.setattr(_run_lock, "_renameat2_noreplace", lambda a, b: False)
    with pytest.raises(FileExistsError):
        move_no_replace(src, dst)
    assert src.read_bytes() == b"prior log" and dst.read_bytes() == b"user file"


@pytest.mark.skipif(os.name == "nt", reason="symlinks need privileges on Windows")
@pytest.mark.parametrize("renameat2", [True, False])
def test_move_refuses_a_dangling_symlink_destination(tmp_path, monkeypatch, renameat2):
    src, dst = tmp_path / "log", tmp_path / "log.backup"
    src.write_bytes(b"prior log")
    os.symlink(tmp_path / "nowhere", dst)
    monkeypatch.setattr(_run_lock.os, "link", lambda *a, **k: (_ for _ in ()).throw(PermissionError(1, "no links")))
    if not renameat2:
        monkeypatch.setattr(_run_lock, "_renameat2_noreplace", lambda a, b: False)
    with pytest.raises(FileExistsError):
        move_no_replace(src, dst)
    assert src.read_bytes() == b"prior log" and os.path.islink(dst)


@pytest.mark.parametrize("fallback", ["platform", "exclusive_copy"])
def test_move_without_hard_links_moves_when_the_destination_is_free(tmp_path, monkeypatch, fallback):
    if fallback == "exclusive_copy" and os.name == "nt":
        pytest.skip("the exclusive-copy fallback is POSIX only")
    src, dst = tmp_path / "log", tmp_path / "log.backup"
    src.write_bytes(b"prior log")
    stamp = src.stat().st_mtime_ns - 5_000_000_000
    os.utime(src, ns=(stamp, stamp))
    monkeypatch.setattr(_run_lock.os, "link", lambda *a, **k: (_ for _ in ()).throw(PermissionError(1, "no links")))
    if fallback == "exclusive_copy":
        monkeypatch.setattr(_run_lock, "_renameat2_noreplace", lambda a, b: False)
    move_no_replace(src, dst)
    assert not src.exists() and dst.read_bytes() == b"prior log"
    assert abs(dst.stat().st_mtime_ns - stamp) < 2_000_000_000


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="renameat2 is Linux only")
def test_renameat2_noreplace_on_linux(tmp_path):
    src, dst = tmp_path / "a", tmp_path / "b"
    src.write_bytes(b"a")
    dst.write_bytes(b"b")
    try:
        moved = _run_lock._renameat2_noreplace(src, dst)
    except FileExistsError:
        moved = None
    if moved is False:
        pytest.skip("renameat2(RENAME_NOREPLACE) not available on this file system")
    assert moved is None and src.read_bytes() == b"a" and dst.read_bytes() == b"b"
    dst.unlink()
    assert _run_lock._renameat2_noreplace(src, dst) is True
    assert not src.exists() and dst.read_bytes() == b"a"


# Review 1, finding 5: results DSS (and log) metadata that cannot be found


def _edit_tenk_run(folder: Path, pattern: str, replacement: str):
    path = folder / "tenk.run"
    text = path.read_text()
    assert re.search(pattern, text)
    path.write_text(re.sub(pattern, replacement, text))


@pytest.mark.parametrize(
    "pattern, replacement, words",
    [
        (r"     DSS File: .*\n", "", "DSS File"),             # entry missing
        (r"DSS File: .*", "DSS File: ", "DSS File"),          # entry blank
        (r"     Log File: .*\n", "", "Log File"),             # log entry missing
    ],
)
def test_missing_output_metadata_fails_clearly(project, pattern, replacement, words, caplog):
    _edit_tenk_run(project, pattern, replacement)
    snap = HmsCmdr._snapshot_run(project, TENK)
    (project / "Jan_96_storm.log").write_bytes(TENK_FINISHED.read_bytes())
    (project / "Jan_96_storm.dss").write_bytes(b"results")
    logger = logging.getLogger("hms_commander.HmsCmdr")
    logger.addHandler(caplog.handler)
    try:
        with caplog.at_level(logging.ERROR, logger="hms_commander.HmsCmdr"):
            assert HmsCmdr._verify_run(True, snap) is False
    finally:
        logger.removeHandler(caplog.handler)
    assert words in caplog.text and "cannot be verified" in caplog.text


def test_run_missing_from_the_run_files_fails(project):
    snap = HmsCmdr._snapshot_run(project, "No such run")
    assert "not defined" in snap["problem"]
    assert HmsCmdr._verify_run(True, snap) is False


def test_run_metadata_is_read_from_the_working_folder(project):
    # The .run file as it is now, not a DataFrame loaded earlier
    _edit_tenk_run(project, r"DSS File: .*", "DSS File: renamed.dss")
    _, dss = _paths(project)
    assert dss.name == "renamed.dss"


# ---------------------------------------------------------------------------
# Version selection (review 1, findings 3 and 4)
# ---------------------------------------------------------------------------

def _layout(tmp_path, names):
    """A folder layout like C:/Program Files/HEC/HEC-HMS with the given versions."""
    base = tmp_path / "HEC-HMS"
    base.mkdir(exist_ok=True)
    for name in names:
        (base / name).mkdir()
        (base / name / "hms.jar").write_bytes(b"")
    return base


@pytest.fixture
def installs(tmp_path):
    base = _layout(tmp_path, ["4.7.1", "4.9", "4.10", "4.11", "4.13"])
    (base / "notes").mkdir()  # not an installation
    return base


def _find(base, version=None):
    return HmsJython.find_hms_executable(
        version=version, search_paths=[base], include_defaults=False
    )


def _name(path):
    return path.name if path is not None else None


def test_installs_are_ordered_by_number(installs):
    names = list(HmsJython._installed_hms_versions([installs], include_defaults=False))
    assert names == ["4.13", "4.11", "4.10", "4.9", "4.7.1"]


def test_no_version_selects_the_newest(installs):
    assert _find(installs).name == "4.13"


def test_project_version_is_selected_exactly(installs):
    version = HmsPrj().initialize(PROJECT_411).hms_version
    assert version == "4.11"
    assert _find(installs, version).name == "4.11"


def test_newer_patch_of_the_same_minor_is_used(installs):
    assert _find(installs, "4.7").name == "4.7.1"


def test_next_newer_minor_is_used(installs):
    assert _find(installs, "4.12").name == "4.13"
    version = HmsPrj().initialize(PROJECT_33).hms_version
    assert version == "3.3"
    assert _find(installs, version).name == "4.7.1"


def test_an_older_minor_is_never_substituted(installs):
    shutil.rmtree(installs / "4.13")
    assert _find(installs, "4.13") is None
    assert _find(installs, "4.14") is None


@pytest.mark.parametrize(
    "installed, wanted, expected",
    [
        (["4.4", "4.5", "4.13"], "4.4.1", "4.5"),        # older patch skipped
        (["4.4"], "4.4.1", None),                         # only an older patch
        (["4.4", "4.4.2", "4.4.3"], "4.4.1", "4.4.3"),    # newer patch, same minor
        (["4.4.0", "4.5"], "4.4", "4.4.0"),               # 4.4.0 equals 4.4
        (["4.5", "4.6", "4.6.1"], "4.4.1", "4.5"),        # nearest newer minor
    ],
)
def test_patch_versions(tmp_path, installed, wanted, expected):
    assert _name(_find(_layout(tmp_path, installed), wanted)) == expected


@pytest.mark.parametrize(
    "installed, wanted, expected",
    [
        (["4.10", "4.13"], "4.13-beta", "4.13"),          # release after its beta
        (["4.13-beta"], "4.13-beta", "4.13-beta"),        # exact name first
        (["4.13-beta", "4.12"], "4.13", None),            # a beta is older than 4.13
        (["4.13-beta", "4.13"], None, "4.13"),            # newest is the release
        (["4.12", "4.13-beta"], "4.12.1", "4.13-beta"),   # next newer minor
        (["4.13-rc1", "4.13-beta"], "4.13-alpha", "4.13-rc1"),
        (["4.13-rc2"], "4.13-rc10", None),                # rc2 is older than rc10
        (["4.13-rc2", "4.13-rc10"], "4.13-rc3", "4.13-rc10"),
        (["4.13-beta2"], "4.13-beta10", None),            # beta2 is older than beta10
        (["4.13-beta10", "4.13-rc2"], "4.13-beta2", "4.13-rc2"),
        (["4.13-rc2", "4.13-rc10"], None, "4.13-rc10"),   # newest is rc10
        (["4.13 Beta 2"], "4.13-beta2", "4.13 Beta 2"),   # separators and case ignored
    ],
)
def test_suffixed_versions(tmp_path, installed, wanted, expected):
    assert _name(_find(_layout(tmp_path, installed), wanted)) == expected


def test_version_ordering():
    names = ["4.13", "4.13.1", "4.9", "4.13-beta", "4.10", "4.13-rc1", "4.4", "4.4.1"]
    assert sorted(names, key=HmsJython._parse_version_text) == [
        "4.4", "4.4.1", "4.9", "4.10", "4.13-beta", "4.13-rc1", "4.13", "4.13.1"
    ]
    numbered = ["4.13-rc10", "4.13-beta10", "4.13-rc2", "4.13-beta2", "4.13-beta", "4.13-alpha1"]
    assert sorted(numbered, key=HmsJython._parse_version_text) == [
        "4.13-alpha1", "4.13-beta", "4.13-beta2", "4.13-beta10", "4.13-rc2", "4.13-rc10"
    ]
    key = HmsJython._parse_version_text
    assert key("4.13-rc2") < key("4.13-rc10") and key("4.13-beta2") < key("4.13-beta10")
    assert key("4.13b2") == key("4.13 Beta 2") == key("4.13-beta.2")
    assert key("4.13-beta") == key("4.13-beta0")


@pytest.mark.parametrize("text", ["4.13-rc1-hotfix", "4.13 custom", "4.13-pre1", "4.13-rc2b", "custom build"])
def test_ambiguous_versions_do_not_parse(text):
    assert HmsJython._parse_version_text(text) is None


@pytest.mark.parametrize("version", ["4.13-rc1-hotfix", "4.13-rc2b"])
def test_compute_setup_refuses_an_ambiguous_project_version(tmp_path, version):
    base = _layout(tmp_path, ["4.13", "4.13-rc2"])
    prj = _project(tmp_path, version)
    with pytest.raises(RuntimeError, match="not a version format"):
        HmsCmdr._ensure_hms_executable(prj, search_paths=[base], include_defaults=False)


def test_compute_setup_refuses_an_older_numbered_prerelease(tmp_path):
    base = _layout(tmp_path, ["4.13-rc2"])
    prj = _project(tmp_path, "4.13-rc10")
    with pytest.raises(RuntimeError, match="4.13-rc10"):
        HmsCmdr._ensure_hms_executable(prj, search_paths=[base], include_defaults=False)
    assert HmsJython._parse_version_text("4.4.0") == HmsJython._parse_version_text("4.4")
    assert HmsJython._parse_version_text("not a version") is None


def test_runtime_version_of_a_suffixed_folder(tmp_path):
    assert HmsJython._get_hms_version(tmp_path / "4.13-beta") == (4, 13)
    assert HmsJython._get_hms_version(tmp_path / "4.7.1") == (4, 7, 1)


def _project(tmp_path, version=None):
    dest = tmp_path / "A1000000"
    shutil.copytree(PROJECT_411, dest)
    if version is not None:
        hms = dest / "A1000000.hms"
        hms.write_text(re.sub(r"Version: .*", f"Version: {version}", hms.read_text()))
    return HmsPrj().initialize(dest)


def test_compute_setup_uses_the_project_version(installs, tmp_path):
    prj = _project(tmp_path)
    exe = HmsCmdr._ensure_hms_executable(prj, search_paths=[installs], include_defaults=False)
    assert exe.name == "4.11" and prj.hms_exe_path == exe


def test_compute_setup_refuses_when_only_older_versions_exist(installs, tmp_path):
    for name in ["4.11", "4.13"]:
        shutil.rmtree(installs / name)
    prj = _project(tmp_path)
    with pytest.raises(RuntimeError, match="4.11"):
        HmsCmdr._ensure_hms_executable(prj, search_paths=[installs], include_defaults=False)
    assert prj.hms_exe_path is None


def test_compute_setup_refuses_an_older_patch(tmp_path):
    base = _layout(tmp_path, ["4.4"])
    prj = _project(tmp_path, "4.4.1")
    with pytest.raises(RuntimeError, match="4.4.1"):
        HmsCmdr._ensure_hms_executable(prj, search_paths=[base], include_defaults=False)


def test_compute_setup_accepts_a_suffixed_project_version(tmp_path):
    base = _layout(tmp_path, ["4.10", "4.13"])
    prj = _project(tmp_path, "4.13-beta")
    exe = HmsCmdr._ensure_hms_executable(prj, search_paths=[base], include_defaults=False)
    assert exe.name == "4.13"


def test_compute_setup_names_an_unparseable_version(tmp_path):
    base = _layout(tmp_path, ["4.13"])
    prj = _project(tmp_path, "custom build")
    with pytest.raises(RuntimeError, match="not a version format"):
        HmsCmdr._ensure_hms_executable(prj, search_paths=[base], include_defaults=False)


def test_explicit_executable_is_kept_with_a_warning_for_an_older_patch(tmp_path, caplog):
    base = _layout(tmp_path, ["4.4", "4.13"])
    prj = _project(tmp_path, "4.4.1")
    prj.hms_exe_path = base / "4.4"
    logger = logging.getLogger("hms_commander.HmsCmdr")
    logger.addHandler(caplog.handler)
    try:
        with caplog.at_level(logging.WARNING, logger="hms_commander.HmsCmdr"):
            exe = HmsCmdr._ensure_hms_executable(prj, search_paths=[base], include_defaults=False)
    finally:
        logger.removeHandler(caplog.handler)
    assert exe == base / "4.4"
    assert "older than the project's version 4.4.1" in caplog.text


# ---------------------------------------------------------------------------
# Real HEC-HMS
# ---------------------------------------------------------------------------

def _installed(version):
    """The HEC-HMS executable of ``version``, or None where it is not installed (CI)."""
    if version not in HmsExamples.detect_installed_versions():
        return None
    return HmsExamples.get_hms_exe(version)


def _fresh(tmp_path, project, name, stale):
    folder = HmsExamples.extract_project(project, version="4.13", output_path=tmp_path / name)
    for f in stale:
        (folder / f).unlink(missing_ok=True)
    return folder


@pytest.mark.requires_hms
@pytest.mark.parametrize("filename, last_block", [
    ("Tenk_1.basin", "Computation Point:"),
    ("tenk.grid", "Grid:"),
    ("tenk.pdata", "Table:"),
])
def test_tenk_loses_only_the_last_complete_block(tmp_path, monkeypatch, filename, last_block):
    if _installed("4.13") is None:
        pytest.skip("HEC-HMS 4.13 sample needed")
    folder = _fresh(tmp_path, "tenk", "prefix", [])
    prj = HmsPrj().initialize(folder, hms_exe_path=_installed("4.13"))

    def truncate(folder, names):
        path = folder / filename
        prefix, marker, _ = path.read_bytes().rpartition(b"\n" + last_block.encode())
        assert marker and prefix.rstrip().endswith((b"End:", b"End Computation Point:"))
        path.write_bytes(prefix)

    _fake_hms(monkeypatch, {TENK: TENK_FINISHED}, truncate)
    assert HmsCmdr.compute_run(TENK, hms_object=prj) is False


@pytest.mark.requires_hms
@pytest.mark.local_hms
@pytest.mark.slow
def test_tenk_computes_with_its_declared_version(tmp_path):
    if _installed("4.13") is None:
        pytest.skip("HEC-HMS 4.13 not installed")
    folder = _fresh(tmp_path, "tenk", "own", ["Jan_96_storm.dss", "Jan_96_storm.log"])
    prj = HmsPrj().initialize(folder)  # no hms_exe_path: chosen from Version: 4.13
    assert prj.hms_version == "4.13"
    assert HmsCmdr.compute_run(TENK, hms_object=prj, timeout=900) is True
    assert Path(prj.hms_exe_path).name == "4.13"
    assert "NOTE 15302" in (folder / "Jan_96_storm.log").read_text()


@pytest.mark.requires_hms
@pytest.mark.local_hms
@pytest.mark.slow
def test_tenk_on_hms_410_is_reported_as_failed(tmp_path):
    if _installed("4.13") is None or _installed("4.10") is None:
        pytest.skip("HEC-HMS 4.13 sample and HEC-HMS 4.10 both needed")
    folder = _fresh(tmp_path, "tenk", "mismatch", ["Jan_96_storm.dss", "Jan_96_storm.log"])
    prj = HmsPrj().initialize(folder, hms_exe_path=_installed("4.10"))
    assert HmsCmdr.compute_run(TENK, hms_object=prj, timeout=900) is False
    assert "WARNING 15303" in (folder / "Jan_96_storm.log").read_text()


@pytest.mark.requires_hms
@pytest.mark.local_hms
@pytest.mark.slow
def test_tenk_recompute_over_shipped_results_is_verified(tmp_path):
    """The shipped finished log and DSS are replaced by this run's."""
    if _installed("4.13") is None:
        pytest.skip("HEC-HMS 4.13 not installed")
    folder = _fresh(tmp_path, "tenk", "shipped", [])
    assert (folder / "Jan_96_storm.log").exists()
    prj = HmsPrj().initialize(folder)
    assert HmsCmdr.compute_run(TENK, hms_object=prj, timeout=900) is True


@pytest.mark.requires_hms
@pytest.mark.local_hms
@pytest.mark.slow
def test_castro_batch_with_separate_and_shared_logs(tmp_path):
    if _installed("4.13") is None:
        pytest.skip("HEC-HMS 4.13 not installed")
    stale = ["Current.dss", "Future.dss", "Current.log", "Future.log"]

    separate = _fresh(tmp_path, "castro", "separate", stale)
    prj = HmsPrj().initialize(separate)
    assert HmsCmdr.compute_batch(["Current", "Future"], hms_object=prj) == {
        "Current": True, "Future": True,
    }

    shared = _fresh(tmp_path, "castro", "shared", stale)
    run_file = shared / "castro.run"
    run_file.write_text(re.sub(r"Log File: .*", "Log File: shared.log", run_file.read_text()))
    prj = HmsPrj().initialize(shared)
    # HEC-HMS rewrites a shared log for each run, so compute_batch runs each
    # run in its own session and verifies it before the next.
    assert HmsCmdr.compute_batch(["Current", "Future"], hms_object=prj) == {
        "Current": True, "Future": True,
    }
    assert "Future" in (shared / "shared.log").read_text()


@pytest.mark.requires_hms
@pytest.mark.local_hms
@pytest.mark.slow
def test_castro_batch_with_a_shared_log_reports_an_aborted_run(tmp_path):
    """A negative subbasin area in Future's basin model makes HEC-HMS abort Future."""
    if _installed("4.13") is None:
        pytest.skip("HEC-HMS 4.13 not installed")
    stale = ["Current.dss", "Future.dss", "Current.log", "Future.log"]
    shared = _fresh(tmp_path, "castro", "shared_abort", stale)
    run_file = shared / "castro.run"
    run_file.write_text(re.sub(r"Log File: .*", "Log File: shared.log", run_file.read_text()))
    basin = shared / "Castro_2.basin"  # Basin: Castro 2, used only by Future
    text, n = re.subn(r"(\n\s+Area:\s*)[0-9.]+", r"\g<1>-1.0", basin.read_text(), count=1)
    assert n == 1
    basin.write_text(text)
    prj = HmsPrj().initialize(shared)
    assert HmsCmdr.compute_batch(["Current", "Future"], hms_object=prj) == {
        "Current": True, "Future": False,
    }
    log = (shared / "shared.log").read_text()
    assert 'WARNING 15303:  Aborted run "Future"' in log and "ERROR 42282" in log

@pytest.mark.parametrize("requested,drop_registry,ok", [
    (False, True, True), (True, True, False), (False, False, False),
])
def test_stale_run_cleanup_requires_lost_registry_target(tmp_path, monkeypatch, requested, drop_registry, ok):
    from hms_commander import _model_integrity as guard

    monkeypatch.setattr(guard, "_SETTLE_SECONDS", 0)
    folder = _batch_project(tmp_path, shared=False).project_folder
    model = guard._ModelFiles()
    model.capture(folder, ["1% A120D Split"] if requested else [TENK])
    if drop_registry:
        hms = folder / "A1000000.hms"
        hms.write_text(re.sub(r"(?ms)^Basin: 1PCT_A120D_Split\n.*?^End:", "", hms.read_text()))
    runs = folder / "A1000000.run"
    runs.write_text(re.sub(r"(?ms)^Run: 1% A120D Split\n.*?^End:", "", runs.read_text()))
    assert model.verify() is ok


def test_clone_preserves_manager_and_outer_terminators(tmp_path):
    from hms_commander import HmsRun
    from hms_commander._model_integrity import _sections

    prj = _batch_project(tmp_path, shared=False)
    runs = prj.project_folder / "A1000000.run"
    before = _sections(runs.read_text())
    assert HmsRun.clone_run("1%(100YR)RUN", "Copy", output_dss="Copy.dss", hms_object=prj)
    before["run", "copy"] += 1
    assert _sections(runs.read_text()) == before


@pytest.mark.parametrize("old_version,linked,ok", [
    ("2.2.1", False, True), ("2.2.1", True, False), ("4.11", False, False),
])
def test_legacy_met_conversion_keeps_linked_subbasins(tmp_path, monkeypatch, old_version, linked, ok):
    from hms_commander import _model_integrity as guard

    monkeypatch.setattr(guard, "_SETTLE_SECONDS", 0)
    folder = _batch_project(tmp_path, shared=False).project_folder
    met = folder / "1__24HR.met"
    # Legacy M3 frequency storm headers, reduced to the affected sections.
    met.write_text(f"Precip: 1%_24HR\n     Version: {old_version}\nEnd:\n"
                   "Method Parameters: Frequency Based Hypothetical\nEnd:\nSubbasin: S1\nEnd:\n")
    model = guard._ModelFiles()
    model.capture(folder, [TENK])
    link = "     Use Basin Model: A100_1PCT\n" if linked else ""
    met.write_text(f"Meteorology: 1%_24HR\n     Version: 4.11\n{link}End:\n"
                   "Precip Method Parameters: Frequency Based Hypothetical\nEnd:\n")
    assert model.verify() is ok


def test_transient_rewrite_does_not_hide_permanent_damage(tmp_path, monkeypatch):
    from hms_commander import _model_integrity as guard

    folder = _batch_project(tmp_path, shared=False).project_folder
    target = folder / "A100_1PCT.basin"
    original = target.read_bytes()
    model = guard._ModelFiles()
    monkeypatch.setattr(guard.time, "sleep", lambda _: target.write_bytes(original))
    target.write_bytes(b"")
    model.capture(folder, [TENK])
    assert target in model.before
    target.write_bytes(b"")
    assert model.verify()
    monkeypatch.setattr(guard, "_SETTLE_SECONDS", 0)
    target.write_bytes(b"")
    assert not model.verify()


@pytest.mark.parametrize("version,keep_snow,ok", [("4.9", True, True), ("4.9", False, False), ("4.10", False, True)])
def test_weather_section_migrations(tmp_path, monkeypatch, version, keep_snow, ok):
    from hms_commander import _model_integrity as guard

    monkeypatch.setattr(guard, "_SETTLE_SECONDS", 0)
    folder = _batch_project(tmp_path, shared=False).project_folder
    met = folder / "1__24HR.met"
    snow = "Snow Method Parameters: Gridded Temperature Index\nEnd:\n"
    original = ("Meteorology: Storm\n     Version: 4.8\nEnd:\n"
                "Short-Wave Radiation Method Parameters: Gridded Shortwave\nEnd:\n"
                "Long-Wave Radiation Method Parameters: Gridded Longwave\nEnd:\n")
    met.write_text(original + snow)
    model = guard._ModelFiles()
    model.capture(folder, [TENK])
    met.write_text(original.replace("4.8", version).replace("-Wave", "wave") + (snow if keep_snow else ""))
    assert model.verify() is ok


@pytest.mark.parametrize("version,ok", [("3.3", False), ("3.4", True), ("3.5", True)])
def test_legacy_settings_removal(tmp_path, monkeypatch, version, ok):
    from hms_commander import _model_integrity as guard

    monkeypatch.setattr(guard, "_SETTLE_SECONDS", 0)
    project = tmp_path / "A1000000.hms"
    text = (PROJECT_33 / project.name).read_text()
    project.write_text(text)
    model = guard._ModelFiles()
    model.capture(tmp_path, [])
    project.write_text(re.sub(r"(?ms)^ProjectSettings:.*?^End:", "", text.replace("Version: 3.3", f"Version: {version}")))
    assert model.verify() is ok


def test_storm_method_rename_preserves_section_count(tmp_path, monkeypatch):
    from hms_commander import _model_integrity as guard

    monkeypatch.setattr(guard, "_SETTLE_SECONDS", 0)
    folder = _batch_project(tmp_path, shared=False).project_folder
    met = folder / "1__24HR.met"
    header = "Meteorology: Storm\n     Version: 4.2\nEnd:\n"
    met.write_text(header + "Precip Method Parameters: SCS Storm\nEnd:\n")
    model = guard._ModelFiles()
    model.capture(folder, [TENK])
    header = header.replace("4.2", "4.13")
    met.write_text(header + "Precip Method Parameters: Hypothetical Storm\nEnd:\n")
    assert model.verify()
    met.write_text(header)
    assert not model.verify()


def test_renamed_project_keeps_original_paired_data(tmp_path, monkeypatch):
    from hms_commander import _model_integrity as guard

    monkeypatch.setattr(guard, "_SETTLE_SECONDS", 0)
    shutil.copyfile(PROJECT_33 / "A1000000.hms", tmp_path / "renamed.hms")
    data = tmp_path / "A1000000.pdata"
    shutil.copyfile(PROJECT_33 / data.name, data)
    model = guard._ModelFiles()
    model.capture(tmp_path, [])
    data.write_bytes(b"")
    assert not model.verify()


def test_rewriting_basin_is_not_a_stale_reference(tmp_path, monkeypatch):
    from hms_commander import _model_integrity as guard

    folder = _batch_project(tmp_path, shared=False).project_folder
    basin = folder / "A100_1PCT.basin"
    original = basin.read_bytes()
    basin.write_bytes(b"")
    monkeypatch.setattr(guard.time, "sleep", lambda _: basin.write_bytes(original))
    model = guard._ModelFiles()
    model.capture(folder, [TENK])
    registry = folder / "A1000000.hms"
    assert ("basin", "a100_1pct") in model.before[registry]


def test_incomplete_requested_met_blocks_compute(tmp_path, monkeypatch):
    from hms_commander import _model_integrity as guard

    monkeypatch.setattr(guard, "_SETTLE_SECONDS", 0)
    prj = _batch_project(tmp_path, shared=False)
    met = prj.project_folder / "1__24HR.met"
    met.write_bytes(met.read_bytes().rstrip()[:-1])
    sessions = _fake_hms(monkeypatch, {})
    assert not HmsCmdr.compute_run("1%(100YR)RUN", hms_object=prj)
    assert sessions == []


@pytest.mark.parametrize("prune", [False, True])
def test_met_cleanup_requires_removal_of_stale_links(tmp_path, monkeypatch, prune):
    from hms_commander import _model_integrity as guard

    monkeypatch.setattr(guard, "_SETTLE_SECONDS", 0)
    prj = _batch_project(tmp_path, shared=False)
    folder = prj.project_folder
    model = guard._ModelFiles()
    model.capture(folder, ["1%(100YR)RUN"])
    met = folder / "1__24HR.met"
    text = met.read_text().partition("Subbasin: A120D2")[0]
    if prune:
        registry = folder / "A1000000.hms"
        registry.write_text(re.sub(r"(?ms)^Basin: (?!A100_1PCT\n).*?^End:", "", registry.read_text()))
        text = re.sub(r"(?m)^ +Use Basin Model: (?!A100_1PCT$).*", "", text)
    met.write_text(text)
    assert model.verify() is prune


@pytest.mark.parametrize("requested", [False, True])
@pytest.mark.parametrize("kind", ["Basin", "Precip", "Control"])
@pytest.mark.parametrize("version,prunes", [((4, 0), False), ((4, 1), True), ((4, 10), True),
                                             ((4, 11), False), ((4, 13), False), ((), False)])
def test_only_unrequested_orphan_run_can_disappear(tmp_path, monkeypatch, requested, kind, version, prunes):
    from hms_commander import _model_integrity as guard

    monkeypatch.setattr(guard, "_SETTLE_SECONDS", 0)
    folder = _batch_project(tmp_path, shared=False).project_folder
    path = folder / "A1000000.run"
    original = path.read_text()
    path.write_text(original + f"\nRun: Old plan\n     {kind}: Retired_component\nEnd:\n")
    model = guard._ModelFiles()
    model.capture(folder, ["Old plan"] if requested else [TENK], engine_version=version)
    path.write_text(original)
    assert model.verify() is (prunes and not requested)

@pytest.mark.parametrize("label", ["Meteorology", "Precipitation", "Met", "Precip"])
def test_requested_weather_alias_blocks_empty_input(tmp_path, monkeypatch, label):
    from hms_commander import _model_integrity as guard

    monkeypatch.setattr(guard, "_SETTLE_SECONDS", 0)
    prj = _batch_project(tmp_path, shared=False)
    runs = prj.project_folder / "A1000000.run"
    runs.write_text(runs.read_text().replace("Precip:", f"{label}:"))
    (prj.project_folder / "1__24HR.met").write_bytes(b"")
    sessions = _fake_hms(monkeypatch, {})
    assert not HmsCmdr.compute_run("1%(100YR)RUN", hms_object=prj)
    assert sessions == []


@pytest.mark.parametrize("label,filename", [
    ("Basin", "A100_1PCT.basin"), ("Met", "1__24HR.met"), ("Control", "Control_5.control"),
])
def test_flat_registration_blocks_empty_requested_file(tmp_path, monkeypatch, label, filename):
    from hms_commander import _model_integrity as guard

    monkeypatch.setattr(guard, "_SETTLE_SECONDS", 0)
    prj = _batch_project(tmp_path, shared=False)
    prj.project_file.write_text(f"Project: A1000000\n     {label} File: {filename}\nEnd:\n")
    (prj.project_folder / filename).write_bytes(b"")
    sessions = _fake_hms(monkeypatch, {})
    assert not HmsCmdr.compute_run("1%(100YR)RUN", hms_object=prj)
    assert sessions == []


def test_clone_first_run_with_bom(tmp_path):
    from hms_commander import HmsRun

    prj = _batch_project(tmp_path, shared=False)
    runs = prj.project_folder / "A1000000.run"
    bom = b"\xef\xbb\xbf"
    runs.write_bytes(bom + runs.read_bytes())
    assert HmsRun.clone_run("1%(100YR)RUN", "Copy", output_dss="Copy.dss", hms_object=prj)
    data = runs.read_bytes()
    assert data.startswith(bom) and data.count(bom) == 1
    assert b"Run: Copy" in data and data.rstrip().endswith(b"\nEnd:")


@pytest.mark.parametrize("label", ["Meteorology", "Precipitation", "Met"])
def test_unrequested_weather_alias_follows_stale_registry_cleanup(tmp_path, monkeypatch, label):
    from hms_commander import _model_integrity as guard

    monkeypatch.setattr(guard, "_SETTLE_SECONDS", 0)
    folder = _batch_project(tmp_path, shared=False).project_folder
    registry = folder / "A1000000.hms"
    runs = folder / "A1000000.run"
    original = runs.read_text()
    runs.write_text(original + f"\nRun: Old storm\n     {label}: 10%_24HR\nEnd:\n")
    model = guard._ModelFiles()
    model.capture(folder, [TENK])
    registry.write_text(re.sub(r"(?ms)^Precipitation: 10%_24HR\n.*?^End:", "", registry.read_text()))
    runs.write_text(original)
    assert model.verify()


@pytest.mark.parametrize("damage", [False, True])
def test_legacy_clone_keeps_other_run_checks(tmp_path, monkeypatch, damage):
    from hms_commander import _model_integrity as guard

    monkeypatch.setattr(guard, "_SETTLE_SECONDS", 0)
    prj = _batch_project(tmp_path, shared=False)
    path = prj.project_folder / "tenk.run"
    original = path.read_text()
    # Earlier clone_run stopped at the results manager's nested terminator.
    clone = original.replace("Run: " + TENK, "Run: Copy").rstrip().removesuffix("End:")
    assert clone.rstrip().endswith("Time Series Results Manager End:")
    path.write_text(original + "\n" + clone)

    def finish(folder, names):
        if damage:
            path.write_text(clone)

    sessions = _fake_hms(monkeypatch, {TENK: TENK_FINISHED}, finish)
    assert HmsCmdr.compute_run(TENK, hms_object=prj) is (not damage)
    assert sessions == [[TENK]]


def test_newly_missing_run_terminator_fails(tmp_path, monkeypatch):
    from hms_commander import _model_integrity as guard

    monkeypatch.setattr(guard, "_SETTLE_SECONDS", 0)
    folder = _batch_project(tmp_path, shared=False).project_folder
    model = guard._ModelFiles()
    model.capture(folder, [TENK])
    path = folder / "tenk.run"
    path.write_text(path.read_text().rstrip().removesuffix("End:"))
    assert not model.verify()


def test_shared_batch_allows_met_cleanup_after_registry_pruning(tmp_path, monkeypatch):
    from hms_commander import _model_integrity as guard

    monkeypatch.setattr(guard, "_SETTLE_SECONDS", 0)
    prj = _batch_project(tmp_path, shared=True)

    def cleanup(folder, names):
        if names == [TENK]:
            registry = folder / "A1000000.hms"
            registry.write_text(re.sub(r"(?ms)^Basin: (?!A100_1PCT\n).*?^End:", "", registry.read_text()))
        else:
            met = folder / "1__24HR.met"
            text = met.read_text().partition("Subbasin: A120D2")[0]
            met.write_text(re.sub(r"(?m)^ +Use Basin Model: (?!A100_1PCT$).*", "", text))

    sessions = _fake_hms(monkeypatch, {TENK: TENK_FINISHED, FUTURE: CASTRO_FUTURE_FINISHED}, cleanup)
    assert HmsCmdr.compute_batch([TENK, FUTURE], hms_object=prj) == {TENK: True, FUTURE: True}
    assert sessions == [[TENK], [FUTURE]]


@pytest.mark.parametrize("closed", [True, False])
def test_old_clone_before_another_run_blocks_compute_and_clone(tmp_path, monkeypatch, closed):
    from hms_commander import HmsRun, _model_integrity as guard

    monkeypatch.setattr(guard, "_SETTLE_SECONDS", 0)
    prj = _batch_project(tmp_path, shared=False)
    path = prj.project_folder / "tenk.run"
    original = path.read_text()
    clone = original.replace("Run: " + TENK, "Run: Copy").rstrip().removesuffix("End:")
    path.write_text(original + "\n" + clone + "\n" + clone.replace("Run: Copy", "Run: Later")
                    + ("End:\n" if closed else ""))
    before = path.read_bytes()
    sessions = _fake_hms(monkeypatch, {TENK: TENK_FINISHED})
    assert not HmsCmdr.compute_run(TENK, hms_object=prj)
    assert not sessions
    with pytest.raises(ValueError, match="Incomplete run file"):
        HmsRun.clone_run(TENK, "New", hms_object=prj)
    assert path.read_bytes() == before


@pytest.mark.parametrize("source", [TENK, "Copy"])
def test_clone_closes_final_legacy_run_before_appending(tmp_path, source):
    from hms_commander import HmsRun, _model_integrity as guard

    prj = _batch_project(tmp_path, shared=False)
    path = prj.project_folder / "tenk.run"
    original = path.read_text()
    clone = original.replace("Run: " + TENK, "Run: Copy").rstrip().removesuffix("End:")
    path.write_text(original + "\n" + clone)
    prj = HmsPrj().initialize(prj.project_folder, hms_exe_path=prj.hms_exe_path)
    assert HmsRun.clone_run(source, "New", output_dss="New.dss", hms_object=prj)
    assert guard._sections(path.read_text()) == {("run", name.casefold()): 1 for name in (TENK, "Copy", "New")}


@pytest.mark.parametrize("missing", [("Log",), ("DSS",), ("Log", "DSS")])
def test_clone_adds_missing_outputs_only_at_outer_end(tmp_path, missing):
    from hms_commander import HmsRun, _model_integrity as guard

    prj = _batch_project(tmp_path, shared=False)
    path = prj.project_folder / "tenk.run"
    original = path.read_text()
    for field in missing:
        original = re.sub(rf"(?m)^[ \t]+{field} File:.*\n", "", original)
    path.write_text(original)
    assert HmsRun.clone_run(TENK, "Copy", output_dss="Copy.dss", hms_object=prj)
    text = path.read_text()
    assert guard._sections(text) == {("run", TENK.casefold()): 1, ("run", "copy"): 1}
    clone = text.split("Run: Copy\n")[1]
    assert clone.count("Time Series Results Manager End:") == 1
    assert clone.count("Log File: Copy.log") == clone.count("DSS File: Copy.dss") == 1


def test_clone_rejects_unbalanced_result_before_writing(tmp_path):
    from hms_commander import HmsRun

    prj = _batch_project(tmp_path, shared=False)
    path = prj.project_folder / "tenk.run"
    before = path.read_bytes()
    with pytest.raises(ValueError, match="Invalid cloned run structure"):
        HmsRun.clone_run(TENK, "Copy", description="broken\nEnd:\nRun: Unexpected", hms_object=prj)
    assert path.read_bytes() == before
