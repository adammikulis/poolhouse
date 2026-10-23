"""Which devices a test run goes to and how much each takes: the selector grammar, roles, weights, a split of a tier with no files.

The planning is plain data in, plain data out. The end-to-end tests run `scripts/test_on.py` against two real daemons over pinned
TLS (`dev_pool_kit`), with a real executor and pytest, and count the shards each daemon was given.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import pytest
import test_on
import testscope
from dev_pool_kit import device, real_tree, this_python_runs_shards  # noqa: F401  (fixtures)

from poolhouse import cli, http
from poolhouse.fleet import device_roles, shard_split
from poolhouse.testfarm import dev, farm, plan, report
from poolhouse.testfarm.client import ShardError

PLATFORM = {"system": "linux", "python": "3.13.5", "cpus": 16, "wsl": False}
MAC = {"system": "darwin", "python": "3.13.5", "cpus": 10, "wsl": False}


def row(name: str) -> dict:
    return {"name": name, "fingerprint": name.encode().hex().ljust(64, "0"), "via": "node", "also": []}


def says(platform: dict, free: int = 2) -> dict:
    return {"accepts": True, "reason": "", "platform": platform, "free": free, "most_active": 2}


DEVICES = [row("mac-studio"), row("win-pc"), row("wsl-box")]


@pytest.fixture(autouse=True)
def own_marks(tmp_path, monkeypatch):
    monkeypatch.setenv("POOLHOUSE_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("DEV_TEST_REUSE_DIR", str(tmp_path / "reuse"))
    for name in testscope.AGENT_MARKERS:
        monkeypatch.delenv(name, raising=False)


# -- the grammar --------------------------------------------------------------

def test_the_selector_grammar_names_devices_all_all_but_and_the_ones_that_are_no_agent_host():
    assert plan.parse("all") == plan.Selector("all")
    assert plan.parse("not-agent-hosts") == plan.Selector("spare")
    assert plan.parse("a, b ,a") == plan.Selector("names", ("a", "b"))
    assert plan.parse("all-but=a,b") == plan.Selector("all-but", ("a", "b"))
    for bad in ("", "  ", "a,,b", "all-but=", "all-but=a,"):
        with pytest.raises(ShardError, match="--on takes"):
            plan.parse(bad)


def test_names_are_picked_in_the_order_given_and_each_must_be_one_device():
    picked = plan.pick(plan.parse("wsl-box,mac-studio"), DEVICES)
    assert [d["name"] for d in picked] == ["wsl-box", "mac-studio"]
    assert plan.pick(plan.parse(DEVICES[1]["fingerprint"]), DEVICES) == [DEVICES[1]]
    with pytest.raises(ShardError, match="no active pool device is called 'nobody'"):
        plan.pick(plan.parse("win-pc,nobody"), DEVICES)
    twin = {**DEVICES[1], "fingerprint": "e" * 64}
    with pytest.raises(ShardError, match="two active pool device"):
        plan.pick(plan.parse("win-pc"), [*DEVICES, twin])


def test_all_but_leaves_the_named_devices_out_and_all_needs_a_device():
    assert [d["name"] for d in plan.pick(plan.parse("all-but=mac-studio"), DEVICES)] == ["win-pc", "wsl-box"]
    assert plan.pick(plan.parse("all"), DEVICES) == DEVICES
    with pytest.raises(ShardError, match="leaves no device"):
        plan.pick(plan.parse("all-but=mac-studio,win-pc,wsl-box"), DEVICES)
    with pytest.raises(ShardError, match="no other active device"):
        plan.pick(plan.parse("all"), [])
    with pytest.raises(ShardError, match="no active pool device is called 'ghost'"):
        plan.pick(plan.parse("all-but=ghost"), DEVICES)


# -- roles --------------------------------------------------------------------

def test_a_mac_is_a_place_agents_work_until_it_is_marked_and_a_mark_beats_the_platform():
    assert device_roles.role_of({}, ("x",), "darwin") == device_roles.AGENTS
    assert device_roles.role_of({}, ("x",), "linux") == device_roles.WORKERS
    device_roles.mark("x", device_roles.WORKERS)
    device_roles.mark("win-pc", device_roles.AGENTS)
    marks = device_roles.load()
    assert device_roles.role_of(marks, ("x", "fp"), "darwin") == device_roles.WORKERS
    assert device_roles.role_of(marks, ("win-pc",), "win32") == device_roles.AGENTS
    assert device_roles.clear("x") and not device_roles.clear("x")
    assert device_roles.load() == {"win-pc": device_roles.AGENTS}
    with pytest.raises(ValueError, match="agents or workers"):
        device_roles.mark("x", "boss")


def test_poolhouse_device_role_marks_and_clears_a_device_and_this_one(capsys):
    assert cli.main(["device", "role", "agents"]) == 0
    assert cli.main(["device", "role", "workers", "--name", "win-pc"]) == 0
    assert device_roles.load() == {device_roles.SELF: "agents", "win-pc": "workers"}
    assert cli.main(["device", "role", "--name", "win-pc"]) == 0
    assert "win-pc: marked as a place for workers" in capsys.readouterr().out
    assert cli.main(["device", "role", "clear", "--name", "win-pc"]) == 0
    assert device_roles.load() == {device_roles.SELF: "agents"}


# -- weights ------------------------------------------------------------------

def test_a_device_weighs_its_cpus_by_the_share_of_its_test_slots_that_are_free():
    assert plan.Member(DEVICES[1], says(PLATFORM, free=2), "workers").weight == 16
    assert plan.Member(DEVICES[1], says(PLATFORM, free=1), "workers").weight == 8
    assert plan.Member(DEVICES[1], says(PLATFORM, free=0), "workers").weight == 0


def test_an_agent_host_weighs_nothing_unless_a_person_named_it():
    assert plan.Member(DEVICES[0], says(MAC), "agents").weight == 0
    assert plan.Member(DEVICES[0], says(MAC), "agents", named=True).weight == 10


def test_a_plan_asks_each_chosen_device_and_sorts_the_others_by_weight():
    answers = {"mac-studio": says(MAC), "win-pc": says(PLATFORM, free=1), "wsl-box": says(PLATFORM)}
    got = plan.make(plan.parse("all"), DEVICES, lambda d: answers[d["name"]], {})
    assert [m.name for m in got.members] == ["wsl-box", "win-pc", "mac-studio"]
    assert [m.role for m in got.members] == ["workers", "workers", "agents"]
    assert not got.declined and not got.spared


def test_not_agent_hosts_sets_the_agent_hosts_aside_and_a_device_that_declines_is_named_with_why():
    answers = {"mac-studio": says(MAC), "win-pc": {"accepts": False, "reason": "off"}, "wsl-box": says(PLATFORM)}
    got = plan.make(plan.parse("not-agent-hosts"), DEVICES, lambda d: answers[d["name"]], {"wsl-box": "agents"})
    assert [m.name for m in got.members] == []
    assert sorted(m.name for m in got.spared) == ["mac-studio", "wsl-box"]
    assert [(d["name"], why) for d, why in got.declined] == [("win-pc", "off")]


def test_naming_an_agent_host_puts_tests_on_it():
    got = plan.make(plan.parse("mac-studio"), DEVICES[:1], lambda d: says(MAC), {})
    assert got.members[0].named and got.members[0].weight == 10


def test_this_machine_is_a_target_only_when_no_agent_runs_on_it_and_it_is_no_marked_agent_host():
    assert plan.local_role({}, True, "linux") == "agents"
    assert plan.local_role({}, False, "darwin") == "agents"
    assert plan.local_role({}, False, "linux") == "workers"
    assert plan.local_role({device_roles.SELF: "workers"}, False, "darwin") == "workers"
    far = [plan.Member(DEVICES[1], says(PLATFORM), "workers")]
    spared = plan.targets(far, "agents", "full", [])
    assert [(t.name, t.workers) for t in spared] == [("local", 0.0), ("win-pc", 16.0)]
    kept = plan.targets(far, "workers", "full", [], cpus=4)
    assert [(t.name, t.workers) for t in kept] == [("local", 4.0), ("win-pc", 16.0)]


def test_a_split_with_nobody_to_give_a_share_to_refuses_with_the_command_to_run():
    hosts = [plan.Member(DEVICES[0], says(MAC), "agents")]
    with pytest.raises(ShardError, match=r"mac-studio.*scripts/test full tests/a\.py --on NAME --split"):
        plan.targets(hosts, "agents", "full", ["tests/a.py"])
    full = [plan.Member(DEVICES[1], says(PLATFORM, free=0), "workers")]
    with pytest.raises(ShardError, match="no free test slot"):
        plan.targets(full, "agents", "all", [])


def test_a_machine_with_no_workers_keeps_only_the_files_that_cannot_run_elsewhere():
    history = {f"tests/{n}.py": 10.0 for n in "abcdef"}
    targets = [shard_split.Target("local", 0.0), shard_split.Target("far", 4.0, 3.0)]
    got = shard_split.split(list(history), targets, history, stay={"tests/a.py"})
    assert got["local"] == ["tests/a.py"] and sorted(got["far"]) == sorted(set(history) - {"tests/a.py"})
    only = shard_split.split(list(history), targets, history)
    assert "local" not in only and len(only["far"]) == 6


# -- a tier's files ------------------------------------------------------------

def test_a_tier_with_no_file_named_covers_every_test_file_and_slow_the_ones_that_name_the_mark(tmp_path):
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_a.py").write_text("def test_a():\n    pass\n", encoding="utf-8")
    (tmp_path / "tests" / "test_b.py").write_text("import pytest\n\npytestmark = pytest.mark.slow\n\n\ndef test_b():\n    pass\n", encoding="utf-8")
    (tmp_path / "tests" / "helper.py").write_text("X = 1\n", encoding="utf-8")
    assert plan.tier_files(tmp_path, "full") == ["tests/test_a.py", "tests/test_b.py"]
    assert plan.tier_files(tmp_path, "slow") == ["tests/test_b.py"]


def test_a_device_is_sent_at_most_two_hundred_files_at_a_time_and_a_tier_alone_is_one_shard():
    names = [f"tests/test_{n}.py" for n in range(450)]
    got = plan.chunks(names)
    assert [len(c) for c in got] == [200, 200, 50] and sum(got, []) == names
    assert plan.chunks([]) == [[]]


def test_the_results_of_a_devices_shards_are_one_result():
    one = {"id": "a", "exit": 0, "platform": PLATFORM, "wall_s": 1.0, "cpu_s": 2.0, "output_tail": "x", "failures": [],
           "files": {"tests/a.py": {"passed": 1}}, "tests": [["tests/a.py::T::t", 0.1]]}
    two = {**one, "exit": 1, "wall_s": 3.0, "cpu_s": 1.0, "output_tail": "y", "failures": [{"nodeid": "n", "state": "failed", "message": "m"}],
           "files": {"tests/b.py": {"failed": 1}}, "tests": [["tests/b.py::T::t", 0.9]]}
    got = report.merge([one, two])
    assert got["exit"] == 1 and got["wall_s"] == 4.0 and got["cpu_s"] == 3.0 and got["output_tail"] == "y"
    assert sorted(got["files"]) == ["tests/a.py", "tests/b.py"] and got["tests"][0][0] == "tests/b.py::T::t"
    assert [f["nodeid"] for f in got["failures"]] == ["n"]


# -- a run, end to end ----------------------------------------------------------

class Board:
    def __init__(self) -> None:
        self.session = self

    def post(self, *args, **kwargs) -> None:
        pass


def two_devices(tmp_path: Path, a, b):
    """A farm of the two daemons ``a`` (called mac-box) and ``b`` (called linux-box), both reached through the pool in dev mode."""
    members = {a.fingerprint: a.member, b.fingerprint: b.member}
    rows = [{"name": name, "fingerprint": one.fingerprint, "addr": "", "connected": True, "reach": "direct", "reach_hint": "", "via": dev.VIA, "also": []}
            for name, one in (("mac-box", a), ("linux-box", b))]
    return farm.Farm(rows, lambda: Board(), dev.DevShards(members, say=lambda line: None))


def shards_held(one) -> int:
    return len([j for j in one.member.jobs() if j["id"].startswith("shard-")])


@pytest.fixture
def two_boxes(tmp_path, monkeypatch, this_python_runs_shards):  # noqa: F811
    from dev_pool_kit import serve

    a, b = serve(tmp_path, "mac-box"), serve(tmp_path, "linux-box")
    tree = real_tree(tmp_path / "tree")
    opened = two_devices(tmp_path, a, b)
    monkeypatch.setattr(test_on, "open_farm", lambda: opened)
    monkeypatch.setattr(test_on, "tree_hash", lambda root: "tree")
    ran_here: list[list[str]] = []
    monkeypatch.setattr(test_on, "local", lambda root, tier, files: ran_here.append(files) or 0)
    device_roles.mark(device_roles.SELF, device_roles.WORKERS)
    try:
        yield a, b, tree, ran_here
    finally:
        a.stop()
        b.stop()
        http._PINNED.clear()


def go(tree: Path, on: str, files: list[str], tier: str = "all", split: bool = True) -> int:
    args = argparse.Namespace(tier=tier, on=on, split=split, base="main", timeout=120.0)
    return test_on.main(args, files, tree, lambda t, f: [sys.executable, "-m", "pytest", f], True)


def test_a_split_with_no_files_divides_the_tiers_files_and_spares_the_agent_host(two_boxes, capsys):
    mac, linux, tree, ran_here = two_boxes
    device_roles.mark("mac-box", device_roles.AGENTS)
    device_roles.mark(device_roles.SELF, device_roles.AGENTS)
    assert go(tree, "all", []) == 1, "tests/test_broken.py fails on the device that got it"
    seen = capsys.readouterr()
    assert "--split divides the 2 test files the all tier covers" in seen.out
    assert shards_held(mac) == 0 and shards_held(linux) == 1, "the agent host got nothing, the other device the whole list"
    assert "mac-box: a place agents work, in this run without being named" in seen.err
    assert "2 passed" in seen.out and "1 failed" in seen.out and ran_here == [], "this machine hosts agents too and ran nothing"


def test_not_agent_hosts_leaves_the_agent_hosts_out_and_this_machine_keeps_a_share_when_it_is_a_worker(two_boxes, capsys):
    mac, linux, tree, ran_here = two_boxes
    device_roles.mark("mac-box", device_roles.AGENTS)
    where = test_on.history(tree)
    where.parent.mkdir(parents=True, exist_ok=True)
    where.write_text(json.dumps({"tests/test_pass.py": 100.0, "tests/test_broken.py": 100.0}), encoding="utf-8")
    status = go(tree, "not-agent-hosts", [])
    seen = capsys.readouterr()
    assert "mac-box is a place agents work and is left out" in seen.err
    assert shards_held(mac) == 0 and shards_held(linux) == 1
    assert len(ran_here[0]) == 1, "this machine is a worker here, so it takes one file and the device the other"
    assert status == (1 if ran_here[0] == ["tests/test_pass.py"] else 0), "the failing file fails where it ran, and here it ran on the device or the stand-in"


def test_naming_the_agent_host_puts_the_tests_on_it(two_boxes):
    mac, linux, tree, _ran = two_boxes
    device_roles.mark("mac-box", device_roles.AGENTS)
    assert go(tree, "mac-box", ["tests/test_pass.py"], split=False) == 0
    assert shards_held(mac) == 1 and shards_held(linux) == 0


def test_all_without_a_split_still_reaches_every_device_and_says_which_are_agent_hosts(two_boxes, capsys):
    mac, linux, tree, _ran = two_boxes
    device_roles.mark("mac-box", device_roles.AGENTS)
    assert go(tree, "all", ["tests/test_pass.py"], split=False) == 0
    assert shards_held(mac) == 1 and shards_held(linux) == 1
    assert "`--on not-agent-hosts` leaves it out" in capsys.readouterr().err


def test_a_split_where_every_device_is_an_agent_host_refuses_with_the_command_to_run(two_boxes, capsys):
    mac, linux, tree, ran_here = two_boxes
    for name in ("mac-box", "linux-box", device_roles.SELF):
        device_roles.mark(name, device_roles.AGENTS)
    assert go(tree, "all", []) == 4
    assert "scripts/test all --on NAME --split" in capsys.readouterr().err, "the command names the files the person named, not the tier's whole list"
    assert shards_held(mac) == shards_held(linux) == 0 and ran_here == []


def test_the_gate_cannot_be_split(two_boxes, capsys):
    _mac, _linux, tree, _ran = two_boxes
    assert go(tree, "all", [], tier="gate") == 4
    assert "the gate is one run and cannot be split" in capsys.readouterr().err


def test_a_device_that_hosts_agents_is_spared_by_name_in_all_but(two_boxes):
    mac, linux, tree, _ran = two_boxes
    assert go(tree, "all-but=mac-box", ["tests/test_pass.py"], split=False) == 0
    assert shards_held(mac) == 0 and shards_held(linux) == 1
