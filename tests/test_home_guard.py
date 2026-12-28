"""The suite's home is temporary on every platform, and a write to the account's service folders is seen (`home_guard`)."""

from __future__ import annotations

import os
from pathlib import Path

import home_guard
import pytest
import testreuse_key as keys

from poolhouse import accountroots, home


def test_the_home_of_a_test_is_not_the_accounts():
    for found in (Path.home(), Path("~").expanduser(), home.user_home()):
        assert found.resolve() != accountroots.account_home()
    assert Path.home() == Path(os.environ["HOME"])


def test_a_test_that_moves_home_moves_it_for_every_reader(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    assert Path.home() == tmp_path and Path("~/x").expanduser() == tmp_path / "x"
    if os.name == "nt":
        assert Path(os.environ["APPDATA"]).is_relative_to(tmp_path) and Path(os.environ["LOCALAPPDATA"]).is_relative_to(tmp_path)


def test_moving_home_leaves_the_installed_toolchains_where_they_were(tmp_path):
    with pytest.MonkeyPatch.context() as mp:
        for name in ("RUSTUP_HOME", "CARGO_HOME", "UV_CACHE_DIR"):
            mp.delenv(name, raising=False)
        mp.setenv("LOCALAPPDATA", str(tmp_path / "local"))
        home_guard.move_home(mp, tmp_path / "away")
        found = [os.environ.get(name) for name in ("RUSTUP_HOME", "CARGO_HOME", "UV_CACHE_DIR")]
    account = accountroots.account_home()
    assert found == ([str(account / ".rustup"), str(account / ".cargo"), str(tmp_path / "local" / "uv" / "cache")]
                     if os.name == "nt" else [None, None, None])


def test_the_account_s_roots_do_not_follow_the_home_variables(tmp_path, monkeypatch):
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(tmp_path))
    assert accountroots.account_roots()[0] == accountroots.account_home() / ".poolhouse"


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


def test_what_every_test_file_loads_leaves_its_result_storable():
    """A name the reuse runner cannot observe, in a helper ``conftest.py`` imports, stops every test file's result being stored."""
    root = Path(__file__).resolve().parents[1]
    members, _ = keys.Closures(root).closure(["tests/conftest.py"])
    assert "tests/home_guard.py" in members
    assert [p for p in members if p.startswith("tests/") and keys.UNSEEN.search(keys.text_of(root / p))] == []
