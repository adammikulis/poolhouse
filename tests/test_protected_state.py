"""What the state folder keeps from an agent is one list (`poolhouse.protectedstate`): the guards, the test fence, the sentinel and the
agent sandbox's profiles all refuse the same places."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from poolhouse import home, keystore, node_key, protectedwrites, secretpaths
from poolhouse.board.computer_key import PoolKeys
from poolhouse.fleet import app_identity, daemon_control, studio_stream_service, wsl_registration
from poolhouse.fleet.daemon import load_or_create_token
from poolhouse.fleet.launch_secret import LaunchSecret
from poolhouse.fleet.studio_webhooks import WebhookSources
from poolhouse.guard import harm
from poolhouse.guest.store import Store as GuestStore
from poolhouse.isolation import test_fence
from poolhouse.sentinel.member_work import Here
from poolhouse.workspace import harness_ancestry

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import agent_sandbox_profile as profile  # noqa: E402

pytest_plugins = ["node_kit"]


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


def _kept_from_every_agent(machine, tmp_path, secret_file):
    """``secret_file`` is refused by the sandbox profiles, the file tools' rules, the guards, the fence and the sentinel."""
    layout, _ = machine
    assert secret_file.is_file()
    settings = profile.claude_settings(layout)
    for files in (settings["sandbox"]["filesystem"], profile.srt_settings(layout)["filesystem"]):
        for kind in ("denyRead", "denyWrite"):
            assert any(secret_file.is_relative_to(denied) for denied in files[kind]), kind
    assert secretpaths.path_hit(str(secret_file)) and harm.protected(str(secret_file))
    assert Here.at(layout.state).secret(str(secret_file))
    assert any(secret_file.is_relative_to(closed) for closed in test_fence._credentials())
    environ = {"HOME": str(layout.home), "POOLHOUSE_HOME": str(layout.state)}
    assert protectedwrites.refusal(f"cat {secret_file}", str(tmp_path), lambda _: "", environ)
    assert protectedwrites.tool_refusal("Read", {"file_path": str(secret_file)}, cwd=str(tmp_path), environ=environ)


@pytest.mark.skipif(os.name == "nt", reason="needs POSIX file permissions")
def test_no_agent_reads_the_record_that_can_stop_the_daemon(machine, tmp_path):
    """Its holder asks the running daemon to stop for a replacement."""
    layout, _ = machine
    root = layout.state / home.DAEMON
    root.mkdir(exist_ok=True)
    control = daemon_control.Control(root, 8770, lambda: True, None, lambda: None)
    _kept_from_every_agent(machine, tmp_path, control.path)


def test_no_agent_reads_the_key_the_daemon_proves_itself_with(machine, tmp_path):
    layout, _ = machine
    root = layout.state / home.DAEMON
    root.mkdir(exist_ok=True)
    app_identity.secret(root)
    _kept_from_every_agent(machine, tmp_path, root / app_identity.PROOF_KEY_FILE)


@pytest.mark.skipif(os.name == "nt", reason="needs POSIX file permissions")
def test_no_agent_reads_a_webhook_source_s_signing_key(machine, tmp_path):
    layout, _ = machine
    daemon = layout.state / home.DAEMON
    daemon.mkdir(exist_ok=True)
    authority = studio_stream_service.authority_root(SimpleNamespace(root=daemon))
    authority.mkdir(mode=0o700)
    sources = WebhookSources(authority, current=None, admit=None, configure=lambda *_: True)
    sources.register({"scope": "s"}, "a" * 32, "b" * 32)
    keys = list(authority.rglob("a" * 32 + ".json"))
    assert len(keys) == 1
    _kept_from_every_agent(machine, tmp_path, keys[0])


def test_no_agent_reads_this_computer_s_guest_key(machine, tmp_path):
    layout, _ = machine
    _kept_from_every_agent(machine, tmp_path, GuestStore().identity().keyfile)
    read = [Path(each) for each in profile.deny_read(layout)]
    for name in ("guest/endpoints/8771", "guest/computers.json"):  # what says whether an address is another person's computer
        assert not any((layout.state / name).is_relative_to(denied) for denied in read), name


@pytest.mark.skipif(os.name == "nt", reason="needs POSIX file permissions")
def test_no_agent_reads_the_keys_the_node_writes_beside_its_socket(workspace_node, tmp_path, monkeypatch):
    """A node with no keystore keeps its device key as a plain file, and every node keeps the key of its phone endpoint and the one a
    member call is shown with."""
    state = workspace_node.state.parent
    account = tmp_path.resolve() / "home"
    account.mkdir()
    monkeypatch.setenv("HOME", str(account))
    monkeypatch.setenv("POOLHOUSE_HOME", str(state))
    machine = profile.Layout(home=account, state=state, primary=tmp_path / "checkout"), None
    assert len(bytes.fromhex((workspace_node.state / "device.key").read_text())) == 32, "a key, not the note of one kept elsewhere"
    for name in ("device.key", "phone.key", "relay.key"):
        _kept_from_every_agent(machine, tmp_path, workspace_node.state / name)


@pytest.mark.skipif(os.name == "nt", reason="needs POSIX file permissions")
def test_no_agent_reads_a_device_key_kept_sealed(machine, tmp_path, monkeypatch):
    layout, _ = machine
    node = layout.state / "node"
    ready = keystore.Keystore(directory=tmp_path / "ready", wires=keystore.Wires(interactive=lambda: True))
    ready.provision()
    node.mkdir(mode=0o700)
    node_key.release(node, ks=ready)
    _kept_from_every_agent(machine, tmp_path, node / "device.key.wrapped")
    absent = keystore.Keystore(directory=tmp_path / "absent", wires=keystore.Wires(interactive=lambda: False))
    monkeypatch.setenv(node_key.PASSPHRASE_ENV, "a test passphrase")
    (node / "other").mkdir(mode=0o700)
    node_key.release(node / "other", ks=absent)
    (node / "other" / "device.key.enc").rename(node / "device.key.enc")
    _kept_from_every_agent(machine, tmp_path, node / "device.key.enc")


@pytest.mark.skipif(os.name == "nt", reason="the registration is the WSL daemon's, a POSIX process")
def test_no_agent_reads_the_token_of_the_windows_network_bridge(machine, tmp_path, monkeypatch):
    layout, _ = machine
    monkeypatch.setenv(wsl_registration.ENV, json.dumps({"address": ["127.0.0.1", 8771], "token": "a" * 64}))
    with wsl_registration.registered():
        _kept_from_every_agent(machine, tmp_path, layout.state / "runtime" / "windows-network.json")


def test_a_walk_asks_where_the_state_folders_lead_once_and_a_name_alone_never(tmp_path, monkeypatch):
    tree = tmp_path / "tree"
    tree.mkdir()
    for number in range(20):
        (tree / f"file{number}").write_text("x")
    asked: list[str] = []
    monkeypatch.setattr(secretpaths.pathlook, "real", lambda path: asked.append(str(path)) or str(path))
    assert secretpaths.name_hit("src/module.py") == "" and asked == []
    assert secretpaths.tree_hit(tree) is None
    assert 1 <= len(asked) <= 2, "one for each state folder, whatever the tree holds"


def test_a_sandboxed_command_reads_neither_the_local_user_s_proof_nor_the_pool_keys(machine):
    layout, _ = machine
    settings = profile.claude_settings(layout)
    closed = (layout.state / "person" / "ui.secret", layout.state / "person" / "pools" / ("c" * 32) / "signing.json")
    for files in (settings["sandbox"]["filesystem"], profile.srt_settings(layout)["filesystem"]):
        for path in closed:
            assert any(path.is_relative_to(denied) for denied in files["denyRead"]), path
        assert not any(harness_ancestry.path().is_relative_to(denied) for denied in files["denyRead"])
    for path in (layout.state / "person" / "ui.secret", layout.state / "person" / "pools"):
        assert f"Read(/{path})" in settings["permissions"]["deny"], path


@pytest.mark.skipif(os.name == "nt", reason="needs POSIX file permissions")
def test_pool_keys_a_process_may_not_read_are_said_to_be_unreadable(tmp_path):
    keys = PoolKeys(tmp_path, None, "")
    assert keys.find({"d" * 64}) is None, "no key was made here"
    held = tmp_path / "person" / "pools"
    held.mkdir(parents=True)
    held.chmod(0o000)
    try:
        with pytest.raises(PermissionError):
            keys.find({"d" * 64})
        assert keys.find(set()) is None, "a pool that lists no key has none to read"
    finally:
        held.chmod(0o700)


@pytest.mark.skipif(os.name == "nt", reason="needs POSIX file permissions")
def test_a_status_that_may_not_read_the_launcher_record_still_asks_the_port(tmp_path):
    """A sandboxed `poolhouse runtime status`: the record is closed to it, the port's answer is not."""
    assert not daemon_control.controlled(tmp_path, 8770), "no daemon of this root ever published one"
    daemon_control.Control(tmp_path, 8770, lambda: True, None, lambda: None)
    closed = tmp_path / "launcher-control"
    closed.chmod(0o000)
    try:
        said = daemon_control.controlled(tmp_path, 8770)
    finally:
        closed.chmod(0o700)
    assert said


@pytest.fixture
def linked(tmp_path, monkeypatch):
    """The default state folder as a link to another place, with `POOLHOUSE_HOME` unset: the account, and the folder it leads to."""
    account, kept = tmp_path.resolve() / "home", tmp_path.resolve() / "elsewhere"
    account.mkdir()
    (kept / "person").mkdir(parents=True)
    try:
        (account / ".poolhouse").symlink_to(kept, target_is_directory=True)
    except OSError:
        pytest.skip("this account cannot make a link")
    monkeypatch.setenv("HOME", str(account))
    monkeypatch.setenv("USERPROFILE", str(account))
    monkeypatch.delenv("POOLHOUSE_HOME", raising=False)
    return account, kept


def test_the_edit_guard_refuses_a_linked_state_folder_named_by_where_it_leads(linked, tmp_path):
    _, kept = linked
    event = {"tool_name": "Write", "tool_input": {"file_path": str(kept / "person" / "ui.secret"), "content": "x"}, "cwd": str(tmp_path)}
    ran = subprocess.run([sys.executable, str(ROOT / "scripts" / "hooks" / "claude-edit-guard")], input=json.dumps(event),
                         capture_output=True, text=True, timeout=60)
    assert ran.returncode == 2, ran.stderr


def test_the_rules_and_the_file_list_keep_a_linked_state_folder_by_where_it_leads(linked, tmp_path):
    _, kept = linked
    held = kept / "person" / "ui.secret"
    held.write_text("x")
    assert protectedwrites.tool_refusal("Read", {"file_path": str(held)}, cwd=str(tmp_path))
    assert protectedwrites.refusal(f"cat {held}", str(tmp_path), lambda _: "")
    assert secretpaths.path_hit(str(held)), "the file tools' list"
