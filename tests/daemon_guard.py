"""Track the daemons, brokers and node supervisors a test starts."""

from __future__ import annotations

import contextlib
import subprocess
import sys
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from poolhouse import node_launch, owned_process


@dataclass
class Started:
    kind: str
    owner: Any
    state: Path | None = None

    @property
    def pid(self):
        return self.owner.pid

    @property
    def process(self):
        return self.owner.process

    def running(self):
        try:
            return self.owner.poll() is None
        except ChildProcessError:
            return False


def kind(command: list[str]) -> str:
    if 'poolhouse.cli.daemon' in command:
        return 'daemon'
    if 'poolhouse.node_launch' in command and 'supervise' in command:
        return 'supervisor'
    if 'poolhouse.serve.cli' in command and 'broker' in command:
        return 'broker'
    return ''


def supervisor_state(command: list[str]) -> Path | None:
    try:
        return Path(command[command.index('--state') + 1])
    except (ValueError, IndexError):
        return None


def remaining_supervisors(started: list[Started]) -> list[int]:
    left = []
    for child in started:
        if child.kind != 'supervisor' or not child.running():
            continue
        if child.state is not None:
            deadline = time.monotonic() + node_launch.STOP_WAIT_S
            while (child.running() and not node_launch.supervised(child.state)
                   and time.monotonic() < deadline):
                time.sleep(.02)
        if child.running():
            left.append(child.pid)
    return left


def in_a_wider_fixture() -> bool:
    """Whether a fixture of a scope wider than one test is being set up (a test may ask for one by name while it runs): what it starts lives
    as long as that fixture, which stops it, so it is not this test's to stop or to count as left."""
    frame = sys._getframe(1)
    while frame is not None:
        if frame.f_code.co_name == 'pytest_fixture_setup':
            definition = frame.f_locals.get('fixturedef')
            if definition is not None and definition.scope != 'function':
                return True
        frame = frame.f_back
    return False


class _Spawns:
    def __init__(self, started: list[Started]) -> None:
        self._started = started

    def __getattr__(self, name: str) -> Any:
        return getattr(subprocess, name)

    def Popen(self, command: list[str], *args: Any, **kwargs: Any):
        if not (name := kind(command)) or in_a_wider_fixture():
            return subprocess.Popen(command, *args, **kwargs)
        kwargs.pop('start_new_session', None)
        owner = owned_process.start(command, *args, **kwargs)
        self._started.append(Started(name, owner, supervisor_state(command) if name == 'supervisor' else None))
        return owner


@contextlib.contextmanager
def watching() -> Iterator[list[Started]]:
    """Yield the processes started through jobs and stop them on exit."""
    from poolhouse import jobs, procscan

    started: list[Started] = []
    real = jobs.subprocess
    real_alive = procscan.alive

    def alive(pid: int | None, *args: Any, **how: Any) -> bool:
        """A process this guard holds is asked through its owner, which keeps its leader to reap itself."""
        for child in started:
            if child.pid == pid:
                return child.running()
        return real_alive(pid, *args, **how)

    jobs.subprocess = _Spawns(started)  # type: ignore[assignment]
    procscan.alive = alive
    try:
        yield started
    finally:
        jobs.subprocess = real
        procscan.alive = real_alive
        for child in started:
            with contextlib.suppress(ChildProcessError):
                child.owner.cancel()


@pytest.fixture(autouse=True)
def daemons_stop_with_the_test():
    """Stop each daemon started by the test."""
    with watching() as started:
        yield started
        left = remaining_supervisors(started)
    if left:
        pytest.fail('node supervisors left running by tests: ' + ', '.join(str(pid) for pid in left), pytrace=False)
