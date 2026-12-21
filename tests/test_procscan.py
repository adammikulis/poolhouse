"""A process that exits or turns unreadable mid-scan never ends the scan.

The seam is psutil's process iterator, faithful to its shape: with ``attrs`` the attributes
are read inside the generator (an error there ends the generator), without them each
process is read by the caller. No model behaviour is under test.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
import types
from pathlib import Path

import psutil
import pytest

from poolhouse import procscan
from poolhouse.serve import ports, process


class _Row:
    def __init__(self, pid, argv, error=None, listening=None):
        self.pid, self.argv, self.error, self.listening = pid, argv, error, listening
        self.info = {}

    def as_dict(self, attrs=None, ad_value=None):
        if self.error is not None:
            raise self.error
        known = {"pid": self.pid, "name": self.argv[0].rsplit("/", 1)[-1], "cmdline": self.argv,
                 "memory_info": types.SimpleNamespace(rss=1 << 20)}
        return {name: known.get(name, ad_value) for name in attrs}

    def net_connections(self, kind="inet"):
        if self.error is not None:
            raise self.error
        laddr = types.SimpleNamespace(port=self.listening, ip="127.0.0.1")
        return [types.SimpleNamespace(status=psutil.CONN_LISTEN, laddr=laddr)] if self.listening else []

    def status(self):
        return "running"


_MACOS = SystemError("<built-in function proc_cmdline> returned a result with an exception set")


@pytest.fixture
def machine(monkeypatch):
    rows = [_Row(1, ["/x/llama-server", "--port", "8081"], listening=8081),
            _Row(2, ["/bin/vanishing"], error=_MACOS),
            _Row(3, ["/bin/gone"], error=psutil.NoSuchProcess(3)),
            _Row(4, ["/bin/zombie"], error=psutil.ZombieProcess(4)),
            _Row(5, ["/bin/locked"], error=psutil.AccessDenied(5)),
            _Row(6, ["/x/llama-server", "--port", "8082"], listening=8082)]

    def process_iter(attrs=None, ad_value=None):
        for row in rows:
            if attrs:
                row.info = row.as_dict(attrs, ad_value)
            yield row

    monkeypatch.setattr(psutil, "process_iter", process_iter)
    monkeypatch.setattr(process, "footprint_of", lambda _proc: 0)
    return rows


def test_every_server_skips_a_process_that_vanished_mid_scan(machine):
    assert [one["port"] for one in process.every_server()] == [8081, 8082]


def test_machine_memory_skips_a_process_that_vanished_mid_scan(machine, monkeypatch):
    monkeypatch.setattr(psutil, "virtual_memory",
                        lambda: types.SimpleNamespace(total=8 << 30, available=4 << 30, wired=0))
    assert process.machine_memory()["servers"] == 2 << 20


def test_server_pids_on_port_skips_a_process_that_vanished_mid_scan(machine):
    assert ports.server_pids_on_port(8082) == [6]


def test_connections_of_a_process_that_vanished_are_none(machine):
    from poolhouse import procscan

    assert procscan.connections(machine[1]) == [] and len(procscan.connections(machine[0])) == 1


def test_ollama_listeners_skip_a_process_that_vanished_mid_scan(machine):
    from poolhouse.client import ollama

    assert [row.pid for row in ollama.listeners(8082)] == [6]


def test_a_real_failure_is_not_hidden(monkeypatch):
    def broken(attrs=None, ad_value=None):
        raise RuntimeError("the machine is on fire")
        yield

    monkeypatch.setattr(psutil, "process_iter", broken)
    with pytest.raises(RuntimeError, match="on fire"):
        process.every_server()


# -- asking after a pid, and ending a set of processes: real processes, no stand-ins ---------------------------------------------

SLEEP = "import time; time.sleep(60)"
IGNORES_THE_ASK = "import signal, sys, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); print('ready', flush=True); time.sleep(60)"


@pytest.fixture
def spawned():
    started: list[subprocess.Popen] = []
    yield started
    for child in started:
        child.kill()
        child.wait()


def _sleeper(spawned, program=SLEEP, *words, **how) -> subprocess.Popen:
    child = subprocess.Popen([sys.executable, "-c", program, *words], stdout=subprocess.PIPE, text=True, **how)
    spawned.append(child)
    return child


def test_a_running_process_is_alive_and_a_number_that_names_none_is_not(spawned):
    child = _sleeper(spawned)
    assert procscan.alive(child.pid) and procscan.alive(os.getpid())
    assert not procscan.alive(2**22 - 1) and not procscan.alive(2**62)
    assert not procscan.alive(0) and not procscan.alive(-1) and not procscan.alive(None)


def test_a_process_that_has_exited_and_waits_to_be_collected_is_not_alive(spawned):
    child = _sleeper(spawned, "pass")
    deadline = time.monotonic() + 20
    while psutil.Process(child.pid).status() != psutil.STATUS_ZOMBIE and time.monotonic() < deadline:
        time.sleep(0.02)
    assert not procscan.alive(child.pid), "a zombie answers signal zero, but it runs nothing"
    assert not procscan.alive(child.pid, reap=True)


@pytest.mark.skipif(os.name != "posix", reason="a child is collected by waitpid")
def test_only_a_child_of_this_process_is_collected_when_asked(spawned):
    child = _sleeper(spawned, "pass")
    deadline = time.monotonic() + 20
    while psutil.Process(child.pid).status() != psutil.STATUS_ZOMBIE and time.monotonic() < deadline:
        time.sleep(0.02)
    assert not procscan.alive(child.pid, reap=True)
    with pytest.raises(ChildProcessError):
        os.waitpid(child.pid, os.WNOHANG)   # it is gone already: asking collected it
    assert procscan.alive(os.getppid(), reap=True), "a process that is not this one's child is only looked at, never collected"


def test_a_record_that_does_not_match_its_process_collects_nothing(spawned):
    child = _sleeper(spawned, "import sys; sys.exit(7)")
    began = psutil.Process(child.pid).create_time()
    deadline = time.monotonic() + 20
    while psutil.Process(child.pid).status() != psutil.STATUS_ZOMBIE and time.monotonic() < deadline:
        time.sleep(0.02)
    assert not procscan.alive(child.pid, began + 3600, reap=True), "the number names another process than the record's"
    collected, status = os.waitpid(child.pid, os.WNOHANG)
    assert collected == child.pid and os.waitstatus_to_exitcode(status) == 7, "an exited child that is not the one asked after is left to its parent"


def test_a_pid_is_the_process_that_began_when_the_record_says_and_not_one_that_took_its_number(spawned):
    child = _sleeper(spawned)
    began = procscan.started_at(child.pid)
    assert began is not None and abs(began - psutil.Process(child.pid).create_time()) < 1e-6
    assert procscan.alive(child.pid, began) and procscan.alive(child.pid, began + procscan.START_TOLERANCE_S / 2)
    assert not procscan.alive(child.pid, began + 100) and not procscan.alive(child.pid, 0.0)
    assert procscan.alive(child.pid, began + 5, tolerance=10)
    assert procscan.started_at(2**22 - 1) is None and procscan.started_at(None) is None


def test_under_is_a_path_or_a_path_inside_it_and_not_one_that_only_starts_alike():
    assert procscan.under("/opt/x", "/opt/x") and procscan.under("/opt/x/bin/python", "/opt/x")
    assert not procscan.under("/opt/xylophone", "/opt/x") and not procscan.under(None, "/opt/x") and not procscan.under("", "/opt/x")


def test_inside_names_the_processes_that_work_run_or_are_told_of_a_folder(tmp_path, spawned):
    folder = tmp_path.resolve() / "work"
    folder.mkdir()
    working = _sleeper(spawned, cwd=folder)
    told = _sleeper(spawned, SLEEP, str(folder / "a.txt"))
    elsewhere = _sleeper(spawned)
    assert procscan.inside(folder, ("cwd",)) == [working.pid]
    assert told.pid in procscan.inside(folder) and working.pid in procscan.inside(folder)
    assert elsewhere.pid not in procscan.inside(folder)
    assert told.pid not in procscan.inside(folder, ("cwd", "exe", "program")), "the program is not what the line names"
    assert procscan.inside(folder, ("cwd",), apart={working.pid}) == []
    assert procscan.inside(Path(sys.executable).parent, ("exe",)) and os.getpid() in procscan.inside(Path(sys.executable).parent, ("exe", "program"))


def test_end_asks_and_then_forces_the_process_that_does_not_go(spawned):
    polite, stubborn = _sleeper(spawned), _sleeper(spawned, IGNORES_THE_ASK)
    assert stubborn.stdout.readline().strip() == "ready"
    began = time.monotonic()
    signalled = procscan.end([psutil.Process(polite.pid), psutil.Process(stubborn.pid)], grace_s=1.0)
    assert [each.pid for each in signalled] == [polite.pid, stubborn.pid]
    assert not procscan.alive(polite.pid) and not procscan.alive(stubborn.pid)
    assert time.monotonic() - began >= 1.0, "the one that ignores the ask is given its grace first, and is forced after it"


def test_end_takes_pids_and_leaves_out_a_process_that_is_gone(spawned):
    child = _sleeper(spawned)
    gone = subprocess.Popen([sys.executable, "-c", "pass"])
    gone.wait()
    assert [each.pid for each in procscan.end([child.pid, gone.pid, 2**22 - 1], grace_s=5.0)] == [child.pid]
    assert not procscan.alive(child.pid)
    assert procscan.end([]) == []
