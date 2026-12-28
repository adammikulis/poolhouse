"""Tests on other devices, below the node: the executor a node starts, the per-device record and the report.

The executor runs as the node runs it (a child process given one folder) over a real git tree whose
`scripts/test` is a stub, so unpack, the scratch checkout, the runner process and the junit are real.
Hostile folders are the ones a sender could cause: the node checks the digest, the executor checks the rest.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import subprocess
import sys
import sysconfig
import tarfile
import time
import venv
from pathlib import Path

import pytest
from testfarm_tree import MARKERS, make_tree
from testkit import on_device

from poolhouse import features, node_health, node_supervise
from poolhouse.fleet import (
    shard_box,
    shard_exec,
    shard_result,
    shard_run,
    shard_runner,
    shard_spec,
    shard_split,
    shard_tree,
)
from poolhouse.testfarm import consent, devices, ledger, report
from poolhouse.testfarm.client import ShardError

ROOT = Path(__file__).resolve().parents[1]
ID = "ab" * 16


def run_executor(folder: Path, env: dict | None = None) -> tuple[int, dict]:
    """Start the executor on ``folder`` the way the node does; its exit status and ``result.json``."""
    code = ("import sys; sys.path.insert(0, sys.argv[1]); "
            "from poolhouse.fleet.shard_exec import run; raise SystemExit(run(sys.argv[2]))")
    base = {k: v for k, v in os.environ.items() if k not in MARKERS and k != "PYTHONPATH"}
    # The node holds the control pipe open until the executor ends, and the end of that pipe cancels the run: so does this.
    with subprocess.Popen([sys.executable, "-E", "-c", code, str(ROOT / "src"), str(folder)], env={**base, **(env or {})}, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as process:
        returncode = process.wait(timeout=120)
    result = folder / "result.json"
    return returncode, json.loads(result.read_text()) if result.is_file() else {}


def job(tmp_path: Path, tier: str = "all", files: list[str] | None = None, tree: bytes | None = None, **header) -> Path:
    """A job folder the way the node leaves it: ``spec.json`` and ``tree.tgz``."""
    folder = tmp_path / "job"
    folder.mkdir()
    if tree is None:
        tree, _ = shard_tree.pack(make_tree(tmp_path / "src", tmp_path / "pids"))
    spec = {"id": ID, "tree_sha256": hashlib.sha256(tree).hexdigest(), "tier": tier, "files": files or [], "timeout_s": 120, **header}
    (folder / "spec.json").write_text(json.dumps(spec))
    (folder / "tree.tgz").write_bytes(tree)
    return folder


def archive(members: list[tuple[str, bytes, bytes]]) -> bytes:
    """A gzip tar of ``(name, type, content)`` members; type is ``0`` file, ``2`` symlink, ``5`` directory."""
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as tar:
        for name, kind, content in members:
            info = tarfile.TarInfo(name)
            info.type = kind
            info.size = len(content) if kind == tarfile.REGTYPE else 0
            info.linkname = "/etc/passwd" if kind == tarfile.SYMTYPE else ""
            tar.addfile(info, io.BytesIO(content) if kind == tarfile.REGTYPE else None)
    return out.getvalue()


# -- the executor -------------------------------------------------------------

def test_a_job_runs_the_named_files_and_the_result_says_where_and_how_it_went(tmp_path):
    code, result = run_executor(job(tmp_path, files=["tests/test_a.py", "tests/test_b.py"]))
    assert code == 0 and result["state"] == "done" and result["exit"] == 0
    assert result["files"]["tests/test_a.py"]["passed"] == 1 and result["files"]["tests/test_b.py"]["passed"] == 1
    assert result["platform"]["system"] == sys.platform and result["platform"]["python"].startswith("3.")
    assert "stub ran all ['tests/test_a.py', 'tests/test_b.py']" in result["output_tail"]
    assert report.summary(result).startswith("2 passed")


def test_a_failing_file_is_named_with_its_message_and_the_exit_is_the_runners(tmp_path):
    code, result = run_executor(job(tmp_path, files=["tests/test_a.py", "tests/test_fail.py"]))
    assert code == 1 and result["exit"] == 1 and result["state"] == "failed"
    assert [f["nodeid"] for f in result["failures"]] == ["tests/test_fail.py::test_fail::test_one"]
    assert "boom: expected 1" in result["failures"][0]["message"]
    assert not ledger.clean(result["files"]["tests/test_fail.py"]) and ledger.clean(result["files"]["tests/test_a.py"])


def test_a_whole_tier_with_no_file_list_counts_by_the_files_the_junit_names(tmp_path):
    code, result = run_executor(job(tmp_path, tier="full"))
    assert code == 0 and sorted(result["files"]) == ["tests/test_a.py", "tests/test_b.py"]


def test_the_gate_runs_with_no_files_and_reports_its_own_words(tmp_path):
    code, result = run_executor(job(tmp_path, tier="gate"))
    assert code == 0 and "gate: every structural check passed" in result["output_tail"]


def test_no_agent_marker_and_no_credential_reaches_the_runner(tmp_path):
    leaked = dict.fromkeys(MARKERS, "1") | {"POOLHOUSE_SHARD_TOKEN": "secret", "OPENAI_API_KEY": "sk-x"}
    code, result = run_executor(job(tmp_path, files=["tests/test_a.py"]), env=leaked)
    assert code == 0 and result["failures"] == [], result["failures"]


@pytest.mark.parametrize(("what", "make"), [
    ("an extra field", lambda t: {"argv": ["rm", "-rf", "/"]}),
    ("a tier that is an option", lambda t: {"tier": "--help"}),
    ("a file outside tests", lambda t: {"files": ["scripts/test"]}),
    ("a parent path", lambda t: {"files": ["tests/../scripts/test.py"]}),
    ("a node id", lambda t: {"files": ["tests/test_a.py::test_one"]}),
    ("an option as a file", lambda t: {"files": ["--rootdir=/"]}),
    ("a file the tree lacks", lambda t: {"files": ["tests/test_missing.py"]}),
    ("the gate with files", lambda t: {"tier": "gate", "files": ["tests/test_a.py"]}),
    ("a long time limit", lambda t: {"timeout_s": 99999}),
    ("a digest that does not match", lambda t: {"tree_sha256": "0" * 64}),
])
def test_a_job_that_breaks_a_rule_is_refused_and_nothing_runs(tmp_path, what, make):
    folder = job(tmp_path)
    spec = json.loads((folder / "spec.json").read_text())
    (folder / "spec.json").write_text(json.dumps({**spec, **make(tmp_path)}))
    code, result = run_executor(folder)
    assert code == shard_exec.REFUSED and result["state"] == "failed", what
    assert "stub ran" not in result["output_tail"] and result["output_tail"], what


@pytest.mark.parametrize(("what", "members"), [
    ("a parent path", [("tests/../../escape.py", tarfile.REGTYPE, b"x = 1\n")]),
    ("an absolute path", [("/tmp/escape.py", tarfile.REGTYPE, b"x = 1\n")]),
    ("a symlink", [("tests/link.py", tarfile.SYMTYPE, b"")]),
    ("a directory entry", [("tests/", tarfile.DIRTYPE, b"")]),
    ("a hidden path", [(".git/config", tarfile.REGTYPE, b"[core]\n")]),
    ("a backslash path", [("tests\\evil.py", tarfile.REGTYPE, b"x = 1\n")]),
    ("a drive path", [("C:/evil.py", tarfile.REGTYPE, b"x = 1\n")]),
])
def test_a_tree_with_anything_but_plain_shipped_files_is_refused(tmp_path, what, members):
    sentinel = tmp_path.parent / "escape.py"
    folder = job(tmp_path, files=[], tree=archive([("tests/test_a.py", tarfile.REGTYPE, b"x\n"), *members]))
    code, result = run_executor(folder)
    assert code == shard_exec.REFUSED and "stub ran" not in result["output_tail"], what
    assert not sentinel.exists() and not Path("/tmp/escape.py").exists(), what


def test_an_archive_that_inflates_past_the_limit_is_refused_before_it_is_read(tmp_path):
    bomb = archive([("tests/test_a.py", tarfile.REGTYPE, b"\0" * (300 << 20))])
    assert len(bomb) < 1 << 20
    code, result = run_executor(job(tmp_path, tree=bomb))
    assert code == shard_exec.REFUSED and "inflates" in result["output_tail"]


def test_the_time_limit_cancels_the_run(tmp_path):
    began = time.monotonic()
    code, result = run_executor(job(tmp_path, files=["tests/test_hang.py"], timeout_s=1))
    assert code == 124 and result["exit"] == 124 and time.monotonic() - began < 60


def test_a_tree_that_git_refuses_ends_the_executor_with_its_result_and_no_file_naming_a_run(tmp_path):
    src = make_tree(tmp_path / "src", tmp_path / "pids")
    (src / "tests" / "git~1").mkdir()
    (src / "tests" / "git~1" / "x.py").write_text("")
    data, _ = shard_tree.pack(src)
    folder = job(tmp_path, tree=data)
    code, result = run_executor(folder)
    assert result.get("state") == "failed" and result.get("exit") == 70, (code, result)
    assert not (folder / "run.group").exists(), "the file that says a run is starting was left behind: the node can then not call the shard gone"


def test_split_balances_by_duration_and_keeps_mac_files_here(tmp_path):
    history = {"tests/a.py": 100.0, "tests/b.py": 50.0, "tests/c.py": 50.0, "tests/d.py": 1.0}
    targets = [shard_split.Target("local", 4), shard_split.Target("far", 4, 3.0)]
    plan = shard_split.split(list(history), targets, history, stay={"tests/d.py"})
    assert "tests/d.py" in plan["local"] and plan["local"] != list(history)
    assert sorted(name for part in plan.values() for name in part) == sorted(history)
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "m.py").write_text("if sys.platform != 'darwin':\n    pass\n")
    (tmp_path / "tests" / "p.py").write_text("def test_x():\n    pass\n")
    assert shard_split.local_only(tmp_path, "tests/m.py") and not shard_split.local_only(tmp_path, "tests/p.py")


def test_split_weights_by_workers():
    history = {f"tests/{n}.py": 10.0 for n in "abcdefgh"}
    plan = shard_split.split(list(history), [shard_split.Target("local", 1), shard_split.Target("far", 3)], history)
    assert len(plan["far"]) > len(plan["local"])


def test_a_split_names_every_target_and_puts_every_file_in_exactly_one(tmp_path):
    """CI's shards are this split over equal targets: a shard that gets nothing is still a (empty) shard, and no file is dropped or doubled."""
    files = [f"tests/test_{c}.py" for c in "abc"]
    plan = shard_split.split(files, [shard_split.Target(str(i), 1) for i in range(5)], {"tests/test_a.py": 9.0})
    assert list(plan) == ["0", "1", "2", "3", "4"]
    assert sorted(name for part in plan.values() for name in part) == files
    assert [len(plan[str(i)]) for i in range(5)] == [1, 1, 1, 0, 0]


def test_the_durations_file_is_written_and_read_back_by_the_one_splitter(tmp_path):
    (tmp_path / "tests").mkdir()
    assert shard_split.load(tmp_path) == {}
    shard_split.write(tmp_path, {"tests/test_b.py": 2.04, "tests/test_a.py": 1.0})
    assert shard_split.load(tmp_path) == {"tests/test_a.py": 1.0, "tests/test_b.py": 2.0}


# -- the record and the report ------------------------------------------------

DEVICE = {"name": "win-box", "fingerprint": "a" * 64}
PLATFORM = {"system": "win32", "python": "3.13.5", "cpus": 8, "wsl": False}


def test_a_pass_belongs_to_one_device_one_platform_and_one_tier():
    base = ledger.key(DEVICE, PLATFORM, "all", "content")
    assert base == ledger.key(DEVICE, PLATFORM, "all", "content")
    other = {"name": "mac", "fingerprint": "b" * 64}
    assert len({base, ledger.key(other, PLATFORM, "all", "content"), ledger.key(DEVICE, {**PLATFORM, "system": "darwin"}, "all", "content"),
                ledger.key(DEVICE, {**PLATFORM, "wsl": True}, "all", "content"), ledger.key(DEVICE, {**PLATFORM, "python": "3.12.1"}, "all", "content"),
                ledger.key(DEVICE, PLATFORM, "full", "content"), ledger.key(DEVICE, PLATFORM, "all", "changed")}) == 7


def test_a_recorded_pass_is_found_for_that_device_only_and_a_timed_out_run_records_none(tmp_path):
    book = ledger.Ledger(tmp_path)
    good = {"exit": 0, "files": {"tests/test_a.py": {"passed": 2, "failed": 0, "error": 0}, "tests/test_b.py": {"passed": 0, "failed": 1, "error": 0}}}
    passes = book.passes_of(DEVICE, PLATFORM, "all", good, lambda f: f"content-of-{f}")
    assert list(passes.values()) == ["tests/test_a.py"], "only the file that ran clean"
    book.record(DEVICE, {"tier": "all", "exit": 0, "passed": 2, "failed": 0}, passes)
    (key,) = passes
    assert book.passed(DEVICE["fingerprint"], key)["file"] == "tests/test_a.py"
    assert book.passed("b" * 64, key) == {}, "another device does not have it"
    assert book.last(DEVICE["fingerprint"])["tier"] == "all"
    assert book.passes_of(DEVICE, PLATFORM, "all", {**good, "exit": 124}, lambda f: "x") == {}
    assert book.passes_of(DEVICE, PLATFORM, "all", good, lambda f: "") == {}, "a file that must always run is never kept"


def test_the_report_names_wsl_apart_from_windows_and_the_board_line_is_keyed_by_device():
    wsl = {**PLATFORM, "system": "linux", "wsl": True}
    assert report.where(wsl) == "linux (WSL), python 3.13.5, 8 cpus" and report.where(PLATFORM).startswith("win32,")
    result = {"exit": 1, "platform": wsl, "wall_s": 12.4, "cpu_s": 3.0, "output_tail": "", "files": {"tests/a.py": {"passed": 3, "failed": 1, "error": 0, "skipped": 2}},
              "failures": [{"nodeid": "tests/a.py::T::test_x", "state": "failed", "message": "assert 1 == 2\nmore"}]}
    lines = report.show(result, "ubuntu", ["tests/b.py"])
    assert lines[0] == "+ ran on ubuntu: linux (WSL), python 3.13.5, 8 cpus" and "reused: tests/b.py passed on ubuntu with this content" in lines
    assert "FAILED tests/a.py::T::test_x - assert 1 == 2" in lines and lines[-1].startswith("3 passed, 1 failed, 2 skipped in 12.4s (exit 1")
    line = report.board_line({"name": "ubuntu", "fingerprint": "c" * 64}, "all", 1, result, "d" * 40)
    assert "device=ubuntu" in line and f"fp={'c' * 16}" in line and "platform=linux-wsl" in line and "failed=1" in line


def test_the_device_table_says_why_a_device_takes_nothing():
    rows = [{"name": "mac", "caps": {"accepts": True, "platform": {**PLATFORM, "system": "darwin"}, "free": 1, "most_active": 2}, "last": {"exit": 0, "tier": "all", "passed": 4, "failed": 0, "at": 0}},
            {"name": "off-box", "caps": {"accepts": False, "reason": "test shards are off on this device"}, "last": {}}]
    text = "\n".join(devices.table(rows))
    assert "darwin, python 3.13.5" in text and "1/2" in text and "PASS all 4 passed" in text
    assert "off-box" in text and "test shards are off on this device" in text


def node_platform(wsl: bool = False) -> dict:
    """The platform a node answers shard_caps with: no python in it, which the answer holds beside it."""
    return {"system": "linux", "machine": "x86_64", "cpus": 16, "wsl": wsl}


def test_a_device_whose_shards_are_off_is_listed_with_the_fix_not_a_key_error():
    off = "test shards are off on this device; its person turns them on (python -m poolhouse.testfarm.consent on)"
    caps = {"accepts": False, "reason": off, "platform": node_platform(True), "python": None, "name": "wsl-box",
            "allowed": False, "fingerprint": "a" * 64, "active": 0, "most_active": 4, "free": 4}
    lines = devices.table([{"name": "wsl-box", "reach": "direct", "reach_hint": "", "caps": caps, "last": {}}])
    text = "\n".join(lines)
    assert "linux (WSL), 16 cpus" in text and "no " in lines[1] and off in text
    assert "python None" not in text and "python unknown" not in text


def test_a_device_that_takes_tests_shows_the_python_its_node_reports_beside_the_platform():
    caps = {"accepts": True, "reason": "", "platform": node_platform(), "python": "3.13.5", "free": 3, "most_active": 4}
    (_, row) = devices.table([{"name": "box", "reach": "direct", "caps": caps, "last": {}}])
    assert "linux, python 3.13.5, 16 cpus" in row and "3/4" in row


def test_the_device_table_says_how_each_device_is_reached_and_the_fix_when_it_is_not_directly():
    fix = "no member can dial it yet: have it dial a member, or give it an address"
    shut = {"accepts": False, "reason": "did not answer"}
    rows = [{"name": "mac", "reach": "direct", "reach_hint": "", "caps": shut, "last": {}},
            {"name": "wsl-box", "reach": "none", "reach_hint": fix, "caps": shut, "last": {}}]
    lines = devices.table(rows)
    assert "REACH" in lines[0] and "direct" in lines[1] and "none" in "".join(lines[3:])
    assert sum(fix in line for line in lines) == 1, "the fix is printed once, under the device it is for"


# -- the command line ---------------------------------------------------------

@pytest.mark.parametrize("rest", [["--rootdir=/"], ["-k", "x"], ["tests/test_a.py::test_one"], ["../tests/test_a.py"], ["scripts/test"],
                                  ["/etc/passwd"], ["tests/sub/test_a.py"], ["tests/.hidden.py"]])
def test_a_remote_run_takes_test_files_and_nothing_else(rest, capsys):
    args = argparse.Namespace(tier="all", on="somewhere", split=False, base="main", timeout=60.0)
    assert on_device.main(args, rest, ROOT, lambda tier, file: [], True) == 4
    assert "test files tests/NAME.py only" in capsys.readouterr().err


def test_the_gate_takes_no_files_and_a_job_command_does_not_run_elsewhere(capsys):
    args = argparse.Namespace(tier="gate", on="somewhere", split=False, base="main", timeout=60.0)
    assert on_device.main(args, ["tests/test_a.py"], ROOT, lambda tier, file: [], True) == 4
    assert "the gate takes no files" in capsys.readouterr().err
    args.tier = "submit"
    assert on_device.main(args, [], ROOT, lambda tier, file: [], True) == 4
    assert "does not run on another device" in capsys.readouterr().err


def test_the_tiers_a_node_accepts_are_the_ones_the_runner_has():
    assert set(shard_spec.TIERS) | {"quick"} == set(on_device.TIERS)
    with pytest.raises(shard_spec.Refused):
        shard_spec.check_header({"id": ID, "tree_sha256": "0" * 64, "tier": "heavy"})


def test_a_run_on_another_device_needs_no_feature_switched_on_here(tmp_path, monkeypatch, capsys):
    """Being in a secure pool is the whole switch: the run goes looking for its devices at once, on a machine where nobody turned anything on."""
    monkeypatch.setenv("POOLHOUSE_HOME", str(tmp_path))

    def looked_for_devices():
        raise ShardError("looked for the pool's devices")

    monkeypatch.setattr(on_device, "pool_devices", looked_for_devices)
    args = argparse.Namespace(tier="all", on="somewhere", split=False, base="main", timeout=60.0)
    assert on_device.main(args, ["tests/test_a.py"], ROOT, lambda tier, file: [], True) == on_device.NOT_RUN
    assert "looked for the pool's devices" in capsys.readouterr().err


def test_the_remote_tests_feature_is_gone_because_a_secure_pool_is_the_switch():
    assert "remote-tests" not in features.FEATURES and not hasattr(consent, "FEATURE")
    with pytest.raises(features.UnknownFeature):
        features.enabled("remote-tests")


@pytest.mark.parametrize("words", [[], ["allow"], ["deny"], ["gated"], ["allow", "mac"], ["on", "--from", "mac"], ["off", "--python", "/p"], ["on", "--repo", "/r"],
                                   ["on", "extra"], ["on", "off"], ["--python", "/p"], ["status", "mac"]])
def test_the_consent_command_line_refuses_what_it_cannot_read(words, capsys):
    assert consent.options(words) is None and consent.run(words) == 2
    assert "usage:" in capsys.readouterr().out


def test_the_consent_command_line_has_only_on_off_and_status():
    assert consent.options(["on"]) == {"action": "on", "json": ""}
    assert consent.options(["off"]) == {"action": "off", "json": ""}
    assert consent.options(["status", "--json"]) == {"action": "status", "json": "1"}
    assert not hasattr(consent, "fingerprints"), "no device is named: being a member of the pool is the rule"


class RecordingNode:
    """The session the consent command talks to: what it asked of `shard_consent`."""

    token = "t"

    def __init__(self):
        self.asked: list[dict] = []
        self.client = self

    def call(self, method, board, token, **params):
        self.asked.append({"method": method, **params})
        return {"mode": params.get("mode", "on"), "python": "/py", "source": "/source", "accepts": [], "by": "", "at_ms": 0}


@pytest.fixture
def asked(monkeypatch):
    node = RecordingNode()
    monkeypatch.setattr(consent.board_session, "device", lambda client=None: node)
    monkeypatch.setattr(node_health, "default_state", lambda: Path())
    monkeypatch.setattr(consent.person, "acting", lambda state: None)
    monkeypatch.setattr(consent.person_key, "provider", lambda state, acting=None: None)
    monkeypatch.setattr(consent, "Client", lambda state, person=None: None)
    monkeypatch.setattr(consent, "pool_devices", lambda: [{"name": "mac", "fingerprint": "a" * 64}])
    return node.asked


def test_each_word_is_one_call_to_the_node_and_none_names_an_interpreter(asked, capsys):
    for words in (["on"], ["off"], ["status"]):
        assert consent.run(words) == 0
    assert asked == [
        {"method": "shard_consent", "mode": "on"},
        {"method": "shard_consent", "mode": "off"},
        {"method": "shard_consent"},
    ], "no word of the command names an interpreter or a checkout: the node takes the ones that started it"
    assert "test shards: on" in capsys.readouterr().out


def test_what_a_person_reads_names_whether_it_is_on_and_whose_tests_are_taken():
    names = {"a" * 64: "Mac", "b" * 64: "Windows PC"}
    held = {"mode": "on", "python": "/py", "source": "/source", "accepts": ["a" * 64, "b" * 64]}
    assert consent.describe(held, names) == "test shards: on, takes tests from 2 device(s): Mac, Windows PC (python /py, code /source)"
    assert consent.describe({**held, "accepts": []}, names) == "test shards: on, takes tests from no device (python /py, code /source)"
    assert consent.describe({**held, "mode": "off", "accepts": []}, names) == "test shards: off here, takes tests from no device"


def test_the_node_is_started_with_the_interpreter_and_checkout_the_shards_run_on():
    words = node_supervise.shard_places()
    assert words[0] == "--shard-python" and words[1] == sys.executable
    assert words[2] == "--shard-source" and Path(words[3]) == ROOT / "src" and (Path(words[3]) / "poolhouse/fleet/shard_exec.py").is_file()


def regular(tmp_path, name="junit.xml", text="<testsuite/>"):
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


def test_a_file_a_run_wrote_is_read_only_as_one_plain_file(tmp_path):
    secret = regular(tmp_path, "secret.txt", "an ssh key")
    assert shard_result.read_regular(regular(tmp_path), 1 << 20) == b"<testsuite/>"
    assert shard_result.read_regular(tmp_path / "missing.xml", 1 << 20) is None
    assert shard_result.read_regular(regular(tmp_path, "big.xml", "x" * 100), 10) is None, "more than the most it may be"
    assert shard_result.read_regular(tmp_path, 1 << 20) is None, "a folder is no file"
    try:
        (tmp_path / "link.xml").symlink_to(secret)
    except OSError:
        pytest.skip("this account may not make a symbolic link")
    assert shard_result.read_regular(tmp_path / "link.xml", 1 << 20) is None, "a link to a file of this device's is never followed"
    result = shard_result.read_junit(tmp_path / "link.xml", ["tests/test_a.py"])
    assert result["failures"] == [] and result["tests"] == []


def test_a_second_name_for_a_file_of_this_device_is_not_read(tmp_path):
    secret = regular(tmp_path, "secret.txt", "an ssh key")
    try:
        os.link(secret, tmp_path / "hard.xml")
    except OSError:
        pytest.skip("this volume makes no hard link")
    assert shard_result.read_regular(tmp_path / "hard.xml", 1 << 20) is None, "a file with two names is another file's too"
    assert shard_result.read_regular(secret, 1 << 20) is None


@pytest.fixture(autouse=True)
def runner_is_there():
    """The environment received tests run in, already built in this test's state. Plumbing: nothing is downloaded, it is a virtual
    environment that reads this one's libraries."""
    built = shard_runner.folder()
    if shard_runner.ready():
        return
    venv.create(built, with_pip=False, symlinks=sys.platform != "win32")
    packages = built / ("Lib" if sys.platform == "win32" else f"lib/python{sys.version_info[0]}.{sys.version_info[1]}") / "site-packages"
    here = sysconfig.get_path("purelib")
    (packages / "here.pth").write_text(f"import site; site.addsitedir({here!r})\n")
    (built / shard_runner.READY).write_text("ready\n")


def test_unfenced_run_uses_private_home_and_drops_agent_sockets(tmp_path, monkeypatch):
    monkeypatch.setenv("SSH_AUTH_SOCK", "/host/agent")
    monkeypatch.setenv("APPDATA", "/host/appdata")
    env = shard_run.environment(tmp_path)
    assert env["HOME"] == env["USERPROFILE"] == env["APPDATA"] == str(tmp_path / "home")
    assert env["LOCALAPPDATA"] == env["XDG_CONFIG_HOME"] == str(tmp_path / "home")
    assert "SSH_AUTH_SOCK" not in env


def test_a_platform_without_a_fence_runs_a_member_test_in_a_scratch_checkout(tmp_path, monkeypatch):
    monkeypatch.setattr(shard_box, "_fence", lambda: None)
    monkeypatch.setattr(shard_box, "needs_fence", lambda: False)
    tree, digest = shard_tree.pack(make_tree(tmp_path / "src", tmp_path / "pids"))
    spec = {"id": ID, "tree_sha256": digest, "tier": "all", "files": [], "timeout_s": 60}
    folder = tmp_path / "job"
    folder.mkdir()
    result = shard_run.run_shard(spec, tree, folder, command=lambda tree_dir, tier, files, junit:
                                 [sys.executable, "-c", "print('member test ran')"])
    assert result["exit"] == 0
    assert "member test ran" in result["output_tail"]


def test_a_platform_that_fences_runs_nothing_where_the_fence_cannot_be_applied(tmp_path, monkeypatch):
    """A Mac that cannot apply the fence (no `sandbox-exec`, or no fence module) does not fall back to running the member's test as the user."""
    monkeypatch.setattr(shard_box, "_fence", lambda: None)
    monkeypatch.setattr(shard_box, "needs_fence", lambda: True)
    tree, digest = shard_tree.pack(make_tree(tmp_path / "src", tmp_path / "pids"))
    spec = {"id": ID, "tree_sha256": digest, "tier": "all", "files": [], "timeout_s": 60}
    folder = tmp_path / "job"
    folder.mkdir()
    ran = tmp_path / "ran"
    result = shard_run.run_shard(spec, tree, folder, command=lambda tree_dir, tier, files, junit:
                                 [sys.executable, "-c", f"open({str(ran)!r}, 'w').write('x')"])
    assert result["exit"] == 70 and result["state"] == "failed", result
    assert "only inside the fence" in result["output_tail"], result["output_tail"]
    assert not ran.exists(), "the test ran unfenced"


def test_the_scratch_checkout_is_outside_the_job_folder_the_node_keeps_in_its_state(tmp_path, monkeypatch):
    """The fence refuses a run to read Poolhouse's state, which is where the node keeps the job folder: the run's copy cannot be inside it."""
    seen = {}

    def command(tree_dir, tier, files, junit):
        seen.update(tree=Path(tree_dir), log=Path(tmp_path / "job" / "output.log"))
        return [sys.executable, "-c", "print('ran')"]

    tree, digest = shard_tree.pack(make_tree(tmp_path / "src", tmp_path / "pids"))
    shard = {"id": ID, "tree_sha256": digest, "tier": "all", "files": [], "timeout_s": 60}
    folder = tmp_path / "job"
    folder.mkdir()
    result = shard_run.run_shard(shard, tree, folder, command=command)
    assert result["exit"] == 0 and "ran" in result["output_tail"]
    assert folder not in seen["tree"].parents, "the run's tree is not under the node's job folder"
    assert not seen["log"].exists(), "and the log is not left behind"
    assert os.name == "nt" or not seen["tree"].exists(), "nor is the tree (Windows may keep a read-only git folder)"
