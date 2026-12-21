"""Cheaper runtime builds: one build in flight and the newest tip after it, uv-cached installs, log rotation and launcher-safe collection."""

from __future__ import annotations

import argparse
import subprocess
from pathlib import Path

import pytest

from poolhouse import runtime, runtime_cli, runtime_coalesce, runtime_deploy, runtime_store
from poolhouse.fleet import runtime_wheel
from poolhouse.net import uvinstall


def commit(n):
    return f"{n:040x}"


def plan_at(n):
    return runtime_deploy.Plan(Path(), commit(n), None)


def test_a_tip_that_moves_during_a_build_is_built_next_and_the_commits_between_are_skipped():
    tip = [commit(1)]
    built = []

    def run(plan):
        built.append(plan.commit)
        if len(built) == 1:
            tip[0] = commit(3)
        return runtime_deploy.Outcome("switched", plan.commit)

    outcome = runtime_coalesce.following(plan_at(1), lambda: runtime_deploy.Plan(Path(), tip[0], None), run)
    assert built == [commit(1), commit(3)] and outcome.commit == commit(3)


def test_a_tip_that_stands_still_is_built_once_without_waiting():
    built = []
    outcome = runtime_coalesce.following(plan_at(1), lambda: plan_at(1),
                                         lambda plan: built.append(plan.commit) or runtime_deploy.Outcome("switched", plan.commit))
    assert built == [commit(1)] and outcome.action == "switched"


def test_a_tip_origin_does_not_hold_yet_ends_the_rounds():
    built = []
    runtime_coalesce.following(plan_at(1), lambda: None,
                               lambda plan: built.append(plan.commit) or runtime_deploy.Outcome("switched", plan.commit))
    assert built == [commit(1)]


def test_a_failed_build_ends_the_rounds_instead_of_looping():
    built = []

    def run(plan):
        built.append(plan.commit)
        return runtime_deploy.Outcome("failed", plan.commit)

    runtime_coalesce.following(plan_at(1), lambda: plan_at(len(built) + 1), run)
    assert len(built) == 1


def test_a_tip_that_keeps_moving_is_followed_for_a_bounded_number_of_rounds():
    built = []
    runtime_coalesce.following(plan_at(1), lambda: plan_at(len(built) + 1),
                               lambda plan: built.append(plan.commit) or runtime_deploy.Outcome("switched", plan.commit))
    assert len(built) == runtime_coalesce.MAX_ROUNDS


def test_a_background_request_follows_the_tip_from_the_selection_it_saw(monkeypatch):
    monkeypatch.setattr(runtime_deploy, "automatic_selection", lambda: ("prefix", commit(1), "version", "identity", "0"))
    args = argparse.Namespace(ref="HEAD", timeout=1.0, checkout="", launchers="", agent="", label="", force=False)
    scheduled = runtime_cli._again(args)
    assert "--automatic-from" in scheduled and "--background" not in scheduled
    assert commit(1) in scheduled[scheduled.index("--automatic-from") + 1]
    assert {"--settle", "--now", "--wait"}.isdisjoint(scheduled)


def test_the_ensure_log_is_emptied_in_place_past_its_cap(tmp_path):
    log = tmp_path / "ensure.log"
    log.write_text("x" * 100)
    assert not runtime_coalesce.rotate(log, 200)
    log.write_text("y" * 300)
    assert runtime_coalesce.rotate(log, 200)
    assert log.read_text() == ""
    assert not runtime_coalesce.rotate(log, 200)


def test_uv_installs_with_a_shared_cache_link_mode_and_no_config(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(uvinstall, "program", lambda path=None: "/bin/uv")
    monkeypatch.setattr(subprocess, "run", lambda argv, **kw: calls.append(argv) or subprocess.CompletedProcess(argv, 0, "", ""))
    done = uvinstall.install(tmp_path / "python", "poolhouse @ file:///tmp/w.whl", timeout=5, environment={"PATH": "/bin"})
    assert done is not None and done.returncode == 0
    argv = calls[0]
    assert argv[:3] == ["/bin/uv", "pip", "install"] and "--no-config" in argv
    assert argv[argv.index("--link-mode") + 1] in {"clone", "hardlink"}
    assert "--compile-bytecode" not in argv


@pytest.mark.parametrize("environment", [{"PATH": "/bin", "PIP_INDEX_URL": "https://example.org/simple"},
                                         {"PATH": "/bin", "UV_INDEX_URL": "https://example.org/simple"},
                                         {"PATH": "/bin", "HTTPS_PROXY": "http://proxy.example.org:3128"}])
def test_uv_defers_to_pip_when_the_environment_redirects_package_sources(tmp_path, monkeypatch, environment):
    monkeypatch.setattr(uvinstall, "program", lambda path=None: "/bin/uv")
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail("uv must not run"))
    assert uvinstall.install(tmp_path / "python", "poolhouse", timeout=5, environment=environment) is None


def test_the_runtime_install_falls_back_to_pip_without_uv_and_reports_a_uv_failure(tmp_path, monkeypatch):
    ran = []
    monkeypatch.setattr(runtime_wheel, "_run", lambda argv, timeout: ran.append(argv) or "")
    monkeypatch.setattr(uvinstall, "install", lambda *a, **k: None)
    runtime_wheel._install(tmp_path / "python", "spec", 5)
    assert ran == [[str(tmp_path / "python"), "-m", "pip", "install", "spec"]]
    monkeypatch.setattr(uvinstall, "install", lambda *a, **k: subprocess.CompletedProcess([], 2, "", "no such package"))
    with pytest.raises(ValueError, match="no such package"):
        runtime_wheel._install(tmp_path / "python", "spec", 5)
    assert len(ran) == 1


def tree(root, n, launcher_text=""):
    prefix = root / f"{n:040x}" / f"{n:032x}"
    prefix.mkdir(parents=True)
    runtime_store.mark_created(prefix, "agent", "ensure")
    runtime_store.mark_verified(runtime.Runtime(prefix, f"{n:040x}", "0.1.0", runtime.identity()))
    return prefix


def test_collection_keeps_the_selected_runtime_and_the_one_a_rollback_selects(tmp_path, monkeypatch):
    monkeypatch.setenv("POOLHOUSE_HOME", str(tmp_path / "state"))
    root = runtime.directory()
    old = [tree(root, n) for n in range(1, 5)]
    for n, prefix in enumerate(old):
        mark = prefix / runtime_store.MARK
        mark.write_text(mark.read_text().replace('"verified_at": ', f'"verified_at": {1000 + n}, "x": '))
    assert set(runtime_store.collect({old[3]}, root=root)) == {old[0], old[1]}


def test_collection_never_removes_a_tree_a_launcher_names_nor_a_tree_without_the_marker(tmp_path, monkeypatch):
    monkeypatch.setenv("POOLHOUSE_HOME", str(tmp_path / "state"))
    root = runtime.directory()
    old = [tree(root, n) for n in range(1, 6)]
    for n, prefix in enumerate(old):
        row = runtime_store.MARK
        (prefix / row).write_text((prefix / row).read_text().replace('"verified_at": ', f'"verified_at": {1000 + n}, "x": '))
    launchers = tmp_path / "bin"
    launchers.mkdir()
    (launchers / "poolhouse-demo").write_text(f"python = {str(old[0] / 'bin' / 'python')!r}\n")
    runtime_store.write_state({"launchers": str(launchers)}, root)
    foreign = root / f"{9:040x}" / f"{9:032x}"
    foreign.mkdir(parents=True)
    (foreign / "file").write_text("x")
    gone = set(runtime_store.collect({old[4]}, keep=1, root=root))
    assert gone == {old[1], old[2], old[3]}
    assert old[0].exists() and foreign.exists()
