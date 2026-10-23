"""A machine with no board, no node, no registered session, no lead agent and no terminal installs and updates its runtime, and a failed build never stops the next attempt."""

from __future__ import annotations

import threading
import time
from types import SimpleNamespace

import pytest
from test_runtime_deploy import builder, commit, launcher_output, plan_for, world  # noqa: F401

from poolhouse import authority, runtime_cli, runtime_deploy, runtime_store, runtime_trust
from poolhouse.activity import writer
from poolhouse.board import session
from poolhouse.lock import only_one

pytestmark = pytest.mark.slow
RECORDS: list[SimpleNamespace] = []


def refuse(*_args, **_kwargs):
    raise AssertionError("a deploy asked the board or the authority registry")


@pytest.fixture
def unattended(world, monkeypatch):  # noqa: F811
    """The deploy world on a machine that has no board, node, session, lead agent or terminal, building with the fake builder."""
    repo, launchers, _ = world
    monkeypatch.setattr(session, "connect", refuse)
    monkeypatch.setattr(authority, "require", refuse)
    monkeypatch.setattr(runtime_trust, "ignore_redirects", lambda: [])
    monkeypatch.setattr(runtime_cli.node_launch, "swap", lambda **kw: {"action": "idle", "detail": "no node runs in this test"})
    RECORDS.clear()
    monkeypatch.setattr(writer, "record", lambda kind, **said: RECORDS.append(SimpleNamespace(kind=kind, **said)) or True)
    fake = {"build": builder(), "built": []}
    real = runtime_deploy.ensure

    def ensure(plan, **kw):
        fake["built"].append(plan.commit)
        return real(plan, builder=fake["build"], **kw)

    monkeypatch.setattr(runtime_deploy, "ensure", ensure)
    return repo, launchers, fake


def install(repo, launchers, *words):
    return runtime_cli.main(["ensure", "--no-update", "--checkout", str(repo), "--launchers", str(launchers), *words])


@pytest.mark.parametrize("marker", [None, "CLAUDECODE", "POOLHOUSE_AGENT", "POOLHOUSE_NONINTERACTIVE"])
def test_the_install_command_selects_a_runtime_whoever_runs_it_and_asks_nothing_of_the_board(unattended, monkeypatch, marker):
    repo, launchers, _ = unattended
    if marker:
        monkeypatch.setenv(marker, "1")
    head = commit(repo, "a")
    assert install(repo, launchers) == 0
    assert runtime_store.selection()["commit"] == head and launcher_output(launchers) == f"help {head[:7]}"
    [entry] = [row for row in RECORDS if row.kind == "runtime.deploy"]
    assert entry.outcome == "switched" and entry.meta["person"] is False
    assert entry.meta["caller"] == ("unattended" if marker in (None, "POOLHOUSE_NONINTERACTIVE") else "agent")


def test_an_update_and_a_rollback_need_no_session_either(unattended):
    repo, launchers, _ = unattended
    first = commit(repo, "a")
    assert install(repo, launchers) == 0
    second = commit(repo, "b")
    assert install(repo, launchers) == 0 and runtime_store.selection()["commit"] == second
    assert runtime_cli.main(["rollback", "--checkout", str(repo), "--launchers", str(launchers)]) == 0
    assert runtime_store.selection()["commit"] == first
    assert [row.meta["command"] for row in RECORDS if row.kind == "runtime.deploy"] == ["ensure", "ensure", "rollback"]


def test_a_build_that_fails_is_built_again_by_the_next_attempt_at_once(unattended):
    repo, launchers, fake = unattended
    head = commit(repo, "a")
    fake["build"] = builder(hook_code=3)
    assert install(repo, launchers) == 1
    assert runtime_store.read_state()["last_failure"]["commit"] == head and runtime_store.selection() == {}
    fake["build"] = builder()
    assert install(repo, launchers) == 0
    assert runtime_store.selection()["commit"] == head and not runtime_store.read_state().get("last_failure")


def test_a_build_that_keeps_failing_is_tried_every_time_and_a_recorded_failure_refuses_nothing(unattended):
    repo, launchers, fake = unattended
    head = commit(repo, "a")
    runtime_store.write_state({"last_failure": {"commit": head, "at": time.time(), "detail": "an earlier build"}})
    built = []
    fake["build"] = builder(hook_code=3, log=built)
    for attempt in (1, 2, 3):
        outcome = runtime_deploy.ensure(plan_for(repo, launchers))
        assert outcome.action == "failed" and len(built) == attempt, outcome.detail


def test_a_deploy_that_fails_before_it_builds_is_tried_again_after_the_fault_is_gone(unattended):
    repo, launchers, fake = unattended
    head = commit(repo, "a")

    def refused(plan, stage, prefix):
        raise runtime_deploy.DeployError("the build machine refused")

    fake["build"] = refused
    assert install(repo, launchers) == 1
    fake["build"] = builder()
    assert install(repo, launchers) == 0 and runtime_store.selection()["commit"] == head


def test_a_foreground_ensure_waits_for_a_build_that_is_running_and_then_has_nothing_left_to_do(unattended, capsys):
    repo, launchers, fake = unattended
    head = commit(repo, "a")
    runtime_deploy.prepare_root()
    taken = threading.Event()

    def hold():
        with only_one(runtime_deploy.runtime.directory() / "deploy.lock", note="another build"):
            taken.set()
            time.sleep(0.5)

    holder = threading.Thread(target=hold)
    holder.start()
    assert taken.wait(10)
    began = time.monotonic()
    assert install(repo, launchers) == 0
    holder.join()
    assert time.monotonic() - began >= 0.3 and runtime_store.selection()["commit"] == head
    assert "busy" not in capsys.readouterr().out


def test_a_background_trigger_that_finds_a_build_running_exits_and_leaves_the_tip_to_that_build(unattended, monkeypatch, capsys):
    repo, launchers, _ = unattended
    commit(repo, "a")
    monkeypatch.setattr(runtime_cli, "_start_background", lambda argv: pytest.fail("started a second build"))
    runtime_deploy.prepare_root()
    with only_one(runtime_deploy.runtime.directory() / "deploy.lock", note="another build"):
        assert runtime_cli.main(["ensure", "--background", "--checkout", str(repo), "--launchers", str(launchers)]) == 0
    assert "already running" in capsys.readouterr().out
