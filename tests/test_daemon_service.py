"""A replacement daemon is started by the service manager that owns the daemon, so it stays the manager's job afterwards.

No service is touched: the manager is a recording stand-in for `launchctl` and `schtasks` that answers the commands the code issues
(probe, state, start), and the daemon's health is a function. Time is a counter the waits advance, so nothing sleeps.
"""

import argparse
import os
import sys
from pathlib import Path

import pytest

from poolhouse import runtime_host, spawned
from poolhouse.fleet import autostart_ledger, autostart_units, daemon_service, handover, launch
from poolhouse.fleet.autostart_backends import backend_for
from poolhouse.fleet.daemon_service import Replaced
from poolhouse.fleet.runtime_paths import default_root

LABEL = "com.poolhouse.traind"
UID = 501
REAL_GETUID = getattr(os, "getuid", None)
LAUNCHER = "/Users/x/.poolhouse/bin/poolhouse-traind"
CODE = "import sys;sys.argv[0]='poolhouse-traind';from poolhouse.cli.daemon import main;sys.exit(main())"
STARTED_BY_HAND = ["/usr/bin/python3", "-I", "-m", "poolhouse.fleet.launch", "--restart", "--no-browser", "--lan", "--port=8770"]


def started_as(*options):
    """What a daemon the unit started records of how it was started (`daemon_control.launch_of`): the launcher runs the selected
    runtime's interpreter on the daemon's entry point, with the unit's options."""
    return ["/Users/x/.poolhouse/runtimes/rt/bin/python", "-I", "-c", CODE, *options]


THE_UNITS = started_as("--port=8770")
THE_UNITS_WITH_OPTIONS = ["--port=8770", "--slots=2", "--label=gpu", "--report=a short line"]


def replaced(launch=THE_UNITS, port=8770, root=None, flags=None):
    return Replaced(port, root or default_root(), launch, flags)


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


def installed(platform="darwin", *options, argv=None):
    """The install ledger of the (isolated) home, as `autostart apply` leaves it for the daemon's login unit."""
    ledger = autostart_ledger.read()
    ledger["installed"]["pool-daemon"] = {"scope": "user", "platform": platform,
                                          "role": {"label": LABEL, "argv": argv or [LAUNCHER, "--port=8770", *options]}}
    autostart_ledger.write(ledger)


def test_the_unit_owns_only_the_daemon_it_starts(tmp_path):
    installed()
    manager = Manager()
    found = daemon_service.unit_for(replaced(), platform="darwin", runner=manager)
    assert found is not None and found.label == LABEL
    assert [f"gui/{UID}/{LABEL}"] == [c[-1] for c in manager.commands]
    for other in (replaced(port=8771), replaced(root=tmp_path / "another-root")):
        asked = Manager()
        assert daemon_service.unit_for(other, platform="darwin", runner=asked) is None
        assert asked.commands == [], "a daemon the unit does not start is never handed to it"
    assert daemon_service.unit_for(replaced(), platform="darwin", runner=Manager(loaded=())) is None
    assert daemon_service.unit_for(replaced(), platform="linux", runner=Manager()) is None
    assert daemon_service.unit_for(replaced(), platform="win32", runner=Manager()) is None, "installed for another platform"


def test_a_home_that_installed_no_unit_owns_none_and_asks_no_manager():
    manager = Manager()
    assert daemon_service.unit_for(replaced(), platform="darwin", runner=manager) is None
    assert daemon_service.unit_for(replaced(None, flags=["--port=8770"]), platform="win32", runner=manager) is None
    assert manager.commands == [], "another home's unit is never probed, so a test never reaches the real service"


def test_a_unit_that_passes_slots_labels_and_a_report_owns_the_daemon_it_started_with_them():
    """`role_argv` writes `--slots`, `--label` and `--report` into the unit: the daemon the unit started records them all."""
    installed("darwin", *THE_UNITS_WITH_OPTIONS[1:])
    assert daemon_service.unit_for(replaced(started_as(*THE_UNITS_WITH_OPTIONS)), platform="darwin", runner=Manager()) is not None
    for record in (THE_UNITS,                                              # started without them: the unit would add them
                   started_as(*THE_UNITS_WITH_OPTIONS, "--lan"),            # with one the unit does not pass: the unit would drop it
                   started_as("--port=8770", "--slots=3", "--label=gpu", "--report=a short line")):
        asked = Manager()
        assert daemon_service.unit_for(replaced(record), platform="darwin", runner=asked) is None
        assert asked.commands == []


def test_on_windows_the_logon_task_the_ledger_names_owns_it_when_the_replacement_has_its_options():
    installed("win32", "--slots=2")
    manager = Manager()
    found = daemon_service.unit_for(replaced(None, flags=["--port=8770", "--slots=2"]), platform="win32", runner=manager)
    assert found is not None and found.label == LABEL
    assert found.start()
    assert manager.starts() == [["schtasks", "/Run", "/TN", LABEL]]
    for flags in (["--port=8770"], ["--port=8770", "--slots=2", "--lan"], None):
        assert daemon_service.unit_for(replaced(None, flags=flags), platform="win32", runner=Manager()) is None


@pytest.mark.parametrize("launch_record", [
    STARTED_BY_HAND,
    [*started_as("--port=8770")[:3], "print('another program')", "--port=8770"],
    started_as("--lan", "--port=8770"),
    started_as("--port=8770", "--slots=2"),
    started_as("--port=8771"),
    ["/usr/bin/python3", "-I", "-m", "poolhouse.cli.daemon", "--port=8770"],
    ["/usr/bin/python3", "-m", "x", LAUNCHER, "--port=8770"],
    [LAUNCHER, "--lan", "--port=8770"],
    ["/Applications/Poolhouse", "--port=8770"],
    [], None])
def test_a_daemon_started_by_hand_is_not_the_units_to_replace(launch_record):
    """The unit passes only its own options, so replacing a daemon started with others would drop them (or add some)."""
    installed()
    manager = Manager()
    assert daemon_service.unit_for(replaced(launch_record), platform="darwin", runner=manager) is None
    assert manager.commands == []


def test_the_launcher_the_unit_started_is_recognised_in_either_form():
    argv = [LAUNCHER, "--port=8770", "--slots=2"]
    assert daemon_service.started_by_unit(replaced(started_as("--port=8770", "--slots=2")), argv)
    assert daemon_service.started_by_unit(replaced([LAUNCHER, "--port=8770", "--slots=2"]), argv)
    win = ["C:\\Poolhouse\\bin\\poolhouse-traind.exe", "--port=8770"]
    assert daemon_service.started_by_unit(replaced(["C:\\Python\\python.exe", "C:\\poolhouse\\poolhouse-traind.exe", "--port=8770"]), win)


@pytest.mark.parametrize("row", [
    "loaded",
    {"scope": "user", "platform": "darwin", "role": "com.poolhouse.traind"},
    {"scope": "user", "platform": "darwin", "role": ["label"]},
    {"scope": "user", "platform": "darwin"},
    {"scope": "user", "platform": "darwin", "role": {"label": "com.example.other", "argv": [LAUNCHER, "--port=8770"]}},
    {"scope": "user", "platform": "darwin", "role": {"label": LABEL, "argv": [LAUNCHER, "--port=8770", 7]}},
    {"scope": "user", "platform": "darwin", "role": {"label": LABEL, "argv": "--port=8770"}},
    {"scope": "user", "platform": "darwin", "role": {"label": LABEL, "argv": [LAUNCHER]}},
    {"scope": "user", "platform": "darwin", "role": {"label": LABEL}}])
def test_a_ledger_row_that_is_not_what_apply_writes_owns_nothing_and_raises_nothing(row):
    autostart_ledger.write({"version": 1, "installed": {"pool-daemon": row}})
    manager = Manager()
    assert daemon_service.unit_for(replaced(), platform="darwin", runner=manager) is None
    assert manager.commands == []


@pytest.mark.parametrize("installed_value", [["pool-daemon"], "pool-daemon", 7])
def test_a_ledger_whose_installed_is_not_a_table_owns_nothing_and_raises_nothing(installed_value):
    autostart_ledger.write({"version": 1, "installed": installed_value})
    manager = Manager()
    assert daemon_service.unit_for(replaced(), platform="darwin", runner=manager) is None
    assert manager.commands == []


def test_the_unit_is_looked_up_before_the_daemon_is_told_to_stop(monkeypatch):
    """After the old daemon has exited a failure here would leave nothing answering, so the lookup comes first."""
    events, answers = [], []
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(launch, "launch_of", lambda root, port: events.append("record") or THE_UNITS)
    monkeypatch.setattr(launch, "unit_for", lambda found: events.append(("unit", found.launch, found.flags)) or "the unit")
    monkeypatch.setattr(launch, "request_replacement", lambda *a, **k: events.append("stop") or {})
    monkeypatch.setattr(launch, "_wait_for_exit", lambda port: True)
    monkeypatch.setattr(launch, "finish", lambda arguments, previous, probe, release, service: answers.append(service) or 0)
    known = argparse.Namespace(port=8770, no_browser=True, restart=True)
    assert launch._replace(known, [], {}, "", lambda: None) == 0
    assert events == ["record", ("unit", THE_UNITS, None), "stop"] and answers == ["the unit"]


def test_on_windows_the_unit_is_looked_up_with_the_options_the_replacement_starts_with(monkeypatch):
    events = []
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(launch, "launch_of", lambda root, port: None)
    monkeypatch.setattr(launch, "unit_for", lambda found: events.append(("unit", found.launch, found.flags)) or None)
    monkeypatch.setattr(launch, "replace_running", lambda *a, **k: events.append("stop"))
    monkeypatch.setattr(launch, "_wait_for_exit", lambda port: True)
    known = argparse.Namespace(port=8770, no_browser=True, restart=True)
    assert launch._replace(known, ["--slots=2"], {}, "", lambda: None) is None
    assert events == [("unit", None, ["--port=8770", "--slots=2"]), "stop"]


def test_on_windows_a_task_whose_daemon_keeps_ending_leaves_the_start_to_this_launcher(monkeypatch):
    """The Windows launcher is the one that has the daemon's arguments: a task that cannot run it is no reason to leave nothing."""
    manager = Manager(crashes=True)
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(launch, "launch_of", lambda root, port: None)
    monkeypatch.setattr(launch, "unit_for", lambda found: service_on(manager, "win32"))
    monkeypatch.setattr(launch, "replace_running", lambda *a, **k: None)
    monkeypatch.setattr(launch, "_wait_for_exit", lambda port: True)
    monkeypatch.setattr(launch, "_health", lambda port, timeout=5.0: None)
    known = argparse.Namespace(port=8770, no_browser=True, restart=True)
    assert launch._replace(known, [], {}, "", lambda: None) is None, "None: main starts the daemon here"
    assert len(manager.starts()) >= 3 and all(c[:2] == ["schtasks", "/Run"] for c in manager.starts())


def test_on_windows_a_task_whose_daemon_is_slow_is_waited_for_and_not_started_over(monkeypatch):
    manager = Manager(running=True)
    monkeypatch.setattr(launch, "_health", lambda port, timeout=5.0: None)
    assert launch._handed_back(service_on(manager, "win32"), 8770) == 1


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


class Task:
    """PLUMBING ONLY: stands in for schtasks holding one registered task, and keeps what was registered."""

    def __init__(self, settings="", result="1"):
        self.settings, self.result, self.registered = settings, result, []

    def __call__(self, argv):
        if "/Create" in argv:
            self.registered.append(Path(argv[argv.index("/XML") + 1]).read_bytes().decode("utf-16"))
            self.settings, self.result = "".join(f"<{name}>false</{name}>" for name in autostart_units.BATTERY_SETTINGS), "267011"
        if "/XML" in argv and "/Query" in argv:
            return 0, f"<Task><Settings>{self.settings}</Settings></Task>"
        if "/V" in argv:
            return 0, f'"HOST","x","N/A","Ready","Interactive","N/A","{self.result}"'
        return 0, ""


def registered_task(manager):
    """The daemon's task as an install recorded it, with ``manager`` standing for the scheduler."""
    ledger = autostart_ledger.read()
    ledger["installed"]["pool-daemon"] = {"scope": "user", "platform": "win32", "role": {
        "role": "pool-daemon", "label": LABEL, "argv": [LAUNCHER, "--port=8770"], "environment": {}, "workdir": "/w",
        "restart": {"burst": 5, "interval_s": 300}, "logs": {}, "health": {},
        "units": [{"kind": "task", "name": f"{LABEL}.xml", "destination": f"task:{LABEL}", "sha256": "0" * 64}]}}
    autostart_ledger.write(ledger)
    return service_on(manager, "win32")


def test_a_registered_task_that_stops_on_battery_is_registered_again_without_that():
    scheduler = Task(settings="<StartWhenAvailable>true</StartWhenAvailable>")
    service = registered_task(scheduler)
    assert service.allow_battery() and not service.allow_battery()
    [task] = scheduler.registered
    assert all(f"{name}>false<" in task for name in ("DisallowStartIfOnBatteries", "StopIfGoingOnBatteries"))
    assert LAUNCHER in task


def test_a_task_a_person_disabled_is_not_registered_again():
    scheduler = Task(settings="<Enabled>false</Enabled>")
    assert not registered_task(scheduler).allow_battery() and scheduler.registered == []


def test_a_host_the_battery_stopped_is_started_and_the_one_a_person_ended_is_not(tmp_path, monkeypatch):
    # the start is claimed with a lock file, whose owner is checked against the real user, not launchd's stand-in above
    if REAL_GETUID is None:
        monkeypatch.delattr(os, "getuid")
    else:
        monkeypatch.setattr(os, "getuid", REAL_GETUID)
    for scheduler, started in ((Task(result="267014"), True),
                               (Task("".join(f"<{name}>false</{name}>" for name in autostart_units.BATTERY_SETTINGS), "267014"), False)):
        service = registered_task(scheduler)
        seams = runtime_host.Seams(health=lambda _port: None, held=lambda _port: False, unit=lambda _port, _root, it=service: it)
        said = runtime_host.keep_running(8770, tmp_path, seams=seams)
        assert ("to start it" in said) is started, said


def test_a_task_a_person_disabled_is_stopped_on_purpose():
    assert registered_task(Task(settings="<Enabled>false</Enabled>")).stopped_on_purpose()
    assert not registered_task(Task()).stopped_on_purpose()
