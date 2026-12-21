"""Where a test's coding workspaces are kept, and their removal, on POSIX and on native Windows."""

from __future__ import annotations

import os
import shutil
import stat
import tempfile
from pathlib import Path

import pytest

from poolhouse import windows_private
from poolhouse.activity import source_snapshot


def private_storage(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A private folder of the test that Poolhouse keeps its snapshots in: the temporary folder on POSIX, LocalAppData on Windows, never the
    real one. A Windows temporary folder may be one other accounts may change (a sandbox's: so it is on the development PC), so the folders
    above the test's own are taken as given there; the storage and everything in it are still checked."""
    storage = tmp_path / "snapshot-storage"
    if os.name == "nt":
        storage.mkdir()
        above, checked = {tmp_path.resolve(), *tmp_path.resolve().parents}, windows_private.storage_problem
        monkeypatch.setattr(windows_private, "storage_problem", lambda path, *, base=False: "" if path in above else checked(path, base=base))
        monkeypatch.setattr(source_snapshot, "_local_appdata", lambda: storage)
    else:
        storage.mkdir(mode=0o700)
        monkeypatch.setattr(tempfile, "tempdir", str(storage))
    return storage


def remove_workspace(directory: Path) -> None:
    """Remove a workspace: Git makes its objects read-only, which on Windows stops their removal until the flag is cleared."""
    def writable(remove, path, _error):
        Path(path).chmod(stat.S_IWRITE)
        remove(path)

    shutil.rmtree(directory, onexc=writable)
