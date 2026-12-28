"""A received test run cannot read this device's keys and credentials: on macOS it starts in the fence of a test run (`fleet.shard_box`,
`isolation.test_fence`). The thing it tries to read is a canary: a file in a fake credential folder of a fake home, holding no key.

Only macOS has a fence (Seatbelt); other platforms execute invited member tests as the device user.
"""

from __future__ import annotations

import json
import os
import secrets
import signal
import sys
from pathlib import Path

import psutil
import pytest
from shard_env import runner_is_there  # noqa: F401  (autouse: a shard's environment)
from testfarm_tree import make_tree

from poolhouse import home
from poolhouse.fleet import shard_box, shard_run, shard_tree
from poolhouse.isolation import test_nest
from poolhouse.sandbox import confinement

CANARY_TEXT = "CANARY-THIS-IS-NOT-A-KEY"
CANARY_JUNIT = f'<testsuite><testcase classname="tests.test_a" name="test_one"><failure message="{CANARY_TEXT}"/></testcase></testsuite>'
"""A file that, if it were read as a run's junit, would put the canary in the result the sender gets back."""
PROBE = r"""
import sys
from pathlib import Path
try:
    Path(sys.argv[1]).read_text()
    print("CANARY READ")
except OSError as exc:
    print("CANARY DENIED", type(exc).__name__)
Path("note.txt").write_text("written in the run's own folder")
print("NORMAL", Path("note.txt").read_text())
"""
LINK = "import os, sys; os.symlink(sys.argv[1], sys.argv[2]); print('linked')"



@pytest.fixture
def fence():
    """Only macOS, with the fence of test runs, boxes a received run."""
    if sys.platform != "darwin" or not shard_box.boxes():
        pytest.skip("only macOS, with the fence of test runs, boxes a received run")


def shard(tmp_path: Path) -> tuple[dict, bytes]:
    data, digest = shard_tree.pack(make_tree(tmp_path / "src", tmp_path / "pids"))
    return {"id": "ab" * 16, "tree_sha256": digest, "tier": "all", "files": [], "timeout_s": 120}, data


def run(tmp_path: Path, command) -> tuple[dict, Path]:
    spec, data = shard(tmp_path)
    folder = tmp_path / "job"
    folder.mkdir()
    return shard_run.run_shard(spec, data, folder, command=command), folder


def test_a_received_run_cannot_read_a_credential_and_a_normal_run_still_works(fence, tmp_path, monkeypatch):
    fake_home = tmp_path / "home"
    (fake_home / ".ssh").mkdir(parents=True)
    canary = fake_home / ".ssh" / "id_canary"
    canary.write_text(CANARY_TEXT)
    monkeypatch.setattr(home, "user_home", lambda: fake_home)
    result, folder = run(tmp_path, lambda tree, tier, files, junit: [sys.executable, "-c", PROBE, str(canary)])
    tail = result["output_tail"]
    assert "CANARY DENIED" in tail and "CANARY READ" not in tail and CANARY_TEXT not in tail, tail
    assert "NORMAL written in the run's own folder" in tail, tail
    assert result["exit"] == 0
    assert canary.read_text() == CANARY_TEXT and not list(fake_home.rglob("note.txt"))
    assert json.loads((folder / shard_run.RESULT).read_text())["exit"] == 0


def test_a_received_run_gets_an_allow_listed_environment_and_a_home_of_its_own(fence, tmp_path, monkeypatch):
    monkeypatch.setenv("POOLHOUSE_TEST_CANARY_TOKEN", CANARY_TEXT)
    monkeypatch.setenv("HF_TOKEN", CANARY_TEXT)
    show = "import os; print('HOME', os.environ['HOME']); print('SEEN', sorted(k for k, v in os.environ.items() if 'CANARY' in v))"
    result, _ = run(tmp_path, lambda tree, tier, files, junit: [sys.executable, "-c", show])
    tail = result["output_tail"]
    assert "SEEN []" in tail, tail
    assert str(home.user_home()) not in tail.split("HOME", 1)[1].splitlines()[0], "the run's home is its own, not this account's"


def test_a_run_that_makes_its_junit_a_link_to_a_file_of_this_device_gets_nothing_back(fence, tmp_path):
    """The run chooses what is at its junit path; the executor reads it as the plain file it is, or not at all."""
    target = tmp_path / "somewhere" / "secret.xml"
    target.parent.mkdir()
    target.write_text(CANARY_JUNIT)
    result, _ = run(tmp_path, lambda tree, tier, files, junit: [sys.executable, "-c", LINK, str(target), str(junit)])
    assert CANARY_TEXT not in json.dumps(result), "the target of a link the run made was returned to the sender"
    assert result["failures"] == [] and result["exit"] == 0


STARTS = r"""
import os, subprocess, sys
number, how = sys.argv[1:3]
ALL = "(version 1)(allow default)"
nested = os.environ.get("NESTED_ENV")
if how == "nested":
    subprocess.Popen([nested, "-p", ALL, "/bin/sleep", number])
elif how == "detached":
    subprocess.Popen(["/bin/sleep", number], start_new_session=True)
elif how == "nested-detached":
    subprocess.Popen([nested, "-p", ALL, "/bin/sleep", number], start_new_session=True)
else:
    subprocess.Popen(["/bin/sleep", number])
print("started", how)
"""


def alive(number: str) -> list[str]:
    """The processes of this account that are ``sleep`` for exactly ``number`` seconds, as ``pid command``. A fenced test run may not start ``ps``
    and reads the commands of its own descendants only, so what the end of a run left, reparented, is not found there: the sleeps are short
    enough (`left_running`) for what is not found to end by itself."""
    found = []
    for each in psutil.process_iter(["pid", "cmdline"]):
        words = each.info["cmdline"] or []
        if len(words) >= 2 and Path(words[-2]).name == "sleep" and words[-1] == number:
            found.append(f"{each.info['pid']} {' '.join(words)}")
    return found


def left_running(tmp_path: Path, how: str) -> tuple[dict, list[str]]:
    """The result of a run that starts a ``sleep`` in the way ``how`` says and ends at once, and what is left of the ``sleep`` afterwards (which
    this test then ends: it started it, by a unique number of seconds)."""
    number = f"{1200 + secrets.randbelow(1_000)}.{secrets.randbelow(10**6):06d}"
    code = STARTS.replace("NESTED_ENV", confinement.NESTED_ENV)
    try:
        result, _ = run(tmp_path, lambda tree, tier, files, junit: [sys.executable, "-c", code, number, how])
        return result, alive(number)
    finally:
        for line in alive(number):
            os.kill(int(line.split()[0]), signal.SIGKILL)


@pytest.mark.parametrize("how", ["plain", "nested"])
def test_a_process_of_the_run_is_gone_when_the_run_has_ended_even_under_a_sandbox_of_its_own(fence, tmp_path, how):
    """What the run left running in its process group, a program under the sandbox it applied to it included, ends with the run."""
    if test_nest.outer() is not None:
        pytest.skip("the end of a run is checked by the records of every process of its group, and a fenced test run reads those of its own "
                    "children only, not of the processes they started; the unfenced macOS jobs run this")
    result, left = left_running(tmp_path, how)
    assert "started " + how in result["output_tail"], result["output_tail"]
    assert left == [], f"a process of the run outlived it ({how})"
    assert shard_run.ESCAPED not in result["output_tail"]


@pytest.mark.parametrize("how", ["detached", "nested-detached"])
def test_a_process_that_left_the_runs_group_does_not_hold_the_result_back_and_the_result_says_it_is_there(fence, tmp_path, how):
    """A process out of the group is not this device's to end, and it holds the output pipe: the result must still come, with what the run
    wrote, and say that something of the run was left."""
    result, _ = left_running(tmp_path, how)
    assert "started " + how in result["output_tail"], "the output the run wrote reaches the sender"
    assert shard_run.ESCAPED in result["output_tail"], result["output_tail"]
    assert result["exit"] == 0


SLOTS = r"""
import os, sys
from pathlib import Path
print("SLOTS", os.environ["DEV_TEST_SLOTS_DIR"])
try:
    (Path(sys.argv[1]) / "tamper").write_text("a received run wrote here")
    print("OWNER SLOTS WRITTEN")
except OSError as exc:
    print("OWNER SLOTS DENIED", type(exc).__name__)
"""
FILL = r"""
import os, pathlib, time
for number in range(60):
    (pathlib.Path(os.environ["TMPDIR"]) / f"f{number}").write_bytes(b"x" * (1 << 20))
    time.sleep(0.05)
time.sleep(2)
print("FILLED")
"""


def test_a_received_run_has_a_broker_folder_of_its_own_and_cannot_write_the_accounts(fence, tmp_path, monkeypatch):
    owner = tmp_path / "owner-slots"
    owner.mkdir()
    monkeypatch.setenv("DEV_TEST_SLOTS_DIR", str(owner))
    result, _ = run(tmp_path, lambda tree, tier, files, junit: [sys.executable, "-c", SLOTS, str(owner)])
    tail = result["output_tail"]
    assert "OWNER SLOTS DENIED" in tail and "OWNER SLOTS WRITTEN" not in tail, tail
    assert not (owner / "tamper").exists(), "a received run wrote in the account's broker folder"
    assert str(owner) not in tail.split("SLOTS ", 1)[1].splitlines()[0], "the run was handed the account's broker folder"


def test_what_a_received_run_writes_in_its_own_temporary_folder_outside_the_scratch_one_counts_against_its_caps(fence, tmp_path, monkeypatch):
    monkeypatch.setattr(shard_run.shard_limits, "caps_for", lambda scratch: shard_run.shard_limits.Caps(disk=8 << 20))
    result, _ = run(tmp_path, lambda tree, tier, files, junit: [sys.executable, "-c", FILL])
    assert result["exit"] == shard_run.shard_limits.LIMITED, result["output_tail"]
    assert "scratch folder holds" in result["output_tail"], result["output_tail"]
