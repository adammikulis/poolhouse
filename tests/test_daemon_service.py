"""A replacement daemon is started by the service manager that owns the daemon, so it stays the manager's job afterwards.

No service is touched: the manager is a recording stand-in for `launchctl` and `schtasks` that answers the commands the code issues
(probe, state, start), and the daemon's health is a function. Time is a counter the waits advance, so nothing sleeps.
"""

import argparse
import os
import sys

import pytest

from poolhouse import spawned
from poolhouse.fleet import autostart_ledger, daemon_service, handover, launch
from poolhouse.fleet.autostart_backends import backend_for
from poolhouse.fleet.runtime_paths import default_root

LABEL = "com.poolhouse.traind"
UID = 501
THE_UNITS = ["/Applications/Poolhouse", "-I", "-S", "/Users/x/.poolhouse/bin/poolhouse-traind", "--port=8770"]
"""What the unit's daemon records of how it was started (`daemon_control.launch_of`): the unit's launcher and its port."""
STARTED_BY_HAND = ["/usr/bin/python3", "-I", "-m", "poolhouse.fleet.launch", "--restart", "--no-browser", "--lan", "--port=8770"]


@pytest.fixture(autouse=True)
def the_users_id(monkeypatch):
    """launchd addresses a job by the numeric id of the user, which Windows has none of."""
    monkeypatch.setattr(os, "getuid", lambda: UID, raising=False)


class Manager:
    """PLUMBING ONLY: stands in for launchctl and schtasks. ``loaded`` is the set of unit labels it knows; a start is accepted when
    ``accept``, and leaves the unit not running when ``crashes`` (its process ended at once); the commands issued are kept."""

    def __init__(self, loaded=(LABEL,), accept=True, crashes=False, running=True):
        self.loaded, self.accept, self.crashes, self.running, self.commands = set(loaded), accept, crashes, running, []

    def __call__(self, argv):
        self.commands.append(argv)
        label = argv[3] if argv[0] == "schtasks" else argv[-1].rsplit("/", 1)[-1]
        if argv[:2] in (["launchctl", "print"], ["schtasks", "/Query"]):
            if label not in self.loaded:
                return 113, "not loaded"
            if argv[0] == "schtasks":
                return 0, f'"HOST","x","N/A","Running","Interactive","N/A","{"267009" if self.running else "1"}"' if "/V" in argv else ""
            return 0, f"{label} = {{\n\tstate = {'running' if self.running else 'not running'}\n}}"
        if self.accept and label in self.loaded:
            self.running = not self.crashes
            return 0, ""
        return 1, "refused"

    def starts(self):
        return [c for c in self.commands if c[:2] in (["launchctl", "kickstart"], ["schtasks", "/Run"])]


def clock():
    """A timing whose clock is a counter the waits advance: (timing, the counter)."""
    now = [0.0]
    return daemon_service.Timing(wait_s=120, ask_again_s=3, clock=lambda: now[0], sleep=lambda s: now.__setitem__(0, now[0] + s)), now


def service_on(manager, platform="darwin", timing=None):
    return daemon_service.Service(backend_for(platform, "user", manager), LABEL, timing or clock()[0])


def installed(platform="darwin", **row):
    """The install ledger of the (isolated) home, as `autostart apply` leaves it for the daemon's login unit."""
    ledger = autostart_ledger.read()
    ledger["installed"]["pool-daemon"] = {"scope": "user", "platform": platform, "role": {"label": LABEL}, **row}
    autostart_ledger.write(ledger)


def test_the_unit_owns_only_the_daemon_it_starts(tmp_path):
    installed()
    manager = Manager()
    found = daemon_service.unit_for(8770, default_root(), THE_UNITS, platform="darwin", runner=manager)
    assert found is not None and found.label == LABEL
    assert [f"gui/{UID}/{LABEL}"] == [c[-1] for c in manager.commands]
    for port, root in ((8771, default_root()), (8770, tmp_path / "another-root")):
        asked = Manager()
        assert daemon_service.unit_for(port, root, THE_UNITS, platform="darwin", runner=asked) is None
        assert asked.commands == [], "a daemon the unit does not start is never handed to it"
    assert daemon_service.unit_for(8770, default_root(), THE_UNITS, platform="darwin", runner=Manager(loaded=())) is None
    assert daemon_service.unit_for(8770, default_root(), THE_UNITS, platform="linux", runner=Manager()) is None
    assert daemon_service.unit_for(8770, default_root(), THE_UNITS, platform="win32", runner=Manager()) is None, "installed for another platform"


def test_a_home_that_installed_no_unit_owns_none_and_asks_no_manager():
    manager = Manager()
    assert daemon_service.unit_for(8770, default_root(), THE_UNITS, platform="darwin", runner=manager) is None
    assert daemon_service.unit_for(8770, default_root(), THE_UNITS, platform="win32", runner=manager) is None
    assert manager.commands == [], "another home's unit is never probed, so a test never reaches the real service"


def test_on_windows_the_logon_task_the_ledger_names_owns_it():
    installed("win32")
    manager = Manager()
    found = daemon_service.unit_for(8770, default_root(), THE_UNITS, platform="win32", runner=manager)
    assert found is not None and found.label == LABEL
    assert found.start()
    assert manager.starts() == [["schtasks", "/Run", "/TN", LABEL]]


@pytest.mark.parametrize("launch_record", [
    STARTED_BY_HAND,
    ["/Applications/Poolhouse", "-I", "-S", "/Users/x/.poolhouse/bin/poolhouse-traind", "--lan", "--port=8770"],
    ["/Applications/Poolhouse", "-I", "-S", "/Users/x/.poolhouse/bin/poolhouse-traind", "--port=8770", "--slots=2"],
    ["/Applications/Poolhouse", "-I", "-S", "/Users/x/.poolhouse/bin/poolhouse-traind", "--port=8771"],
    ["/usr/bin/python3", "-I", "-m", "poolhouse.cli.daemon", "--port=8770"],
    ["/Applications/Poolhouse", "--port=8770"],
    [], None])
def test_a_daemon_started_by_hand_is_not_the_units_to_replace(launch_record):
    """The unit passes nothing but its port, so replacing a daemon that has `--lan`, `--slots` or a module run would drop them."""
    installed()
    manager = Manager()
    assert not daemon_service.started_by_unit(launch_record)
    assert daemon_service.unit_for(8770, default_root(), launch_record, platform="darwin", runner=manager) is None
    assert manager.commands == []


def test_the_launcher_the_unit_started_is_recognised_in_any_form():
    assert daemon_service.started_by_unit(THE_UNITS)
    assert daemon_service.started_by_unit(["C:\\Python\\python.exe", "C:\\poolhouse\\poolhouse-traind.exe", "--port=8770"])


@pytest.mark.parametrize("ledger", [
    {"installed": ["pool-daemon"]},
    {"installed": "pool-daemon"},
    {"installed": {"pool-daemon": "loaded"}},
    {"installed": {"pool-daemon": {"scope": "user", "platform": "darwin", "role": "com.poolhouse.traind"}}},
    {"installed": {"pool-daemon": {"scope": "user", "platform": "darwin", "role": ["label"]}}},
    {"installed": {"pool-daemon": {"scope": "user", "platform": "darwin"}}},
    {"installed": {"pool-daemon": {"scope": "user", "platform": "darwin", "role": {"label": "com.example.other"}}}},
    {"installed": {"pool-daemon": {"scope": "user", "platform": "darwin", "role": {"label": ["x"]}}}}])
def test_a_ledger_that_is_not_what_apply_writes_owns_nothing_and_raises_nothing(ledger):
    autostart_ledger.write({"version": 1, **ledger})
    manager = Manager()
    assert daemon_service.unit_for(8770, default_root(), THE_UNITS, platform="darwin", runner=manager) is None
    assert manager.commands == []


def test_the_unit_is_looked_up_before_the_daemon_is_told_to_stop(monkeypatch):
    """After the old daemon has exited a failure here would leave nothing answering, so the lookup comes first."""
    events, answers = [], []
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(launch, "launch_of", lambda root, port: events.append("record") or THE_UNITS)
    monkeypatch.setattr(launch, "unit_for", lambda port, root, record: events.append(("unit", record)) or "the unit")
    monkeypatch.setattr(launch, "request_replacement", lambda *a, **k: events.append("stop") or {})
    monkeypatch.setattr(launch, "_wait_for_exit", lambda port: True)
    monkeypatch.setattr(launch, "finish", lambda arguments, previous, probe, release, service: answers.append(service) or 0)
    known = argparse.Namespace(port=8770, no_browser=True, restart=True)
    assert launch._replace(known, [], {}, "", lambda: None) == 0
    assert events == ["record", ("unit", THE_UNITS), "stop"] and answers == ["the unit"]


def test_the_manager_starts_the_replacement_and_the_launcher_does_not(monkeypatch):
    manager = Manager()
    monkeypatch.setattr(handover, "_answering", lambda *a, **k: pytest.fail("the launcher started the daemon itself"))
    said = lambda: {"commit": "a" * 40} if manager.starts() else None  # noqa: E731
    assert handover.finish(["--port", "8770"], None, said, lambda: None, service_on(manager)) == 0
    assert manager.starts() == [["launchctl", "kickstart", f"gui/{UID}/{LABEL}"]]


def test_a_manager_that_refuses_leaves_the_start_to_the_launcher(monkeypatch):
    manager, started = Manager(accept=False), []
    monkeypatch.setattr(handover, "_answering", lambda words, probe, what: started.append(what) or {"commit": "b" * 40})
    assert handover.finish(["--port", "8770"], None, lambda: None, lambda: None, service_on(manager)) == 0
    assert started == ["the replacement daemon"]


def test_no_manager_means_the_launcher_starts_the_daemon_as_before(monkeypatch):
    started = []
    monkeypatch.setattr(handover, "_answering", lambda words, probe, what: started.append(what) or {"commit": "b" * 40})
    assert handover.finish(["--port", "8770"], None, lambda: None, lambda: None) == 0
    assert started == ["the replacement daemon"]


def test_the_manager_is_asked_again_while_the_old_process_still_closes_its_stores():
    """A unit that is still running is left as it is by the manager, so the start is repeated until the daemon answers."""
    manager = Manager()
    timing, now = clock()
    answered = daemon_service.hand_back(service_on(manager, timing=timing), lambda: {"commit": "c" * 40} if now[0] >= 7 else None)
    assert answered == {"commit": "c" * 40}
    assert len(manager.starts()) >= 3


def test_a_successor_that_keeps_ending_is_not_waited_for_and_the_replaced_daemon_comes_back(monkeypatch):
    """A unit that crash-loops (each start leaves it not running, KeepAlive or not) used to run out the whole wait and leave nothing
    answering: the first strikes end the wait, and the daemon that was replaced is started again."""
    manager, restored, released = Manager(crashes=True), [], []
    timing, now = clock()
    monkeypatch.setattr(handover, "_restore", lambda previous, probe: restored.append(previous) or 1)
    previous = ["/usr/bin/python3", "-m", "poolhouse.fleet.launch", "--port=8770"]
    assert handover.finish([], previous, lambda: None, lambda: released.append(True), service_on(manager, timing=timing)) == 1
    assert restored == [previous] and released == [True]
    assert now[0] < 30, "the crash is seen within a few starts, not after the full wait"


def test_a_successor_that_is_still_loading_is_waited_for_and_never_undone(monkeypatch):
    manager = Manager(running=True)
    timing, _ = clock()
    monkeypatch.setattr(handover, "_restore", lambda *a: pytest.fail("a daemon the manager is still starting must not be restored over"))
    assert handover.finish([], ["x"], lambda: None, lambda: None, service_on(manager, timing=timing)) == 1


def test_a_successor_that_ended_by_the_deadline_is_undone_too(monkeypatch):
    """The unit was running at the last strike check and is gone when the wait ends."""
    manager, restored = Manager(), []
    timing, now = clock()

    def ends_late(argv):
        if now[0] >= 100:
            manager.running = False
        return manager(argv)

    monkeypatch.setattr(handover, "_restore", lambda previous, probe: restored.append(previous) or 1)
    service = daemon_service.Service(backend_for("darwin", "user", ends_late), LABEL, timing)
    assert handover.finish([], ["x"], lambda: None, lambda: None, service) == 1 and restored == [["x"]]


def test_what_the_manager_says_about_the_unit_is_read_the_same_in_every_language():
    unit = lambda out: daemon_service.Service(backend_for("darwin", "user", lambda argv: (0, out)), LABEL)  # noqa: E731
    assert unit("x = {\n\tstate = running\n\tpid = 3\n}").running() is True
    assert unit("x = {\n\tstate = not running\n}").running() is False
    assert unit("nothing here").running() is None
    task = lambda out: daemon_service.Service(backend_for("win32", "user", lambda argv: (0, out)), LABEL)  # noqa: E731
    assert task('"H","\\\\t","N/A","en cours","x","N/A","267009"').running() is True
    assert task('"H","\\\\t","N/A","Ready","x","1/2/2026","1"').running() is False
    assert task("garbage").running() is None
    assert daemon_service.Service(backend_for("win32", "user", lambda argv: (1, "")), LABEL).running() is None


def test_on_windows_the_logon_task_starts_the_replacement(monkeypatch):
    manager = Manager()
    monkeypatch.setattr(launch, "_health", lambda port, timeout=5.0: {"commit": "d" * 40} if manager.starts() else None)
    assert launch._handed_back(service_on(manager, "win32"), 8770) == 0
    assert manager.starts() == [["schtasks", "/Run", "/TN", LABEL]]
    assert launch._handed_back(None, 8770) is None, "no task: the launcher that replaced it starts the daemon here"
    assert launch._handed_back(service_on(Manager(accept=False), "win32"), 8770) is None


def test_a_timeout_is_a_timeout_and_an_exit_is_an_exit():
    timing, _ = clock()
    with pytest.raises(spawned.StartFailed) as waited:
        daemon_service.hand_back(service_on(Manager(running=True), timing=timing), lambda: None)
    assert waited.value.kind == "timeout"
    with pytest.raises(spawned.StartFailed) as ended:
        daemon_service.hand_back(service_on(Manager(crashes=True), timing=clock()[0]), lambda: None)
    assert ended.value.kind == "exited"
