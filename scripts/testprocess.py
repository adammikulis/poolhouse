"""Run test preflight commands with owned cancellation."""

from __future__ import annotations

import locale
import subprocess
import tempfile
import time

import testslots

from poolhouse import owned_process


def check_cancelled():
    testslots.CHECK_CANCELLED.get()()


def run(command, *, cwd=None, env=None, timeout=None):
    """Return a completed command after stopping any remaining owned children."""
    with tempfile.TemporaryFile(mode='w+t', encoding=locale.getpreferredencoding(False)) as stdout, \
            tempfile.TemporaryFile(mode='w+t', encoding=locale.getpreferredencoding(False)) as stderr:
        check_cancelled()
        owner = owned_process.start(command, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=stdout, stderr=stderr)
        try:
            deadline = None if timeout is None else time.monotonic() + timeout
            while owner.poll() is None:
                check_cancelled()
                if deadline is not None and time.monotonic() >= deadline:
                    raise subprocess.TimeoutExpired(command, timeout)
                time.sleep(.02)
            check_cancelled()
            status = owner.wait()
            stdout.seek(0)
            stderr.seek(0)
            return subprocess.CompletedProcess(command, status, stdout.read(), stderr.read())
        finally:
            owner.cancel()
