"""A test run never changes the scheduled tasks of the machine it runs on (`tests/test_schtasks_guard.py`).

On Windows, tests of uninstalling deleted the installed Poolhouse's own task. A `subprocess` call to `schtasks` that creates, changes, runs,
ends or deletes a task is refused with ``PermissionError`` and the test that asked fails, also when the code under test swallowed the error;
a query goes through. A command a test starts in another process is not covered. ``conftest.py`` imports `scheduled_tasks_unchanged`.
"""

from __future__ import annotations

import functools
import ntpath
import subprocess
from collections.abc import Iterator

import pytest

REFUSED: list[str] = []
"""The commands refused since the running test began."""
CHANGES = ("/create", "/change", "/delete", "/run", "/end")


def changes_a_task(command: object) -> bool:
    """Whether ``command`` (the first argument of `subprocess.Popen`) has `schtasks` change a task."""
    words = command.split() if isinstance(command, str) else [str(each) for each in command] if isinstance(command, (list, tuple)) else []
    if not words or ntpath.basename(words[0].strip('"')).lower() not in ("schtasks", "schtasks.exe"):
        return False
    return any(word.lower() in CHANGES for word in words[1:])


def install() -> None:
    real = getattr(subprocess.Popen.__init__, "unguarded", subprocess.Popen.__init__)

    @functools.wraps(real)
    def guarded(self, args, *rest, **kwargs):
        if changes_a_task(args):
            REFUSED.append(str(args))
            raise PermissionError(f"a test may not change this machine's scheduled tasks: {args}")
        real(self, args, *rest, **kwargs)

    guarded.unguarded = real  # type: ignore[attr-defined]
    subprocess.Popen.__init__ = guarded  # type: ignore[method-assign]


install()


@pytest.fixture(autouse=True)
def scheduled_tasks_unchanged() -> Iterator[list[str]]:
    """The commands this test was refused; it fails when any was."""
    REFUSED.clear()
    yield REFUSED
    if REFUSED:
        pytest.fail("a test would have changed this machine's scheduled tasks:\n" + "\n".join(REFUSED), pytrace=False)
