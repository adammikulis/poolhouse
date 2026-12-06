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
