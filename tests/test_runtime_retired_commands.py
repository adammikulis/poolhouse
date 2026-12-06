"""Retiring owned command artifacts never removes another program or an active runtime."""

import os

import pytest

from poolhouse import runtime, runtime_bridges, runtime_launchers


@pytest.fixture
def versions(tmp_path, monkeypatch):
    old = runtime.Runtime(tmp_path / "old", "a" * 40, "0", runtime.identity())
    new = runtime.Runtime(tmp_path / "new", "b" * 40, "0", runtime.identity())
    old_entries = {"poolhouse-agent": "poolhouse.harness:main", "poolhouse-delegate": "poolhouse.delegate:main"}
    new_entries = {"poolhouse-agent": "poolhouse.agent_tasks:main"}
    monkeypatch.setattr(runtime, "available", lambda: old)
    monkeypatch.setattr(runtime, "verify", lambda chosen: chosen)
    monkeypatch.setattr(runtime_launchers, "entrypoints", lambda chosen: old_entries if chosen == old else new_entries)
    directory = tmp_path / "commands"
    directory.mkdir()
    runtime.protect(directory)
    suffix = ".exe" if os.name == "nt" else ""
    for chosen, entries in ((old, old_entries), (new, new_entries)):
        chosen.python.parent.mkdir(parents=True)
        for name in entries:
            source = chosen.python.parent / (name + suffix)
            source.write_bytes(f"PLUMBING executable {chosen.commit} {name}".encode())
            runtime.protect(source)
    target = directory / ("poolhouse-delegate" + suffix)
    if os.name == "nt":
        target.write_bytes((old.python.parent / target.name).read_bytes())
        runtime.protect(target)
    else:
        runtime.write_launcher(target, "poolhouse.delegate", "main", old, follow_selection=True)
    return directory, target, old, new


def test_install_removes_only_the_exact_retired_owned_launcher(versions):
    directory, target, old, new = versions
    original = (old.python.parent / target.name).read_bytes()
    runtime_launchers.install(directory, new)
    assert not target.exists()
    assert (old.python.parent / target.name).read_bytes() == original
    assert (directory / ("poolhouse-agent.exe" if os.name == "nt" else "poolhouse-agent")).is_file()


def test_a_foreign_file_with_the_retired_command_name_is_preserved(versions):
    directory, target, _old, new = versions
    target.write_bytes(b"another program owns this file")
    runtime_launchers.install(directory, new)
    assert target.read_bytes() == b"another program owns this file"


def test_another_writer_replacing_the_retired_launcher_is_preserved(versions, monkeypatch):
    directory, target, _old, new = versions
    real_owned, checks = runtime_launchers.owned, []

    def replaced(path):
        if path == target:
            checks.append(path)
            if len(checks) == 2:
                path.write_bytes(b"foreign replacement from another writer")
        real_owned(path)

    monkeypatch.setattr(runtime_launchers, "owned", replaced)
    runtime_launchers.install(directory, new)
    assert target.read_bytes() == b"foreign replacement from another writer"


def test_installing_into_an_immutable_old_runtime_does_not_retire_it(versions):
    _directory, _target, old, _new = versions
    target = old.python.parent / ("poolhouse-delegate.exe" if os.name == "nt" else "poolhouse-delegate")
    original = target.read_bytes()
    runtime_launchers._retire(old.python.parent, old, {"poolhouse-delegate": "poolhouse.delegate:main"})
    assert target.read_bytes() == original


@pytest.mark.skipif(os.name == "nt", reason="shared shell command bridges are POSIX only")
def test_retired_bridge_is_removed_and_restored_if_publication_fails(tmp_path):
    target = tmp_path / "poolhouse-delegate"
    target.write_bytes(b'#!/bin/sh\nexec /owned/poolhouse-delegate "$@"\n')
    target.chmod(0o700)
    original = target.read_bytes()
    expected = {target: None}
    previous = runtime_bridges.snapshot(expected)
    runtime_bridges.install(expected, previous)
    assert not target.exists()
    runtime_bridges.restore(previous, expected)
    assert target.read_bytes() == original


def _older_template(target, module, function, chosen):
    """A launcher an earlier template wrote: the same command, a body no current template reproduces byte for byte."""
    runtime.write_launcher(target, module, function, chosen, follow_selection=True)
    body = target.read_bytes()
    assert b"< 60" in body
    target.write_bytes(body.replace(b"< 60", b"< 30"))
    target.chmod(0o700)


@pytest.mark.skipif(os.name == "nt", reason="the Windows launchers are copies of the runtime's own executables")
def test_a_launcher_of_a_command_removed_long_ago_is_retired_whatever_template_wrote_it(versions):
    """`poolhouse-bench` stayed in the installed bin folder for weeks after the wheel stopped holding the bench: it was
    written by an earlier template and named by no runtime still current, so only the previous runtime's own body was ever
    retired, and the command died with `No module named 'poolhouse.bench'`."""
    directory, target, old, new = versions
    ancient = directory / "poolhouse-bench"
    _older_template(ancient, "poolhouse.bench.run", "main", old)
    assert runtime_launchers.managed_target(ancient) == "poolhouse.bench.run:main"
    runtime_launchers.install(directory, new)
    assert not ancient.exists()
    assert not target.exists()
    assert (directory / "poolhouse-agent").is_file()


@pytest.mark.skipif(os.name == "nt", reason="the Windows launchers are copies of the runtime's own executables")
def test_a_file_that_only_mentions_a_launcher_is_not_one(versions):
    directory, _target, _old, new = versions
    for name, body in (("poolhouse-bench", b"#!/bin/sh\necho no usable poolhouse runtime\n"),
                       ("poolhouse-world", b"#!/usr/bin/env -S python3 -I -S\nprint('mine')\n")):
        (directory / name).write_bytes(body)
        (directory / name).chmod(0o700)
    runtime_launchers.install(directory, new)
    assert (directory / "poolhouse-bench").read_bytes().startswith(b"#!/bin/sh")
    assert (directory / "poolhouse-world").read_bytes().endswith(b"print('mine')\n")


@pytest.mark.skipif(os.name == "nt", reason="shared shell command bridges are POSIX only")
def test_the_bridge_of_a_long_retired_command_is_planned_for_removal(versions, monkeypatch, tmp_path):
    directory, _target, old, _new = versions
    ancient = directory / "poolhouse-bench"
    _older_template(ancient, "poolhouse.bench.run", "main", old)
    bridges = tmp_path / ".local" / "bin"
    bridges.mkdir(parents=True)
    bridge = bridges / "poolhouse-bench"
    bridge.write_bytes(runtime_bridges._body(ancient))
    bridge.chmod(0o700)
    monkeypatch.setattr(runtime_launchers, "directory", lambda: directory)
    monkeypatch.setattr(runtime_bridges, "declared", lambda checkout, commit: {"poolhouse-agent": "poolhouse.agent_tasks:main"})
    monkeypatch.setattr(runtime, "directory", lambda: tmp_path / "deep" / "runtimes" / "x")
    monkeypatch.setattr(runtime_bridges.home, "account_roots", lambda: [tmp_path / "deep"])
    monkeypatch.setattr(runtime, "confine_tests", lambda path: None)
    expected = runtime_bridges.planned(tmp_path, "c" * 40, directory)
    assert bridge in expected and expected[bridge] is None
