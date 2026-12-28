"""`bench/ops.py`, the glue between `python -m poolhouse.bench sweep --fleet` and the fleet functions, over two real daemons on loopback.

It turns ``--members`` names (or none) into the members `plan` needs, and the placement `plan` returns into the ``{member: BenchRequest}``
mapping `dispatch` takes. Which devices the node lists is `tests/test_fleet_roster.py`'s job; `poolhouse.fleet.roster.members` and
`client_for` are stood in for, so `plan`, `jobs_from`, `dispatch`, `wait` and `gather` are real.
"""

from __future__ import annotations

import pytest

from tests.kit.fleet_bench import (
    COMMIT,
    G,
    discovery_stub,
    kept_run,
    later,
)

pytest_plugins = ["node_kit", "tests.kit.fleet_boxes"]


def test_fleet_planned_and_measure_spread_real_jobs_over_discovered_members(boxes, tmp_path,
                                                                          monkeypatch):
    """The bug: `fleet_planned` handed `sweeps.plan` the ``--members`` names as strings (or
    None), and `fleet_measure` handed `sweeps.dispatch` a list where it takes
    ``{member: BenchRequest}``. Both are real members and a real mapping here."""
    import poolhouse.fleet.sweeps as sweeps_module
    from poolhouse.bench import ops, runs

    roomy, small = boxes
    monkeypatch.setattr(ops.measuring, "installed_commit", lambda: COMMIT)
    discovery_stub(monkeypatch, {"roomy": roomy.member, "small": small.member})
    real_wait = sweeps_module.wait
    monkeypatch.setattr(sweeps_module, "wait",
                        lambda handles: real_wait(handles, poll_s=0.1, timeout_s=20))

    argv = ["sweep", "--fleet", "--plain-only", "--kept", "unused", "--serve", "big.gguf",
            "--serve", "tiny.gguf"]
    planned = ops.fleet_planned(argv, ["big.gguf", "tiny.gguf"])

    by_member = {roomy.member: "roomy", small.member: "small"}
    named = {by_member[member]: job for member, job in planned.jobs.items()}
    assert set(named) == {"roomy", "small"}, "one real BenchRequest per real member, not a list"
    assert named["roomy"].argv == ("sweep", "--plain-only", "--serve", "big.gguf"), \
        "--kept never rides to a member: it keeps its own runs in its own store"
    assert named["small"].argv == ("sweep", "--plain-only", "--serve", "tiny.gguf")
    said = "\n".join(planned.lines)
    assert "plan: 2 model(s) on commit ab12cd3 over roomy, small" in said
    assert "  big.gguf -> roomy" in said and "  tiny.gguf -> small" in said

    kept_run(roomy.store, "big-plain", later(30))
    kept_run(small.store, "tiny-plain", later(30))
    into = tmp_path / "home.ladybug"

    ops.fleet_measure(planned.jobs, into=into)

    assert sorted(r["label"] for r in runs(into)) == ["big-plain", "tiny-plain"]


def test_fleet_planned_refuses_before_dispatch_when_the_assigned_member_is_on_another_commit(
        boxes, monkeypatch):
    from poolhouse.bench import ops
    from poolhouse.bench.ops import Refused as OpsRefused

    roomy, small = boxes
    monkeypatch.setattr(ops.measuring, "installed_commit", lambda: "ffffff (dirty)")
    discovery_stub(monkeypatch, {"roomy": roomy.member, "small": small.member})

    with pytest.raises(OpsRefused) as caught:
        ops.fleet_planned(["sweep", "--fleet", "--serve", "m.gguf"], ["m.gguf"])
    assert f"roomy is on commit {COMMIT}, this checkout is on ffffff (dirty)" in caught.value.error
    assert any(line.startswith("plan:") for line in caught.value.said)


def test_fleet_planned_refuses_missing_code_identity_before_discovery(monkeypatch):
    from poolhouse.bench import ops

    monkeypatch.setattr(ops.measuring, "installed_commit", lambda: "")
    monkeypatch.setattr(ops, "_discovered",
                        lambda _: pytest.fail("unidentified code reached discovery"))
    with pytest.raises(ops.Refused, match="cannot identify the installed poolhouse code"):
        ops.fleet_planned(["sweep", "--fleet", "--serve", "m.gguf"], ["m.gguf"])


def test_fleet_planned_refuses_a_named_member_discovery_did_not_find(boxes, monkeypatch):
    from poolhouse.bench import ops
    from poolhouse.bench.ops import Refused as OpsRefused

    roomy, small = boxes
    monkeypatch.setattr(ops.measuring, "installed_commit", lambda: COMMIT)
    discovery_stub(monkeypatch, {"roomy": roomy.member, "small": small.member})

    with pytest.raises(OpsRefused, match="lantern"):
        ops.fleet_planned(["sweep", "--fleet", "--serve", "m.gguf"], ["m.gguf"],
                          members=["lantern"])


def test_fleet_planned_refuses_a_store_on_this_machine_and_passes_an_empty_one(boxes,
                                                                                 monkeypatch):
    from poolhouse.bench import ops
    from poolhouse.bench.ops import Refused as OpsRefused

    roomy, _ = boxes
    monkeypatch.setattr(ops.measuring, "installed_commit", lambda: COMMIT)
    discovery_stub(monkeypatch, {"roomy": roomy.member})

    with pytest.raises(OpsRefused, match=r"--store /here/graph\.ladybug is a graph store"):
        ops.fleet_planned(["sweep", "--fleet", "--store", "/here/graph.ladybug",
                           "--serve", "m.gguf"], ["m.gguf"])
    planned = ops.fleet_planned(["sweep", "--fleet", "--store=", "--serve", "m.gguf"],
                                ["m.gguf"])
    assert planned.jobs[roomy.member].argv == ("sweep", "--store=", "--serve", "m.gguf")


def test_fleet_planned_refuses_when_discovery_finds_nobody(monkeypatch):
    from poolhouse.bench import ops
    from poolhouse.bench.ops import Refused as OpsRefused

    monkeypatch.setattr(ops.measuring, "installed_commit", lambda: COMMIT)
    discovery_stub(monkeypatch, {})

    with pytest.raises(OpsRefused, match="no pool device answered"):
        ops.fleet_planned(["sweep", "--fleet", "--serve", "m.gguf"], ["m.gguf"])


def _one_machine(boxes, tmp_path, monkeypatch, *, models):
    """A dispatcher whose own daemon is the only member and shares its bench home."""
    import poolhouse.bench as bench
    import poolhouse.fleet.sweeps as sweeps_module
    from poolhouse.bench import ops

    roomy, _ = boxes
    monkeypatch.setattr(ops.measuring, "installed_commit", lambda: COMMIT)
    discovery_stub(monkeypatch, {"roomy": roomy.member})
    monkeypatch.setattr(bench, "home_dir", lambda: roomy.home)
    real_wait = sweeps_module.wait
    monkeypatch.setattr(sweeps_module, "wait",
                        lambda handles: real_wait(handles, poll_s=0.1, timeout_s=20))
    kept = tmp_path / "home.ladybug"
    line = ["sweep", "--fleet", "--plain-only", "--kept", str(kept),
            "--no-prefetch"]
    for m in models:
        line += ["--serve", m]
    return roomy, kept, line


def test_sweep_fleet_places_a_job_on_the_dispatchers_own_daemon(boxes, tmp_path, monkeypatch,
                                                               capsys):
    from poolhouse.bench import run, runs

    roomy, kept, line = _one_machine(boxes, tmp_path, monkeypatch, models=["big.gguf"])
    kept_run(roomy.store, "big-plain", later(30))

    code = run.main(line)

    out = capsys.readouterr()
    assert code == 0, out.out + out.err
    assert "big.gguf -> roomy" in out.out and "unplaced" not in out.out
    assert [r["label"] for r in runs(kept)] == ["big-plain"]


def test_sweep_fleet_exits_non_zero_when_nothing_is_placed(boxes, tmp_path, monkeypatch,
                                                         capsys):
    from poolhouse.bench import run

    roomy, _, line = _one_machine(boxes, tmp_path, monkeypatch, models=["huge.gguf"])
    monkeypatch.setattr("poolhouse.fleet.sweeps.estimate", lambda *a, **k: 500 * G)
    kept_run(roomy.store, "old-plain", later(30))

    code = run.main(line)

    out = capsys.readouterr()
    assert code == 1
    assert "huge.gguf -> unplaced" in out.out
    assert "error: not measured: huge.gguf" in out.err
    assert "old-plain" not in out.out, "no table of runs this command did not make"
