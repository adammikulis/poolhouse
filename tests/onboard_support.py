"""Shared pieces of the onboarding tests: real certificates, a movable clock, a recorder for
the event bus. Nothing here replaces a network or a file system."""

from __future__ import annotations

import contextlib
import json
import os
import tempfile
from collections.abc import Iterator
from pathlib import Path

import keyring
from keyring.backend import KeyringBackend
from keyring.compat import properties
from keyring.errors import PasswordDeleteError

from poolhouse.fleet import tls
from poolhouse.fleet.onboard.events import Bus, Event
from poolhouse.lock import only_one


class Recorder:
    """A bus that remembers what it was told, kind by kind."""

    def __init__(self) -> None:
        self.bus = Bus()
        self.events: list[Event] = []
        self.bus.subscribe(self.events.append)

    def kinds(self) -> list[str]:
        return [e.kind for e in self.events]

    def of(self, kind: str) -> list[Event]:
        return [e for e in self.events if e.kind == kind]


def identity(root: Path, name: str) -> tls.Identity:
    return tls.identity(root / name, name)


@contextlib.contextmanager
def file_keyring(tmp_path: Path, monkeypatch) -> Iterator[Path]:
    """``FileKeyring`` over a file under ``tmp_path`` as the keyring backend for the block; yields the file."""
    path = tmp_path / "keystore.json"
    monkeypatch.setenv("POOLHOUSE_TEST_KEYRING", str(path))
    before = keyring.get_keyring()
    keyring.set_keyring(FileKeyring())
    try:
        yield path
    finally:
        keyring.set_keyring(before)


class FileKeyring(KeyringBackend):
    """A real keyring backend whose entries live in the JSON file named by
    ``POOLHOUSE_TEST_KEYRING``: stands in for the Keychain so tests never touch it, and lets
    separate processes share one keystore."""

    @properties.classproperty
    def priority(cls) -> float:
        """Not a candidate while no test names a file: keyring's chainer lists every backend
        class it has seen, and an unset variable must not make this one answer for the others."""
        if "POOLHOUSE_TEST_KEYRING" not in os.environ:
            return 0  # the chainer keeps only backends above zero
        return 5

    @staticmethod
    def _file() -> Path:
        return Path(os.environ["POOLHOUSE_TEST_KEYRING"])

    def _all(self) -> dict:
        try:
            return json.loads(self._file().read_text())
        except (OSError, ValueError):
            return {}

    def get_password(self, service, username):
        return self._all().get(f"{service}/{username}")

    @contextlib.contextmanager
    def _edit(self):
        """Hold the file's lock while one process reads, changes and replaces the rows."""
        with only_one(f"{self._file()}.lock", announce=lambda _text: None):
            rows = self._all()
            yield rows
            fd, temp = tempfile.mkstemp(dir=self._file().parent)
            with os.fdopen(fd, "w") as out:
                out.write(json.dumps(rows))
            Path(temp).replace(self._file())

    def set_password(self, service, username, password):
        with self._edit() as rows:
            rows[f"{service}/{username}"] = password

    def delete_password(self, service, username):
        with self._edit() as rows:
            if f"{service}/{username}" not in rows:
                raise PasswordDeleteError(username)
            del rows[f"{service}/{username}"]
