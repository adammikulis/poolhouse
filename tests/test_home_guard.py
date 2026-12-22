"""The suite's home is temporary on every platform, and a write to the account's service folders is seen (`home_guard`)."""

from __future__ import annotations

import os
from pathlib import Path

import home_guard

from poolhouse import home


def test_the_home_of_a_test_is_not_the_accounts():
    for found in (Path.home(), Path("~").expanduser(), home.user_home()):
        assert found.resolve() != home.account_home()
    assert Path.home() == Path(os.environ["HOME"])


def test_a_test_that_moves_home_moves_it_for_every_reader(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    assert Path.home() == tmp_path and Path("~/x").expanduser() == tmp_path / "x"
    if os.name == "nt":
        assert Path(os.environ["APPDATA"]).is_relative_to(tmp_path) and Path(os.environ["LOCALAPPDATA"]).is_relative_to(tmp_path)


def test_the_account_s_roots_do_not_follow_the_home_variables(tmp_path, monkeypatch):
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(tmp_path))
    assert home.account_roots()[0] == home.account_home() / ".poolhouse"


def test_a_file_written_in_a_service_folder_is_reported(tmp_path):
    before = home_guard.service_files(tmp_path)
    written = []
    for folder in home_guard.SERVICES:
        (tmp_path / folder).mkdir(parents=True)
        (tmp_path / folder / "poolhouse-traind.service").write_text("x")
        (tmp_path / folder / "somebody-elses.service").write_text("x")
        written.append(str(tmp_path / folder / "poolhouse-traind.service"))
    after = home_guard.service_files(tmp_path)
    assert [Path(p) for p in home_guard.written(before, after)] == sorted(Path(p) for p in written)
    assert home_guard.written(after, {}) == home_guard.written(before, after)
