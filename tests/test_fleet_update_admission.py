import contextlib
import threading
from types import SimpleNamespace

import pytest

from poolhouse.fleet import releases, updates
from poolhouse.fleet.daemon import DaemonRuntime
from poolhouse.fleet.setup_queue import Jobs
from poolhouse.hub import uploads
from poolhouse.lock import only_one

OLD, NEW = "1" * 40, "2" * 40


def candidate(monkeypatch, tmp_path):
    """Only an owned temp download; production update logic runs."""
    monkeypatch.setattr(updates, "running_path", lambda: tmp_path / "app")
    monkeypatch.setattr(updates, "current_version", lambda: "1.0.0")
    monkeypatch.setattr(releases, "check", lambda: releases.Release("2.0.0", "", "", ({"name": "app.zip"},), 0))
    monkeypatch.setattr(releases, "asset_for", lambda release: release.assets[0])
    monkeypatch.setattr(releases, "download_release", lambda release, asset, directory: tmp_path / "app.zip")
    monkeypatch.setattr(updates, "_installed_commit", lambda: OLD)


def test_update_holds_admission_through_restart(tmp_path, monkeypatch):
    jobs = Jobs(tmp_path)
    entered, release = threading.Event(), threading.Event()
    calls = []

    def install(*args, **kwargs):
        entered.set()
        assert release.wait(5)
        calls.append('installed')

    def rejected():
        with pytest.raises(ValueError, match='runtime update'):
            jobs.start('libraries', {}, lambda progress: calls.append('orphan'))
        return True

    def restart():
        assert rejected()
        calls.append('restarted')
        return True

    def admission(ready=lambda: True):
        return only_one(tmp_path / 'runtime-install.lock', wait=False)
    candidate(monkeypatch, tmp_path)
    monkeypatch.setattr(releases, 'install', install)
    thread = releases.watch(wanted=lambda: True, idle=lambda: not jobs.active(), restart=restart,
                            admission=admission, every=0, first_after_s=0, rounds=1)
    assert entered.wait(5)
    assert rejected()
    assert not jobs.all()
    release.set()
    thread.join(5)
    assert not thread.is_alive()
    assert calls == ['installed', 'restarted']


def test_queued_jobs_prevent_update_and_admit_more_jobs(tmp_path, monkeypatch):
    jobs = Jobs(tmp_path)
    entered, release = threading.Event(), threading.Event()

    def install(progress):
        entered.set()
        assert release.wait(5)
        return {}

    jobs.start('libraries', {'add': 'one'}, install)
    assert entered.wait(5)
    second = jobs.start('libraries', {'add': 'two'}, lambda progress: {})
    assert second['state'] == 'queued'
    calls = []
    monkeypatch.setattr(releases, 'apply_if_newer', lambda **kwargs: calls.append('release'))
    def admission(ready=lambda: True):
        return only_one(tmp_path / 'runtime-install.lock', wait=False)
    thread = releases.watch(wanted=lambda: True, idle=lambda: not jobs.active(), admission=admission,
                            every=0, first_after_s=0, rounds=1)
    thread.join(5)
    assert not calls
    release.set()
    jobs._worker.join(5)
    assert not jobs.active()


def test_daemon_wires_shared_update_admission(tmp_path, monkeypatch):
    daemon = object.__new__(DaemonRuntime)
    daemon.root = tmp_path
    daemon.settings = SimpleNamespace(auto_update=True, setup_done=False)
    daemon.port = 8770
    daemon.httpd = SimpleNamespace(shutdown=lambda: None)
    daemon.runner = SimpleNamespace(status=lambda: {'busy': False, 'queued': 0})
    daemon.downloads = SimpleNamespace(active=lambda: [])
    daemon.interface = None
    daemon.web = True
    daemon.initial_setup = True
    daemon.bench_host = SimpleNamespace(measuring=lambda: False)
    daemon.serving = SimpleNamespace(live=lambda: [])
    daemon.environment = SimpleNamespace()
    daemon.managed_alignment = SimpleNamespace(start=lambda *a: None)
    daemon.keepers = ()
    monkeypatch.setattr("poolhouse.fleet.managed_alignment.idle", lambda *a: contextlib.nullcontext())
    monkeypatch.setattr(updates, 'checkout_here', lambda: tmp_path)
    captured = {}
    monkeypatch.setattr(releases, 'watch', lambda **kwargs: captured.update(kwargs))
    daemon.announcer = lambda boards: 'the handed-in notice'
    uploads_watched = []
    monkeypatch.setattr(uploads, 'watch', uploads_watched.append)
    daemon.updates()
    assert uploads_watched == ['the handed-in notice'], 'the daily model upload check starts with the daemon'
    assert not captured['idle']()
    daemon.settings.setup_done = True
    assert captured['idle']()
    admission = captured['admission']
    with admission(), pytest.raises(ValueError, match='runtime update'):
        Jobs(tmp_path).start('libraries', {}, lambda progress: {})
    daemon.initial_setup = False
    daemon.settings.setup_done = False
    assert captured['idle']()


def test_update_defers_when_admission_is_held(tmp_path, monkeypatch):
    calls = []
    candidate(monkeypatch, tmp_path)
    monkeypatch.setattr(releases, 'install', lambda *a, **k: calls.append('release'))

    def admission(ready=lambda: True):
        return only_one(tmp_path / 'runtime-install.lock', wait=False)

    with admission():
        thread = releases.watch(wanted=lambda: True, idle=lambda: True, admission=admission, every=0, first_after_s=0, rounds=1)
        thread.join(5)
        assert not thread.is_alive()
    assert not calls


@pytest.mark.parametrize('kind', ['follow', 'disabled', 'release'])
def test_unchanged_or_disabled_poll_never_enters_destructive_admission(tmp_path, monkeypatch, kind):
    candidate(monkeypatch, tmp_path)
    calls = []

    @contextlib.contextmanager
    def admission(ready=lambda: True):
        calls.append('retire warm broker')
        yield

    if kind == 'follow':
        monkeypatch.setattr(updates, 'selected_commit', lambda: OLD)
        thread = updates.follow_runtime(in_the_way=lambda: '', admission=admission, every=0, first_after_s=0, rounds=1)
    else:
        monkeypatch.setattr(releases, 'check', lambda: releases.Release('1.0.0', '', '', (), 0))
        thread = releases.watch(wanted=lambda: kind != 'disabled', idle=lambda: True,
                                admission=admission, every=0, first_after_s=0, rounds=1)
    thread.join(5)
    assert not thread.is_alive()
    assert calls == []


@pytest.mark.parametrize('raced', [False, True])
def test_changed_selected_runtime_enters_once_and_rechecks_target(tmp_path, monkeypatch, raced):
    candidate(monkeypatch, tmp_path)
    chosen, calls = [NEW], []
    monkeypatch.setattr(updates, 'selected_commit', lambda: chosen[0])
    monkeypatch.setattr(updates, 'restart_after_update', lambda: calls.append('restart') or 'restarted')

    @contextlib.contextmanager
    def admission(ready=lambda: True):
        calls.append('enter')
        if raced:
            chosen[0] = OLD
        yield
        calls.append('leave')

    thread = updates.follow_runtime(in_the_way=lambda: '', admission=admission, every=0, first_after_s=0, retry_after_s=0, rounds=1)
    thread.join(5)
    assert not thread.is_alive()
    assert calls == (['enter', 'leave'] if raced else ['enter', 'restart', 'leave'])


@pytest.mark.parametrize('race', ['wanted', 'version', 'path'])
def test_release_preparation_race_never_admits_or_installs(tmp_path, monkeypatch, race):
    candidate(monkeypatch, tmp_path)
    ready = [True]
    calls = []

    def download(*args):
        if race == 'wanted':
            ready[0] = False
        elif race == 'version':
            monkeypatch.setattr(updates, 'current_version', lambda: '2.0.0')
        else:
            monkeypatch.setattr(updates, 'running_path', lambda: tmp_path / 'other')
        return tmp_path / 'app.zip'

    monkeypatch.setattr(releases, 'download_release', download)
    monkeypatch.setattr(releases, 'install', lambda *a, **k: calls.append('install'))
    result = releases.apply_if_newer(admission=lambda: calls.append('admit'), ready=lambda: ready[0])
    assert not result['installed'] and calls == []


@pytest.mark.parametrize('kind', ['follow', 'release'])
def test_actual_code_admission_rechecks_after_lock_before_retiring_broker(tmp_path, monkeypatch, kind):
    from poolhouse.fleet import managed_alignment

    candidate(monkeypatch, tmp_path)
    chosen, wanted, calls = [NEW], [True], []
    monkeypatch.setattr(updates, 'selected_commit', lambda: chosen[0])
    monkeypatch.setattr(updates, 'restart_after_update', lambda: calls.append('restart'))
    monkeypatch.setattr(releases, 'install', lambda *a, **k: calls.append('install'))

    @contextlib.contextmanager
    def lock():
        calls.append('lock')
        chosen[0] = OLD
        wanted[0] = False
        yield

    @contextlib.contextmanager
    def drain(*args):
        calls.append('drain')
        yield

    monkeypatch.setattr(managed_alignment, 'idle', drain)
    daemon = SimpleNamespace(update_admission=lock, environment=object(), nothing_running=lambda: True)
    def admission(ready):
        return managed_alignment.code_update_admission(daemon, ready)
    if kind == 'follow':
        thread = updates.follow_runtime(in_the_way=lambda: '', admission=admission, every=0, first_after_s=0, retry_after_s=0, rounds=1)
    else:
        thread = releases.watch(wanted=lambda: wanted[0], idle=lambda: True,
                                admission=admission, every=0, first_after_s=0, rounds=1)
    thread.join(5)
    assert not thread.is_alive()
    assert calls == ['lock']
