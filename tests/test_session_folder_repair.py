"""A session folder made owner-only the Unix way is narrowed to this account on Windows; one another account can write stays refused."""

import os
import subprocess

import pytest

from poolhouse.board import credentials
from poolhouse.private_path import problem

windows = pytest.mark.skipif(os.name != "nt", reason="Windows permissions")


@windows
def test_a_folder_made_with_the_unix_mode_is_narrowed_to_this_account(tmp_path):
    folder = tmp_path / "client"
    folder.mkdir(mode=0o700)
    assert problem(folder)  # the system and administrator grants, none by name
    assert credentials._directory(folder) == folder
    assert problem(folder) == ""


@windows
def test_a_folder_another_account_can_write_is_still_refused(tmp_path):
    folder = tmp_path / "client"
    folder.mkdir()
    subprocess.run(["icacls", str(folder), "/grant", "*S-1-1-0:(OI)(CI)M"], check=True, capture_output=True)
    with pytest.raises(ValueError, match="private session directory"):
        credentials._directory(folder)
