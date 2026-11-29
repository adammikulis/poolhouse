"""A received test run cannot read this device's keys and credentials: on macOS it starts in the fence of a test run (`fleet.shard_box`,
`isolation.test_fence`). The thing it tries to read is a canary: a file in a fake credential folder of a fake home, holding no key.

Only macOS has a fence (Seatbelt). Every other platform takes no received run (`node_supervise.shard_places` leaves `--shard-boxed` out and the
node answers with `consent::UNBOXED`, and the executor refuses a run it cannot box); that refusal is tested with the node
(`app/poolhouse-node/tests/shard_default.rs`) and in `tests/test_testfarm.py`.
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import pytest
from testfarm_tree import make_tree

from poolhouse import home
from poolhouse.fleet import shard_box, shard_run, shard_tree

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
LATE = r"""
import subprocess, sys
subprocess.Popen([sys.executable, "-c", "import sys, time; time.sleep(3); open(sys.argv[1], 'w').write(sys.argv[2])", sys.argv[1], sys.argv[2]],
                 start_new_session=True)
print("parent done")
"""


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


def test_a_process_that_detached_from_the_run_is_ended_before_its_results_are_read(fence, tmp_path):
    """A child in a session of its own would write the junit file after the run was judged; every process with the run's mark is ended first."""
    result, _ = run(tmp_path, lambda tree, tier, files, junit: [sys.executable, "-c", LATE, str(junit), CANARY_JUNIT])
    time.sleep(4)
    assert CANARY_TEXT not in json.dumps(result) and result["failures"] == []
