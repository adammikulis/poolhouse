"""The session guard over the real poolhouse cache."""

from __future__ import annotations

import errno
import json
import os
import shutil
import socket
import sys
import time
import tomllib
from pathlib import Path
from types import SimpleNamespace

import psutil
import pytest
import real_node_guard
from conftest import link_or_copy

from poolhouse.accountroots import account_roots
from tests.kit import attribution
from tests.kit.attribution import changed_files, file_mtimes, truncated_logs

LOG = "llama-server-8080.log"


def forget_stand_ins():
    """Empty the cache `psutil.process_iter` keeps of process objects, so a stand-in process type made by a test is not served to a later one."""
    if clear := getattr(psutil.process_iter, "cache_clear", None):
        clear()


@pytest.fixture(autouse=True)
def _no_stand_in_process_outlives_its_test():
    yield
    forget_stand_ins()


def test_process_objects_made_from_a_stand_in_type_are_forgotten(monkeypatch):
    forget_stand_ins()
    with monkeypatch.context() as patched:
        patched.setattr(psutil, "Process", lambda pid: SimpleNamespace(pid=pid))
        assert list(psutil.process_iter())
    with pytest.raises(AttributeError):
        list(psutil.process_iter(["pid"]))
    forget_stand_ins()
    assert list(psutil.process_iter(["pid"]))


def test_a_log_that_grew_is_a_live_server():
    assert truncated_logs({LOG: (7, 10)}, {LOG: (7, 99)}) == []


def test_the_same_file_getting_shorter_is_a_truncation():
    assert truncated_logs({LOG: (7, 99)}, {LOG: (7, 10)}) == [LOG]


def test_a_restart_writes_a_new_file_under_the_same_name():
    assert truncated_logs({LOG: (7, 99)}, {LOG: (8, 10)}) == []


def test_a_new_log_is_another_server_starting():
    assert truncated_logs({}, {"llama-server-50085.log": (9, 4096)}) == []


def test_a_log_that_went_away_is_not_a_truncation():
    assert truncated_logs({LOG: (7, 99)}, {}) == []


def test_only_external_keystore_lock_owners_are_excluded(tmp_path, monkeypatch):

    root = tmp_path / "keystore"
    root.mkdir()
    monkeypatch.setattr(attribution, 'ours', lambda entry: entry['owner_pid'] == os.getpid())
    (root / 'state.lock').write_text('12345')
    (root / 'flight.lock').write_text('12345')
    assert file_mtimes(tmp_path) == {}
    (root / 'state.lock').write_text(str(os.getpid()))
    assert changed_files({}, file_mtimes(tmp_path)) == ['keystore/state.lock']
    (root / 'flight.lock').write_text('invalid owner')
    assert set(file_mtimes(tmp_path)) == {'keystore/state.lock', 'keystore/flight.lock'}


def test_keystore_records_keys_and_unknown_locks_remain_guarded(tmp_path):
    root = tmp_path / 'keystore'
    root.mkdir()
    for name in ('state.json', 'master.key', 'credentials.json', 'other.lock'):
        (root / name).write_text('12345')
    assert set(file_mtimes(tmp_path)) == {f'keystore/{name}' for name in
        ('state.json', 'master.key', 'credentials.json', 'other.lock')}


def test_keystore_rate_metadata_distinguishes_test_and_external_writes(tmp_path, monkeypatch):

    root = tmp_path / 'keystore'
    root.mkdir()
    path = root / 'rate.json'
    monkeypatch.setattr(attribution, 'ours', lambda entry: entry['owner_pid'] == os.getpid())
    path.write_text(json.dumps({'writer_pid': 12345, 'reads': [], 'writes': []}))
    assert file_mtimes(tmp_path) == {}
    path.write_text(json.dumps({'writer_pid': os.getpid(), 'reads': [], 'writes': []}))
    assert changed_files({}, file_mtimes(tmp_path)) == ['keystore/rate.json']
    path.write_text(json.dumps({'reads': [], 'writes': []}))
    assert 'keystore/rate.json' in file_mtimes(tmp_path)


def test_keystore_spending_records_actual_pid_without_calling_backend(tmp_path):
    from poolhouse.keystore import Keystore

    held = Keystore(directory=tmp_path / 'ks')
    held._spend('read', 'process provenance')
    record = json.loads((tmp_path / 'ks' / 'rate.json').read_text())
    assert record['writer_pid'] == os.getpid()
    assert record['writer_at'] == record['reads'][-1]


def test_only_live_harness_keys_linked_to_external_worker_are_excluded(tmp_path, monkeypatch):
    from types import SimpleNamespace

    import psutil

    worker = tmp_path / 'workspace' / 'local-agents'
    worker.mkdir(parents=True)
    (worker / 'scout.json').write_text(json.dumps({'pid': 12345, 'process_started': 10.0}))
    key = worker / 'scout-chats' / 'harness' / ('a' * 12) / ('b' * 24) / 'sessions' / ('23456.' + 'c' * 64 + '.key')
    key.parent.mkdir(parents=True)
    key.write_bytes(b'private test session key')
    parent = SimpleNamespace(pid=12345, create_time=lambda: 10.0)
    monkeypatch.setattr(attribution, 'ours', lambda entry: entry['owner_pid'] == os.getpid())
    monkeypatch.setattr(psutil, 'Process', lambda pid: SimpleNamespace(parents=lambda: [parent]))
    assert key.relative_to(tmp_path).as_posix() not in file_mtimes(tmp_path)
    (worker / 'scout.json').write_text(json.dumps({'pid': 12345, 'process_started': 9.0}))
    assert key.relative_to(tmp_path).as_posix() in file_mtimes(tmp_path)
    malformed = key.with_name('23456.bad.key')
    malformed.write_bytes(b'private test session key')
    assert malformed.relative_to(tmp_path).as_posix() in file_mtimes(tmp_path)
    (worker / 'scout.json').write_text(json.dumps({'pid': 12345, 'process_started': 10.0}))
    ours_key = key.with_name(str(os.getpid()) + '.' + 'c' * 64 + '.key')
    ours_key.write_bytes(b'private test session key')
    assert ours_key.relative_to(tmp_path).as_posix() in file_mtimes(tmp_path)


def test_scanner_write_attribution_excludes_only_live_external_registered_process(tmp_path, monkeypatch):
    import psutil

    sentinel = tmp_path / 'sentinel'
    sentinel.mkdir()
    now = time.time()
    payload = {'pid': 12345, 'started': now - 10, 'process_started': now - 20,
               'beat': now, 'interval_s': 60, 'running': True}
    class Process:
        def __init__(self, pid):
            self.pid = pid
        def create_time(self):
            return now - 20
        def is_running(self):
            return True
    monkeypatch.setattr(psutil, 'Process', Process)
    monkeypatch.setattr(attribution, 'ours', lambda entry: entry['owner_pid'] == os.getpid())
    def save():
        (sentinel / 'scanner.json').write_text(json.dumps({'payload': payload}))
        (sentinel / 'scanner.json.prev').write_text(json.dumps({'payload': payload}))
        (sentinel / 'state.lock').write_text(str(payload['pid']))
    save()
    assert file_mtimes(tmp_path) == {}
    payload['pid'] = os.getpid()
    save()
    assert len(file_mtimes(tmp_path)) == 3
    payload.update(pid=12345, process_started=now - 30)
    save()
    assert len(file_mtimes(tmp_path)) == 3
    payload.pop('pid')
    (sentinel / 'scanner.json').write_text(json.dumps({'payload': payload}))
    assert len(file_mtimes(tmp_path)) == 3
    payload.update(pid=12345, process_started=now - 20)
    save()
    monkeypatch.setattr(Process, 'is_running', lambda self: False)
    assert len(file_mtimes(tmp_path)) == 3
    monkeypatch.setattr(Process, 'is_running', lambda self: True)
    monkeypatch.setattr(Process, 'create_time', lambda self: now + 1)
    assert len(file_mtimes(tmp_path)) == 3


def test_board_daemon_files_are_excluded_only_while_an_outside_process_serves_the_root(tmp_path, monkeypatch):
    import psutil

    served = tmp_path / 'traind'
    board = served / 'shared-workspaces' / 'project'
    board.mkdir(parents=True)
    (board / 'board.db').write_text('x')
    (tmp_path / 'other.json').write_text('x')
    argv = {'pid': 12345, 'cmd': ['poolhouse-headless', '--port', '8770', '--root', str(served)]}

    class Process:
        def __init__(self):
            self.pid = argv['pid']
        def cmdline(self):
            return argv['cmd']

    monkeypatch.setattr(psutil, 'process_iter', lambda: [Process()])
    monkeypatch.setattr(attribution, 'ours', lambda entry: entry['owner_pid'] == os.getpid())
    assert set(file_mtimes(tmp_path)) == {'other.json'}
    argv['pid'] = os.getpid()
    assert set(file_mtimes(tmp_path)) == {'other.json', 'traind/shared-workspaces/project/board.db'}
    argv.update(pid=12345, cmd=['poolhouse-headless', '--root', str(tmp_path / 'elsewhere')])
    assert set(file_mtimes(tmp_path)) == {'other.json', 'traind/shared-workspaces/project/board.db'}


def test_workspace_hub_files_written_by_agent_commands_are_not_this_runs(tmp_path):
    (tmp_path / 'workspace-connections.json').write_text('{}')
    lifecycle = tmp_path / 'workspace-remote' / 'host'
    lifecycle.mkdir(parents=True)
    (lifecycle / 'worktree-lifecycle.db').write_text('x')
    (lifecycle / 'secret.key').write_text('x')
    assert set(file_mtimes(tmp_path)) == {'workspace-remote/host/secret.key'}


def test_no_socket_of_a_test_reaches_a_state_root_that_is_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(real_node_guard, "REFUSED", [os.path.realpath(tmp_path)])
    for reach in ("connect", "connect_ex"):   # the refusal comes before the system is asked, so any socket shows it
        with socket.socket() as client, pytest.raises(PermissionError, match="account's own Poolhouse"):
            getattr(client, reach)(str(tmp_path / "node.sock"))


def test_the_account_s_own_state_is_what_the_whole_run_refuses():
    assert [os.path.realpath(account_roots()[0])] == real_node_guard.REFUSED
    assert real_node_guard.inside(str(account_roots()[0] / "node" / "node.sock"))
    assert not real_node_guard.inside(str(Path(os.environ["POOLHOUSE_HOME"]) / "node" / "node.sock"))
    assert socket.socket.connect.__module__ != "_socket", "the refusal is installed on every socket of this process"


def test_a_folder_is_copied_where_the_account_may_not_make_a_link(tmp_path, monkeypatch):
    """Windows without Developer Mode refuses `symlink_to` with WinError 1314: the run goes on with a copy of the folder."""
    source = tmp_path / "extension"
    (source / "fts").mkdir(parents=True)
    (source / "fts" / "fts.lbug_extension").write_bytes(b"machine code")

    def refused(self, target, target_is_directory=False):
        raise OSError(errno.EPERM, "A required privilege is not held by the client", str(target))
    monkeypatch.setattr(Path, "symlink_to", refused)
    link_or_copy(source, tmp_path / "home" / ".lbdb" / "extension")
    copy = tmp_path / "home" / ".lbdb" / "extension"
    assert not copy.is_symlink()
    assert (copy / "fts" / "fts.lbug_extension").read_bytes() == b"machine code"


def test_a_folder_is_linked_where_the_account_may(tmp_path, monkeypatch):
    source = tmp_path / "extension"
    source.mkdir()
    (source / "vector").write_bytes(b"x")
    made = []
    monkeypatch.setattr(Path, "symlink_to", lambda self, target, target_is_directory=False: made.append((self, target, target_is_directory)))
    link_or_copy(source, tmp_path / "home" / ".lbdb" / "extension")
    assert made == [(tmp_path / "home" / ".lbdb" / "extension", source, True)]


@pytest.mark.skipif(sys.platform == "win32", reason="Windows finds no script by a bare name")
def test_every_command_a_test_starts_by_name_runs_this_checkout_and_not_the_installed_runtime():
    root = Path(__file__).resolve().parents[1]
    for name in tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]["scripts"]:
        found = shutil.which(name)
        assert found and str(root / "src") in Path(found).read_text(encoding="utf-8", errors="replace"), f"{name} is {found}"


def test_a_built_engine_is_not_walked_and_what_strata_keeps_beside_it_still_is(tmp_path):
    for rel in ("strata/engine/abc/source.c", "strata/digests.json"):
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text("x")
    assert sorted(file_mtimes(tmp_path)) == ["strata/digests.json"]


def test_a_built_environment_in_the_state_folder_is_not_walked(tmp_path):
    for rel in ("venv/lib/site.py", "node/node-run.json"):
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text("x")
    assert sorted(file_mtimes(tmp_path)) == ["node/node-run.json"]
