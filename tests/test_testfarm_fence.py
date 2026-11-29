"""A received test run cannot read this device's keys and credentials: on macOS it starts in the fence of a test run (`fleet.shard_box`,
`isolation.test_fence`). The thing it tries to read is a canary: a file in a fake credential folder of a fake home, holding no key.

Only macOS has a fence (Seatbelt). Every other platform takes no received run (`node_supervise.shard_places` leaves `--shard-boxed` out and the
node answers with `consent::UNBOXED`); that refusal is tested with the node (`app/poolhouse-node/tests/shard_default.rs`) and
`tests/test_testfarm.py::test_a_device_says_it_boxes_a_received_run_only_where_it_has_a_fence`.
"""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import pytest
from testfarm_tree import make_tree

from poolhouse import home
from poolhouse.fleet import shard_box, shard_run, shard_tree

pytestmark = pytest.mark.skipif(sys.platform != "darwin" or not shard_box.boxes(), reason="only macOS, with the fence of test runs, boxes a received run")

CANARY_TEXT = "CANARY-THIS-IS-NOT-A-KEY"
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


def shard(tmp_path: Path) -> tuple[dict, bytes]:
    data, digest = shard_tree.pack(make_tree(tmp_path / "src", tmp_path / "pids"))
    return {"id": "ab" * 16, "tree_sha256": digest, "tier": "all", "files": [], "timeout_s": 120}, data


def test_a_received_run_cannot_read_a_credential_and_a_normal_run_still_works(tmp_path, monkeypatch):
    fake_home = tmp_path / "home"
    (fake_home / ".ssh").mkdir(parents=True)
    canary = fake_home / ".ssh" / "id_canary"
    canary.write_text(CANARY_TEXT)
    monkeypatch.setattr(home, "user_home", lambda: fake_home)
    spec, data = shard(tmp_path)
    folder = tmp_path / "job"
    folder.mkdir()

    def command(tree, tier, files, junit):
        return [sys.executable, "-c", PROBE, str(canary)]

    result = shard_run.run_shard(spec, data, folder, command=command)
    tail = result["output_tail"]
    assert "CANARY DENIED" in tail and "CANARY READ" not in tail and CANARY_TEXT not in tail, tail
    assert "NORMAL written in the run's own folder" in tail, tail
    assert result["exit"] == 0
    assert canary.read_text() == CANARY_TEXT and not list(fake_home.rglob("note.txt"))
    assert json.loads((folder / shard_run.RESULT).read_text())["exit"] == 0
    assert hashlib.sha256(data).hexdigest() == spec["tree_sha256"]


def test_a_received_run_gets_an_allow_listed_environment_and_a_home_of_its_own(tmp_path, monkeypatch):
    monkeypatch.setenv("POOLHOUSE_TEST_CANARY_TOKEN", CANARY_TEXT)
    monkeypatch.setenv("HF_TOKEN", CANARY_TEXT)
    spec, data = shard(tmp_path)
    folder = tmp_path / "job"
    folder.mkdir()
    show = "import os; print('HOME', os.environ['HOME']); print('SEEN', sorted(k for k, v in os.environ.items() if 'CANARY' in v))"
    result = shard_run.run_shard(spec, data, folder, command=lambda tree, tier, files, junit: [sys.executable, "-c", show])
    tail = result["output_tail"]
    assert "SEEN []" in tail, tail
    assert str(home.user_home()) not in tail.split("HOME", 1)[1].splitlines()[0], "the run's home is its own, not this account's"
