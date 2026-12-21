"""A person's own folder is theirs to work in, whoever else can write it; Poolhouse's state is never one."""

import os
import subprocess

import pytest

from poolhouse.activity import source_snapshot


@pytest.mark.skipif(os.name != "nt", reason="the looser rule is Windows's")
def test_a_project_folder_another_account_can_write_is_accepted(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    if os.name == "nt":
        subprocess.run(["icacls", str(project), "/grant", "*S-1-1-0:(OI)(CI)M"], check=True, capture_output=True)
    assert source_snapshot.validate_project(project, ()) == project.resolve()


def test_a_folder_holding_poolhouses_state_is_refused_either_way(tmp_path):
    state = tmp_path / "state"
    state.mkdir()
    for folder in (state, tmp_path):
        with pytest.raises(RuntimeError, match="Poolhouse's own state"):
            source_snapshot.validate_project(folder, (state,))


def test_a_protected_folder_is_known_by_what_it_is_and_not_only_by_its_spelling(tmp_path, monkeypatch):
    state = tmp_path / "state"
    (state / "inner").mkdir(parents=True)
    monkeypatch.setattr(type(state), "is_relative_to", lambda *_: False)
    for folder in (state / "inner", state, tmp_path):
        with pytest.raises(RuntimeError, match="Poolhouse's own state"):
            source_snapshot.validate_project(folder, (state,))
