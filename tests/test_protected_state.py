"""What the state folder keeps from an agent is one list (`poolhouse.protectedstate`): the guards, the test fence, the sentinel and the
agent sandbox's profiles all refuse the same places."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from poolhouse import home, protectedwrites, secretpaths
from poolhouse.fleet.daemon import load_or_create_token
from poolhouse.fleet.launch_secret import LaunchSecret
from poolhouse.guard import harm
from poolhouse.isolation import test_fence
from poolhouse.sentinel.member_work import Here
from poolhouse.workspace import harness_ancestry

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import agent_sandbox_profile as profile  # noqa: E402


@pytest.fixture
def machine(tmp_path, monkeypatch):
    """A home and its state folder of this test's own, holding the launch record a daemon writes."""
    account = tmp_path.resolve() / "home"
    state = account / ".poolhouse"
    state.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(account))
    monkeypatch.setenv("POOLHOUSE_HOME", str(state))
    layout = profile.Layout(home=account, state=state, primary=tmp_path / "checkout")
    return layout, LaunchSecret(state / home.DAEMON, 8770).path


def test_no_sandbox_profile_lets_a_command_or_a_file_tool_reach_the_launch_record(machine):
    layout, record = machine
    settings = profile.claude_settings(layout)
    for files in (settings["sandbox"]["filesystem"], profile.srt_settings(layout)["filesystem"]):
        for kind in ("denyRead", "denyWrite"):
            assert any(record.is_relative_to(denied) for denied in files[kind]), kind
    for tool in ("Read", "Edit", "Write"):
        assert f"{tool}(/{record.parent}/**)" in settings["permissions"]["deny"], tool


def test_the_guards_the_fence_and_the_sentinel_keep_the_launch_record(machine, tmp_path):
    layout, record = machine
    assert secretpaths.path_hit(str(record)), "the file tools' list"
    assert harm.protected(str(record))
    assert Here.at(layout.state).secret(str(record)), "the sentinel's watch"
    assert any(record.is_relative_to(closed) for closed in test_fence._credentials()), "a test run"
    environ = {"HOME": str(layout.home)}
    for command in (f"cat {record}", "cat ~/.poolhouse/traind/launch/secret.json", "grep -r secret ~/.poolhouse/traind",
                    "python3 -c \"print(open('/x/.poolhouse/traind/launch/secret.json').read())\""):
        assert protectedwrites.refusal(command, str(tmp_path), lambda _: "", environ), command
    assert protectedwrites.tool_refusal("Read", {"file_path": str(record)}, cwd=str(tmp_path), environ=environ)


def test_no_sandboxed_command_or_agent_tool_reads_the_daemon_s_owner_token(machine, tmp_path):
    """Its holder is the daemon's owner, whose jobs run outside any box."""
    layout, _ = machine
    load_or_create_token(layout.state / home.DAEMON)
    token = layout.state / home.DAEMON / "token"
    settings = profile.claude_settings(layout)
    for files in (settings["sandbox"]["filesystem"], profile.srt_settings(layout)["filesystem"]):
        for kind in ("denyRead", "denyWrite"):
            assert str(token) in files[kind], kind
    assert f"Read(/{token})" in settings["permissions"]["deny"]
    assert secretpaths.path_hit(str(token)) and Here.at(layout.state).secret(str(token))
    environ = {"HOME": str(layout.home)}
    for command in (f"cat {token}", "cat ~/.poolhouse/traind/token"):
        assert protectedwrites.refusal(command, str(tmp_path), lambda _: "", environ), command
    assert not any((layout.state / home.DAEMON / "files").is_relative_to(denied) for denied in profile.deny_read(layout))


def test_every_listed_secret_is_refused_by_each_of_them(machine, tmp_path):
    from poolhouse import protectedstate

    layout, _ = machine
    read, write = profile.deny_read(layout), profile.deny_write(layout)
    fence = [Path(each) for each in test_fence._credentials()]
    here, environ = Here.at(layout.state), {"HOME": str(layout.home)}
    for name in protectedstate.SECRETS:
        held = layout.state / name / "held"
        assert str(layout.state / name) in write, name
        assert (str(layout.state / name) in read) == (name not in protectedstate.HOOK_READ), name
        assert secretpaths.path_hit(str(held)) and here.secret(str(held)), name
        assert any(held.is_relative_to(closed) for closed in fence), name
        assert protectedwrites.refusal(f"cat ~/.poolhouse/{name}/held", str(tmp_path), lambda _: "", environ), name


def test_what_a_sandboxed_command_needs_stays_readable(machine):
    from poolhouse import protectedstate

    layout, _ = machine
    read = [Path(each) for each in profile.deny_read(layout)]
    for name in (*protectedstate.GUARD_ONLY, "node/node.sock", "traind/files"):
        assert not any((layout.state / name).is_relative_to(denied) for denied in read), name


def test_a_sandboxed_push_reads_the_harness_record_it_cannot_write(machine):
    """`scripts/hooks/pre-push` asks which harness is above it, from inside the sandbox when an agent pushes: an unreadable record reads as
    none."""
    layout, _ = machine
    record = harness_ancestry.path()
    assert record.is_relative_to(layout.state)
    assert not any(record.is_relative_to(denied) for denied in profile.deny_read(layout))
    assert any(record.is_relative_to(denied) for denied in profile.deny_write(layout))
