"""A replacement daemon is started by the service manager that owns the daemon, so it stays the manager's job afterwards.

No service is touched: the manager is a recording stand-in for `launchctl` and `schtasks` that answers the three commands the code
issues (probe, start, and nothing else), and the daemon's health is a function.
"""

import os

import pytest

from poolhouse import spawned
from poolhouse.fleet import autostart_ledger, daemon_service, handover, launch
from poolhouse.fleet.autostart_backends import backend_for
from poolhouse.fleet.runtime_paths import default_root

LABEL = "com.poolhouse.traind"
UID = 501


@pytest.fixture(autouse=True)
def the_users_id(monkeypatch):
    """launchd addresses a job by the numeric id of the user, which Windows has none of."""
    monkeypatch.setattr(os, "getuid", lambda: UID, raising=False)


class Manager:
    """PLUMBING ONLY: stands in for launchctl and schtasks. ``loaded`` is the set of unit labels it knows; a start is accepted when
    ``accept`` and the commands issued are kept."""

    def __init__(self, loaded=(LABEL,), accept=True):
        self.loaded, self.accept, self.commands = set(loaded), accept, []

    def __call__(self, argv):
        self.commands.append(argv)
        label = argv[-1].rsplit("/", 1)[-1]
        if argv[:2] == ["launchctl", "print"] or argv[:2] == ["schtasks", "/Query"]:
            return (0, "") if label in self.loaded else (113, "not loaded")
        return (0, "") if self.accept and label in self.loaded else (1, "refused")

    def starts(self):
        return [c for c in self.commands if c[:2] in (["launchctl", "kickstart"], ["schtasks", "/Run"])]


def service_on(manager, platform="darwin", label=LABEL):
    return daemon_service.Service(backend_for(platform, "user", manager), label)


def installed(platform="darwin"):
    """The install ledger of the (isolated) home, as `autostart apply` leaves it for the daemon's login unit."""
    ledger = autostart_ledger.read()
    ledger["installed"]["pool-daemon"] = {"scope": "user", "platform": platform, "role": {"label": LABEL}}
    autostart_ledger.write(ledger)


def test_the_unit_owns_only_the_daemon_it_starts(tmp_path):
    installed()
    manager = Manager()
    found = daemon_service.unit_for(8770, default_root(), platform="darwin", runner=manager)
    assert found is not None and found.label == LABEL
    assert [f"gui/{UID}/{LABEL}"] == [c[-1] for c in manager.commands]
    for port, root in ((8771, default_root()), (8770, tmp_path / "another-root")):
        asked = Manager()
        assert daemon_service.unit_for(port, root, platform="darwin", runner=asked) is None
        assert asked.commands == [], "a daemon the unit does not start is never handed to it"
    assert daemon_service.unit_for(8770, default_root(), platform="darwin", runner=Manager(loaded=())) is None
    assert daemon_service.unit_for(8770, default_root(), platform="linux", runner=Manager()) is None
    assert daemon_service.unit_for(8770, default_root(), platform="win32", runner=Manager()) is None, "installed for another platform"


def test_a_home_that_installed_no_unit_owns_none_and_asks_no_manager():
    manager = Manager()
    assert daemon_service.unit_for(8770, default_root(), platform="darwin", runner=manager) is None
    assert daemon_service.unit_for(8770, default_root(), platform="win32", runner=manager) is None
    assert manager.commands == [], "another home's unit is never probed, so a test never reaches the real service"


def test_on_windows_the_logon_task_the_ledger_names_owns_it():
    installed("win32")
    manager = Manager()
    found = daemon_service.unit_for(8770, default_root(), platform="win32", runner=manager)
    assert found is not None and found.label == LABEL
    assert found.start()
    assert manager.starts() == [["schtasks", "/Run", "/TN", LABEL]]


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
    manager, now = Manager(), [0.0]

    def sleep(seconds):
        now[0] += seconds

    timing = daemon_service.Timing(wait_s=60, ask_again_s=3, clock=lambda: now[0], sleep=sleep)
    answered = daemon_service.hand_back(service_on(manager), lambda: {"commit": "c" * 40} if now[0] >= 7 else None, timing)
    assert answered == {"commit": "c" * 40}
    assert len(manager.starts()) >= 3


def test_a_daemon_that_never_answers_is_a_timeout_the_launcher_does_not_undo(monkeypatch):
    manager, now = Manager(), [0.0]
    timing = daemon_service.Timing(wait_s=10, ask_again_s=3, clock=lambda: now[0], sleep=lambda s: now.__setitem__(0, now[0] + s))
    with pytest.raises(spawned.StartFailed) as raised:
        daemon_service.hand_back(service_on(manager), lambda: None, timing)
    assert raised.value.kind == "timeout"
    monkeypatch.setattr(handover, "hand_back", lambda service, probe: (_ for _ in ()).throw(raised.value))
    monkeypatch.setattr(handover, "_restore", lambda *a: pytest.fail("a daemon the manager is still starting must not be restored over"))
    assert handover.finish([], None, lambda: None, lambda: None, service_on(manager)) == 1


def test_on_windows_the_logon_task_starts_the_replacement(monkeypatch):
    manager = Manager()
    monkeypatch.setattr(launch, "_health", lambda port, timeout=5.0: {"commit": "d" * 40} if manager.starts() else None)
    assert launch._handed_back(service_on(manager, "win32"), 8770) == 0
    assert manager.starts() == [["schtasks", "/Run", "/TN", LABEL]]
    assert launch._handed_back(None, 8770) is None, "no task: the launcher that replaced it starts the daemon here"
    assert launch._handed_back(service_on(Manager(accept=False), "win32"), 8770) is None
