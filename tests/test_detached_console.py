"""A detached job keeps a console of its own with no window, so what it runs opens no window either."""

from __future__ import annotations

import subprocess
import sys
import textwrap

import pytest

from poolhouse.platform import detached_kwargs

CHILD = textwrap.dedent("""
    import ctypes
    k = ctypes.WinDLL("kernel32")
    ids = (ctypes.c_uint * 8)()
    print(k.GetConsoleProcessList(ids, 8), k.GetConsoleWindow())
""")


@pytest.mark.skipif(sys.platform != "win32", reason="asks Windows for the child's console")
def test_a_detached_job_has_a_console_but_no_window(tmp_path) -> None:
    # With DETACHED_PROCESS the child had no console at all (a process list of 0), so every git, python or cargo it ran was given a new
    # console, which Windows Terminal showed as a window that took focus and stayed on screen. CREATE_NO_WINDOW gives it a console with
    # no window, and what it runs inherits that one.
    out = tmp_path / "console.txt"
    with out.open("wb") as sink:
        child = subprocess.Popen([sys.executable, "-c", CHILD], stdin=subprocess.DEVNULL, stdout=sink, stderr=subprocess.STDOUT,
                                 **detached_kwargs())
        assert child.wait(timeout=60) == 0
    attached, window = (int(word) for word in out.read_text().split())
    assert attached >= 1, "the child has no console, so every program it starts would be given a visible one"
    assert window == 0, "the child's console has a window"
