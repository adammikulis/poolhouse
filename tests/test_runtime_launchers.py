"""Owned runtime launcher boundaries; no tool's settings file is rewritten."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from poolhouse import home, runtime, runtime_cli, runtime_deploy, runtime_launchers, runtime_store
from tests.kit import launchers


@pytest.fixture
def chosen(tmp_path, monkeypatch):
    value = runtime.Runtime(tmp_path / "prefix", "a" * 40, "0.2.2", runtime.identity())
    monkeypatch.setattr(runtime, "selected", lambda: value)
    monkeypatch.setattr(runtime, "verify", lambda row: row)
    return value


def test_regular_owned_console_gateway_executes_selected_python_with_literal_arguments(tmp_path, chosen):
    target = tmp_path / "poolhouse-workspace"
    target.write_text("old")
    target.chmod(0o755)
    chosen.python.parent.mkdir(parents=True)
    (chosen.prefix / "lib" / "python3.13" / "site-packages" / "poolhouse").mkdir(parents=True)
    (chosen.prefix / "lib" / "python3.13" / "site-packages" / "poolhouse" / "__init__.py").write_text("")
    chosen.python.write_text("#!/usr/bin/env python3\nimport json,sys,os\nprint(json.dumps([sys.argv[1:],os.environ.get('PYTHONPATH')]))\n")
    chosen.python.chmod(0o700)
    runtime.gateway(target, "poolhouse.workspace.cli", "main")
    arguments = ["inbox", "--label", "literal $(echo unsafe)"]
    done = subprocess.run([sys.executable, str(target), *arguments], capture_output=True,
                          text=True, check=True, env={**os.environ, "PYTHONPATH": "hostile-source"})
    argv, source = json.loads(done.stdout)
    assert argv[0] == "-I" and argv[-3:] == arguments and source is None
    assert "poolhouse.workspace.cli" in argv[2]
    assert "sys.argv[0]='poolhouse-workspace'" in argv[2]


def test_console_preflight_rejects_symlinks_and_foreign_owners_before_writing(tmp_path, chosen, monkeypatch):
    first = tmp_path / "poolhouse"
    first.write_text("original")
    victim = tmp_path / "victim"
    victim.write_text("untouched")
    (tmp_path / "poolhouse-workspace").symlink_to(victim)
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: SimpleNamespace(
        returncode=0, stdout=json.dumps({"poolhouse": "poolhouse.cli:main", "poolhouse-workspace": "poolhouse.workspace.cli:main"})))
    with pytest.raises(OSError, match="symbolic"):
        runtime_launchers.install(tmp_path)
    assert first.read_text() == "original" and victim.read_text() == "untouched"
    (tmp_path / "poolhouse-workspace").unlink()
    monkeypatch.setattr(os, "getuid", lambda: first.stat().st_uid + 1)
    with pytest.raises(OSError, match="account"):
        runtime_launchers.install(tmp_path)
    assert first.read_text() == "original"


@pytest.mark.parametrize("value", ["os:system", "poolhouse.cli:main;echo", "poolhouse.cli:main.extra"])
def test_console_metadata_refuses_foreign_or_executable_entrypoints(tmp_path, chosen, monkeypatch, value):
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: SimpleNamespace(
        returncode=0, stdout=json.dumps({"poolhouse": value})))
    with pytest.raises(ValueError, match="belong"):
        runtime_launchers.install(tmp_path)
    assert not (tmp_path / "poolhouse").exists()


def test_default_launcher_layout_ignores_an_old_shared_interpreter_directory(tmp_path, monkeypatch):
    monkeypatch.setenv("POOLHOUSE_HOME", str(tmp_path / "state"))
    foreign = tmp_path / "shared-python" / "bin"
    runtime_store.write_state({"launchers": str(foreign)})
    assert runtime_cli._launchers("") == home.state("bin")


def test_no_launcher_code_rewrites_a_tools_settings_file():
    assert [name for name in ("claude_hooks", "codex_hooks", "hook_command") if hasattr(runtime_launchers, name)] == []


@pytest.fixture
def commands(tmp_path, chosen, monkeypatch):
    """A launcher folder holding an older build's two commands, and a selected runtime that ships newer ones."""
    folder = tmp_path / "bin"
    folder.mkdir()
    suffix = ".exe" if os.name == "nt" else ""
    entries = {"poolhouse": "poolhouse.cli:main", "poolhouse-traind": "poolhouse.cli.daemon:main"}
    monkeypatch.setattr(runtime_launchers, "entrypoints", lambda _chosen: entries)
    chosen.python.parent.mkdir(parents=True)
    targets = [folder / (name + suffix) for name in entries]
    for target in targets:
        (chosen.python.parent / target.name).write_bytes(b"new " + target.name.encode())
        target.write_bytes(b"old " + target.name.encode())
    if os.name == "nt":   # a launcher is its account's alone to change (`runtime_launchers.owned`)
        for each in [*targets, *chosen.python.parent.iterdir()]:
            runtime.protect(each)
    return targets


@pytest.fixture
def running_command(commands):
    """The second command replaced by a real program that is running: Windows refuses to overwrite or delete its file."""
    target = commands[1]
    shutil.copyfile(Path(os.environ["SYSTEMROOT"]) / "System32" / "PING.EXE", target)
    process = subprocess.Popen([str(target), "-n", "120", "127.0.0.1"], stdout=subprocess.DEVNULL)
    yield target, process
    process.kill()
    process.wait()


@pytest.mark.skipif(os.name != "nt", reason="only Windows locks the file of a running program")
def test_install_replaces_a_launcher_that_is_running_and_removes_the_old_one_once_it_ends(commands, running_command):
    target, process = running_command
    runtime_launchers.install(target.parent)
    assert [each.read_bytes() for each in commands] == [b"new " + each.name.encode() for each in commands]
    assert process.poll() is None, "the running program is left running"
    assert len(list(target.parent.glob(".poolhouse*"))) == 1, "only the running program's old file is kept"
    assert sorted(target.parent.glob("poolhouse*")) == sorted(commands), "a moved-aside file is no command's"
    process.kill()
    process.wait()
    runtime_launchers.install(target.parent)
    assert list(target.parent.glob(".poolhouse*")) == []


@pytest.mark.skipif(os.name != "nt", reason="only Windows locks the file of a running program")
def test_a_failed_deploy_puts_back_a_launcher_that_is_running(running_command):
    target, _process = running_command
    runtime_deploy._restore(target.parent, {target: (b"previous", 0o666)})
    assert target.read_bytes() == b"previous"


def test_an_install_that_fails_partway_leaves_every_launcher_as_it_was(commands, monkeypatch):
    before = {each: each.read_bytes() for each in commands}
    real = runtime_launchers.promote

    def refuse(source, target):
        if Path(target) == commands[1] and Path(source).suffix == ".tmp":
            raise PermissionError("held by another program")
        real(source, target)

    monkeypatch.setattr(runtime_launchers, "promote", refuse)
    with pytest.raises(PermissionError, match="held"):
        runtime_launchers.install(commands[0].parent)
    assert {each: each.read_bytes() for each in commands} == before
    assert sorted(commands[0].parent.iterdir()) == sorted(commands), "no staged or moved-aside file is left"


def _refusing(monkeypatch, refused):
    real = runtime_launchers.promote

    def step(source, target):
        if refused(Path(source), Path(target)):
            raise PermissionError("held by another program")
        real(source, target)

    monkeypatch.setattr(runtime_launchers, "promote", step)


def test_an_old_copy_that_could_not_be_put_back_is_kept_and_the_next_run_restores_it(commands, monkeypatch):
    first, second = commands

    def refused(source, target):   # the second change fails, and so does putting the first back
        return (target == second and source.suffix == ".tmp") or (target == first and source.suffix == ".retired")

    with monkeypatch.context() as patched:
        _refusing(patched, refused)
        patched.setattr("time.sleep", lambda _seconds: None)
        with pytest.raises(PermissionError, match="held"):
            runtime_launchers.install(first.parent)
    assert any(each.read_bytes() == b"old " + first.name.encode() for each in first.parent.iterdir()), "the only old copy is kept"
    assert second.read_bytes() == b"old " + second.name.encode()
    if os.name == "nt":   # elsewhere the new one stays in place, so no command is missing
        assert not first.exists()
        assert runtime_launchers.repair(first.parent) == [first.name]
        assert first.read_bytes() == b"old " + first.name.encode()


def test_putting_a_launcher_back_is_tried_again_while_it_is_held(commands, monkeypatch):
    first, second = commands
    holds = [2]

    def refused(source, target):
        if target == second and source.suffix == ".tmp":
            return True
        if target == first and source.suffix == ".retired" and holds[0]:
            holds[0] -= 1
            return True
        return False

    _refusing(monkeypatch, refused)
    monkeypatch.setattr("time.sleep", lambda _seconds: None)
    with pytest.raises(PermissionError):
        runtime_launchers.install(first.parent)
    assert [each.read_bytes() for each in commands] == [b"old " + each.name.encode() for each in commands]


def test_an_ensure_puts_back_the_command_a_killed_swap_left_missing(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("POOLHOUSE_HOME", str(tmp_path / "state"))
    folder = runtime_launchers.directory()
    folder.mkdir(parents=True)
    kept = folder / f".poolhouse.{'a' * 32}.retired"   # killed after the old one was moved aside
    kept.write_bytes(b"old")
    if os.name == "nt":
        runtime.protect(kept)
    monkeypatch.setattr(runtime_cli, "_updated", lambda _args: 0)
    monkeypatch.setattr(runtime_cli, "_repair_checkout_environments", lambda _args: None)
    assert runtime_cli._ensure(SimpleNamespace(hook_refresh=False, automatic_from="")) == 0
    assert (folder / "poolhouse").read_bytes() == b"old" and "put back the launcher poolhouse" in capsys.readouterr().out


def test_only_this_accounts_moved_aside_launchers_are_swept(commands, monkeypatch):
    folder = commands[0].parent
    foreign, other = folder / f".{commands[0].name}.{'b' * 32}.retired", folder / ".poolhouse-notes.retired"
    for each in (foreign, other):
        each.write_bytes(b"not ours")
    real = runtime_launchers.owned

    def owned(path):
        if path == foreign:
            raise OSError("belongs to another user")
        real(path)

    monkeypatch.setattr(runtime_launchers, "owned", owned)
    runtime_launchers.install(folder)
    assert foreign.read_bytes() == other.read_bytes() == b"not ours"


@pytest.mark.skipif(os.name != "nt", reason="only Windows refuses to rename a file a process holds open")
def test_a_running_console_command_does_not_hold_its_own_launcher(tmp_path):
    runtime.protect(tmp_path)
    with launchers.running(tmp_path, "poolhouse-holding", "poolhouse") as (target, process):
        runtime.protect(target)
        new = tmp_path / "new.tmp"
        new.write_bytes(b"MZ new")
        runtime.protect(new)
        runtime_launchers.replace_files({target: new})
        assert process.poll() is None and target.read_bytes() == b"MZ new"
