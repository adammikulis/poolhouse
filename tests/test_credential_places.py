"""A folder that is, lies in or holds a folder of credentials of the user's home is no place for a coding session, and the cloud sync folders are."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from poolhouse import home, secretpaths
from poolhouse.isolation import places


@pytest.fixture
def account(tmp_path, monkeypatch):
    user = (tmp_path / "account").resolve()
    for folder in (".ssh", ".config/gh", ".config/nvim", "Library/Keychains", "Library/Application Support/Google/Chrome",
                   "Library/CloudStorage/OneDrive-Work/specs", "Library/Mobile Documents/com~apple~CloudDocs/notes",
                   "AppData/Local/Google/Chrome/User Data", "AppData/Local/Temp/run", "Documents"):
        (user / folder).mkdir(parents=True)
    monkeypatch.setattr(home, "user_home", lambda: user)
    return user


def test_the_one_list_names_the_windows_browser_and_credential_folders_the_node_reads_too():
    listed = json.loads((Path(secretpaths.__file__).parent / "data" / "credential-home-dirs.json").read_text())
    assert tuple(listed) == secretpaths.HOME_DIRS
    for entry in ("AppData/Local/Google/Chrome/User Data", "AppData/Local/Microsoft/Edge/User Data", "AppData/Roaming/Microsoft/Vault",
                  "AppData/Roaming/Microsoft/Credentials", "AppData/Roaming/Mozilla/Firefox", "AppData/Local/BraveSoftware"):
        assert entry in listed


@pytest.mark.parametrize("holds", [".config", "Library", "Library/Application Support", "Library/Application Support/Google", "AppData", "AppData/Local",
                                   "AppData/Local/Google"])
def test_a_folder_that_holds_a_folder_of_credentials_is_a_credential_location(account, holds):
    assert places.never(str(account / holds)) == "credential location", holds


@pytest.mark.parametrize("open_place", [".config/nvim", "Library/CloudStorage", "Library/CloudStorage/OneDrive-Work/specs",
                                        "Library/Mobile Documents/com~apple~CloudDocs/notes", "AppData/Local/Temp", "AppData/Local/Temp/run", "Documents"])
def test_cloud_sync_and_plain_folders_stay_places(account, open_place):
    assert places.never(str(account / open_place)) == "", open_place


def test_a_folder_that_is_or_lies_in_one_is_still_refused(account):
    assert places.never(str(account / ".ssh")) == "credential location"
    assert places.never(str(account / ".config/gh/hosts")) == "credential location"


def test_a_folder_is_compared_by_what_it_is_and_not_by_how_its_name_is_spelled(account, monkeypatch):
    """Where the file system folds case ``~/library`` is ``~/Library``: the names are compared by identity, here by a stand-in that folds case."""
    spelled = account / "library"
    monkeypatch.setattr(Path, "samefile", lambda one, other: str(one).lower() == str(other).lower())
    assert secretpaths.holds_home_dir(spelled) == "Library/Keychains"
    assert places.never(str(spelled)) == "credential location"
    assert secretpaths.holds_home_dir(account / "Documents") == ""


@pytest.mark.skipif(not (Path("/System/Volumes/Data").exists()), reason="needs the case-insensitive file system of macOS")
def test_on_a_file_system_that_folds_case_a_differently_cased_name_is_refused_too(tmp_path, monkeypatch):
    user = (tmp_path / "Account").resolve()
    (user / "Library" / "Keychains").mkdir(parents=True)
    if not (user / "LIBRARY").exists():
        pytest.skip("this temporary folder's file system keeps case")
    monkeypatch.setattr(home, "user_home", lambda: user)
    assert secretpaths.holds_home_dir(user / "LIBRARY") == "Library/Keychains"
