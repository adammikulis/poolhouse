"""Track the daemons, brokers and node supervisors a test starts."""

from __future__ import annotations

import contextlib
import subprocess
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
    why: tuple = ('?', '')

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


class _Spawns:
    def __init__(self, started: list[Started]) -> None:
        self._started = started

    def __getattr__(self, name: str) -> Any:
        return getattr(subprocess, name)

    def Popen(self, command: list[str], *args: Any, **kwargs: Any):
        if not (name := kind(command)):
            return subprocess.Popen(command, *args, **kwargs)
        kwargs.pop('start_new_session', None)
        owner = owned_process.start(command, *args, **kwargs)
        self._started.append(Started(name, owner, supervisor_state(command) if name == 'supervisor' else None))
        import threading
        import traceback
        self._started[-1].why = (threading.current_thread().name, ''.join(traceback.format_stack(limit=14)))
        return owner


@contextlib.contextmanager
def watching() -> Iterator[list[Started]]:
    """Yield the processes started through jobs and stop them on exit."""
    from poolhouse import jobs

    started: list[Started] = []
    real = jobs.subprocess
    real_ended = jobs.ended

    def ended(pid: int) -> bool:
        for child in started:
            if child.pid == pid:
                return not child.running()
        return real_ended(pid)

    jobs.subprocess = _Spawns(started)  # type: ignore[assignment]
    jobs.ended = ended
    try:
        yield started
    finally:
        jobs.subprocess = real
        jobs.ended = real_ended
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
        with open('/tmp/diag_leak.txt', 'a') as sink:
            for child in started:
                if child.pid in left:
                    sink.write('LEAK ' + str(child.pid) + ' thread ' + str(getattr(child, 'why', ('?', ''))[0]) + '\n' + str(getattr(child, 'why', ('', ''))[1]) + '\n')
        pytest.fail('node supervisors left running by tests: ' + ', '.join(str(pid) for pid in left), pytrace=False)
