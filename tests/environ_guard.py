"""One test's change to ``os.environ`` is undone before the next test starts.

Several entry points set a marker for the rest of their process (a hook sets
``POOLHOUSE_NONINTERACTIVE``, a worker sets ``POOLHOUSE_AGENT``) because each runs as its own
process. A test that calls one in-process leaves that marker behind, and on a serial run
(``-n 0``) every later test that registers a person sees an agent and is refused. The
fixture is imported by ``conftest.py`` and applies to every test.
"""

from __future__ import annotations

import os
import sys

import psutil
import pytest

from poolhouse import strays
from poolhouse.node_supervise import PARENT_ENV


def below(pid: int) -> bool:
    """Whether ``pid`` is a process below this one: what this test process, one worker of the run, started itself."""
    try:
        return any(parent.pid == os.getpid() for parent in psutil.Process(pid).parents())
    except (psutil.Error, OSError, SystemError):
        return False


def only_below_this_process(stop):
    """``strays.stop`` bounded to the processes below this one. Code under test reads every process of the computer, as ``runtime ensure``
    does; it signals neither anyone else's nor another worker's, whose test may be using it."""
    return lambda found, **options: stop([each for each in found if below(each.pid)], **options)


@pytest.fixture(scope="session", autouse=True)
def nodes_stop_with_this_process():
    """A node a test starts, from this process or a child of it, is stopped by its supervisor once this process has exited.
    Set for the session and not at import: the runner imports ``conftest.py`` to check the selectors, and the value must not reach its
    environment. A process still running below this one when the session ends was started by a test and not stopped: it is stopped and the
    run fails (`poolhouse.strays.left_behind`). The sandbox's one ``log stream`` a process, which ends when its process exits, is ended first.
    No test signals a process its own worker did not start (`only_below_this_process`)."""
    os.environ[PARENT_ENV] = str(os.getpid())
    stop, strays.stop = strays.stop, only_below_this_process(strays.stop)
    yield
    strays.stop = stop
    os.environ.pop(PARENT_ENV, None)
    if denials := sys.modules.get("poolhouse.sandbox.denial_log"):   # not imported here: the module reads the environment when first loaded
        denials.shared().close()
    if left := strays.left_behind(os.getpid()):
        raise AssertionError("this test run left processes running, which are stopped now; the test that starts one stops it: " + "; ".join(left))


@pytest.fixture(autouse=True)
def environment_is_restored():
    """Put ``os.environ`` back as it was when the test began."""
    before = dict(os.environ)
    yield
    if dict(os.environ) != before:
        os.environ.clear()
        os.environ.update(before)
