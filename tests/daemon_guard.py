"""Track the daemons, brokers and node supervisors a test starts."""

from __future__ import annotations

import contextlib
import subprocess
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

import pytest

from poolhouse import owned_process


@dataclass
class Started:
    kind: str
    owner: Any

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
        self._started.append(Started(name, owner))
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
        left = [child.pid for child in started if child.kind == 'supervisor' and child.running()]
    if left:
        pytest.fail('node supervisors left running by tests: ' + ', '.join(str(pid) for pid in left), pytrace=False)
