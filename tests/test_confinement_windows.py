"""The Windows answer to "does this process run inside a confinement the engine made"."""

from __future__ import annotations

import os

import pytest

from poolhouse.sandbox import confinement


@pytest.mark.skipif(os.name != "nt", reason="asks Windows for the process token")
def test_an_ordinary_windows_process_is_not_confined() -> None:
    # Without typed handles ctypes passes the pseudo-handle -1 as a 32-bit int, OpenProcessToken fails with an invalid handle, and the
    # question "cannot be told", which answers yes: every launch from an ordinary Windows account was refused as coming from a coding session.
    assert confinement._windows() is False
    assert confinement.confined() is False
