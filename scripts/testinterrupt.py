"""Pytest plugin: when SIGTERM (Ctrl+Break on Windows) or Ctrl-C ends a run, print the test that was running."""

from __future__ import annotations

import signal

import pytest

from poolhouse.platform import quit_signals

current = [""]


def pytest_runtest_logstart(nodeid):
    current[0] = nodeid


def announce() -> None:
    print(f"\ntest: interrupted during {current[0]}", flush=True)


def stop(number, frame):
    announce()
    raise KeyboardInterrupt


@pytest.hookimpl(tryfirst=True)
def pytest_configure(config):
    if not hasattr(config, "workerinput"):
        for number in quit_signals():   # SIGTERM; Ctrl+Break (SIGBREAK) too on Windows
            signal.signal(number, stop)


def pytest_keyboard_interrupt(excinfo):
    if current[0]:
        announce()
