"""Removing what a box leaves behind: as far as it can be, never raising, and changing nothing outside the tree."""

from __future__ import annotations

import os
import stat

import pytest

from poolhouse import folders

WINDOWS = os.name == "nt"
WHY = "modes refuse no removal on Windows, and a symbolic link there needs a privilege"


@pytest.mark.skipif(WINDOWS, reason=WHY)
def test_removing_a_tree_changes_no_mode_through_a_link_left_in_it(tmp_path):
    outside = tmp_path / "outside"
    outside.write_text("kept\n")
    outside.chmod(0o644)
    held = tmp_path / "tree" / "held"
    held.mkdir(parents=True)
    (held / "link").symlink_to(outside)
    held.chmod(0o500)   # the link cannot be removed, so the removal fails on it
    try:
        folders.remove_tree(tmp_path / "tree")
        assert stat.S_IMODE(outside.stat().st_mode) == 0o644 and outside.read_text() == "kept\n"
    finally:
        held.chmod(0o700)


@pytest.mark.skipif(WINDOWS, reason=WHY)
def test_removing_a_tree_with_a_folder_that_cannot_be_read_removes_the_rest_and_raises_nothing(tmp_path):
    shut = tmp_path / "tree" / "shut"
    shut.mkdir(parents=True)
    (shut / "file").write_text("x\n")
    (tmp_path / "tree" / "other").write_text("y\n")
    shut.chmod(0)
    try:
        folders.remove_tree(tmp_path / "tree")
        assert not (tmp_path / "tree" / "other").exists()
    finally:
        shut.chmod(0o700)
