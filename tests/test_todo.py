"""The task list of a project folder: edited in the app, taken by agents in the order shown."""

from __future__ import annotations

import pytest

from poolhouse import delegate


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.setenv("POOLHOUSE_HOME", str(tmp_path / "home"))
    root = tmp_path / "scratch"
    (root / ".git").mkdir(parents=True)
    return root


def test_the_order_shown_is_the_order_taken_and_a_held_task_waits(project):
    from poolhouse.fleet import todo

    for text in ("PLUMBING first", "PLUMBING second", "PLUMBING third"):
        todo.change(project, {"action": "add", "text": text})
    first, second, third = [row["id"] for row in todo.items(project)]
    todo.change(project, {"action": "move", "id": third, "to": 0})
    todo.change(project, {"action": "hold", "id": third, "held": True})
    todo.change(project, {"action": "edit", "id": first, "text": "PLUMBING first, edited"})
    todo.change(project, {"action": "delete", "id": second})
    assert [(row["text"], row["held"]) for row in todo.items(project)] == [("PLUMBING third", True), ("PLUMBING first, edited", False)]
    assert todo.take(project, "qwen-aaaaaa")["id"] == first
    assert todo.take(project, "qwen-bbbbbb") is None
    assert todo.items(project)[1]["taken"] == "qwen-aaaaaa"
    inside = project / "src"
    inside.mkdir()
    assert todo.items(inside) == todo.items(project), "a folder of the project reads the project's list"
    assert sorted(project.iterdir()) == [project / ".git", inside], "nothing is written into the project"


@pytest.mark.parametrize("doc", [{"action": "add", "text": "  "}, {"action": "edit", "id": "nope", "text": "x"}, {"action": "launch"}])
def test_a_change_that_names_nothing_is_refused(project, doc):
    from poolhouse.fleet import todo

    with pytest.raises(ValueError):
        todo.change(project, doc)


def test_an_agent_takes_the_next_task_and_finishes_it_by_command(project, capsys):
    assert delegate.main(["todo", "--project", str(project), "--add", "PLUMBING write the test"]) == 0
    assert delegate.main(["todo", "--project", str(project), "--next", "qwen-aaaaaa"]) == 0
    said = capsys.readouterr()
    assert "PLUMBING write the test" in said.out + said.err
    from poolhouse.fleet import todo

    [row] = todo.items(project)
    assert delegate.main(["todo", "--project", str(project), "--done", row["id"]]) == 0
    assert todo.items(project) == []
