"""`poolhouse project share`, `join` and `unshare` between two computers with real nodes: one project's board, and no other, reaches the other
computer once both have shared it, with no id typed; nothing is repointed quietly, and a helper shares nothing."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest
from computers_kit import computers
from testfarm_kit import until

import poolhouse as ph
from poolhouse import caller, cli, errors
from poolhouse.board import place, session as sessions, sharing
from poolhouse.board.client import Client, Invalid
from poolhouse.isolation import ancestry

pytest_plugins = ["node_kit"]

SYNC_WAIT_S = 75


@pytest.fixture
def two(node_binary, monkeypatch):
    with computers(node_binary, monkeypatch, "127.0.0.1", "127.0.0.1") as both:
        monkeypatch.delenv(place.BOARD_ENV, raising=False)  # the board is the checkout's, which is what a person has
        for marker in caller.AGENT_MARKERS:
            monkeypatch.delenv(marker, raising=False)
        yield both


def one_pool(a, b) -> tuple[str, str]:
    """``b`` joins the pool ``a`` makes, with its code; the names the pool lists them under, ``a`` first."""
    a.use()
    ph.pool.found("home")
    code = ph.pool.add_device(role="owner")["code"]
    b.use()
    ph.pool.join("127.0.0.1", code, port=a.port)
    a.use()
    until("both computers to be listed", SYNC_WAIT_S, lambda: len(ph.pool.members()) == 2)
    named = {m.this_device: m.name for m in ph.pool.members()}
    return named[True], named[False]


def checkout(path: Path) -> Path:
    path.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(path)], check=True)
    return path.resolve()


class Side:
    """One computer's lead agent in its checkout. A call of either computer is made as that computer's own agent: the sessions of the two
    differ, as they do on two real computers."""

    def __init__(self, monkeypatch, computer, folder: Path, agent: str):
        self.monkeypatch, self.computer, self.folder, self.agent = monkeypatch, computer, folder, agent
        self.client = Client(computer.state)

    def here(self) -> Client:
        self.computer.use()
        self.monkeypatch.chdir(self.folder)
        self.monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", self.agent)
        return self.client

    def board(self) -> str:
        return place.resolve(self.here(), self.folder)

    def on(self, board: str) -> sessions.Session:
        return sharing.acting(self.here(), board)

    def texts(self, board: str) -> list[str]:
        return [e.fields["body"] for e in self.on(board).read(kind="message").entries]

    def say(self, board: str, body: str) -> None:
        self.on(board).post("#general", "status", body)

    def offers(self) -> list:
        return self.on(place.DEVICE).call("project_offers")["offers"]

    def sync(self) -> None:
        self.on(place.DEVICE).call("sync_now")


def project(capsys, side: Side, *argv: str) -> tuple[int, str]:
    """`poolhouse project ARGV` as ``side``: its exit status and everything it said."""
    side.here()
    capsys.readouterr()
    status = cli.main(["project", *argv])
    said = capsys.readouterr()
    return status, said.out + said.err


def both_sync(a: Side, b: Side, what: str, ready) -> None:
    def round_of():
        b.sync()
        a.sync()
        return ready()
    until(what, SYNC_WAIT_S, round_of)


def await_offer(side: Side) -> None:
    def offered():
        side.sync()
        return side.offers()
    until("the offer to reach the other computer", SYNC_WAIT_S, offered)


@pytest.mark.slow
def test_a_shared_project_is_joined_with_no_id_typed_and_its_board_alone_crosses(two, tmp_path, monkeypatch, capsys):
    a, b = two
    name_a, name_b = one_pool(a, b)
    theirs = Side(monkeypatch, a, checkout(tmp_path / "a" / "Sample_tool"), "lead-a")
    mine = Side(monkeypatch, b, checkout(tmp_path / "b" / "sample-tool"), "lead-b")

    own = mine.board()
    mine.say(own, "kept on the second computer")
    status, said = project(capsys, mine, "join")
    assert status != 0 and "no other computer of this pool has offered this computer a project" in said, said
    assert place.at_path(mine.here(), mine.folder) == own, "a refused join changes nothing"

    board = theirs.board()
    assert board != own, "the same project has another id on each computer"
    theirs.say(board, "from the first computer")
    secret = checkout(tmp_path / "a" / "secret")
    theirs.say(place.resolve(theirs.here(), secret), "never shared")

    theirs.on(board).register(sessions.Native("", sessions.SUBAGENT_HARNESS, "kid"))
    monkeypatch.setenv(sessions.SUBAGENT_ENV, "kid")
    status, said = project(capsys, theirs, "share", name_b)
    assert status == 3 and "the session that started it" in said, said
    monkeypatch.delenv(sessions.SUBAGENT_ENV)

    status, said = project(capsys, theirs, "share", name_b)
    assert status == 0 and "poolhouse project join" in said and "Every computer of the pool can see" in said, said

    await_offer(mine)
    status, said = project(capsys, mine, "join")
    assert status == 0, said
    assert f"on the board {board}, shared with {name_a}" in said and f"It was on the board {own} (1 entries of work)" in said, said
    assert f"--board {own}" in said
    assert place.at_path(mine.here(), mine.folder) == board
    assert mine.texts(own) == ["kept on the second computer"], "the board left behind is still there, unmerged"

    both_sync(theirs, mine, "the project's messages to cross", lambda: "from the first computer" in mine.texts(board))
    assert "kept on the second computer" not in mine.texts(board)
    mine.say(board, "from the second computer")
    both_sync(theirs, mine, "the answer to cross back", lambda: "from the second computer" in theirs.texts(board))
    assert [str(r["id"]) for r in mine.here().call("project_list")] == [board], "no other project came with it"

    status, said = project(capsys, theirs, "unshare", name_b)
    assert status == 0 and "What was already copied there stays there." in said, said
    theirs.say(board, "after the second computer was told no more")
    theirs.say(place.DEVICE, "the device board still crosses")
    both_sync(theirs, mine, "the device board to cross", lambda: "the device board still crosses" in mine.texts(place.DEVICE))
    assert "after the second computer was told no more" not in mine.texts(board)
    assert "from the first computer" in mine.texts(board)


@pytest.mark.slow
def test_a_board_this_computer_already_wrote_on_is_shared_only_when_the_computer_is_named(two, tmp_path, monkeypatch, capsys):
    a, b = two
    name_a, name_b = one_pool(a, b)
    theirs = Side(monkeypatch, a, checkout(tmp_path / "a" / "tool"), "lead-a")
    mine = Side(monkeypatch, b, checkout(tmp_path / "b" / "tool"), "lead-b")
    board = theirs.board()
    assert project(capsys, theirs, "share", name_b)[0] == 0
    await_offer(mine)
    mine.say(board, "written here before joining")
    status, said = project(capsys, mine, "join")
    assert status != 0 and f"--from {name_a}" in said and "1 entries of work" in said, said
    assert mine.here().call("project_list") == [], "nothing was registered"
    status, said = project(capsys, mine, "join", "--from", name_a)
    assert status == 0 and place.at_path(mine.here(), mine.folder) == board, said


@pytest.mark.slow
def test_an_offer_under_another_projects_board_id_is_refused_and_takes_nothing_of_it(two, tmp_path, monkeypatch, capsys):
    a, b = two
    name_a, name_b = one_pool(a, b)
    theirs = Side(monkeypatch, a, checkout(tmp_path / "a" / "notes"), "lead-a")
    private = Side(monkeypatch, b, checkout(tmp_path / "b" / "private"), "lead-b")
    held = private.board()
    private.say(held, "only this computer's")
    mine = Side(monkeypatch, b, checkout(tmp_path / "b" / "notes"), "lead-b")
    place.take(theirs.here(), theirs.folder, theirs.folder, board=held)  # the other computer offers its folder as this one's other board
    assert project(capsys, theirs, "share", name_b)[0] == 0
    await_offer(mine)
    status, said = project(capsys, mine, "join", "--from", name_a)
    assert status != 0 and "an offer does not move it here" in said, said
    assert [str(row["id"]) for row in mine.here().call("project_list")] == [held], "the folder was not registered"
    for _ in range(3):
        both_sync(theirs, mine, "a round of sync", lambda: True)
    assert "only this computer's" not in theirs.texts(held)


def offer(folder: str, name: str, board: str) -> dict[str, str]:
    return {"folder": folder, "name": name, "device": name * 2, "board": board}


@pytest.mark.parametrize(("offers", "source", "board"), [
    ([offer("Sample_tool", "desk", "one"), offer("other", "desk", "two")], "", "one"),
    ([offer("Sample_tool", "desk", "one"), offer("sample-tool", "lap", "two")], "lap", "two"),
    ([offer("renamed", "desk", "one")], "desk", "one"),
    ([offer("renamed", "desk", "one")], "", "none of the offers"),
    ([offer("Sample_tool", "desk", "one"), offer("sample-tool", "lap", "one")], "", "more than one offer"),
    ([offer("a", "desk", "one"), offer("b", "desk", "two")], "desk", "none of the offers"),
    ([], "", "no other computer of this pool has offered this computer a project"),
    ([offer("sample-tool", "desk", "one")], "lap", "lap offers this computer no project"),
])
def test_a_folder_name_picks_one_offer_and_anything_less_clear_is_refused(offers, source, board):
    tree = Path("/anywhere/sample-tool")
    if " " in board:
        with pytest.raises(errors.Denied, match=board):
            sharing._offer(offers, tree, source)
    else:
        assert sharing._offer(offers, tree, source)["board"] == board


def test_a_projects_board_named_in_a_call_reaches_the_node_as_a_param(workspace_node):
    """`ph.pool.share(device, board=...)` sends the board it names; the node answers about it."""
    lead = workspace_node.member("lead")
    with pytest.raises(Invalid, match="another active member"):
        workspace_node.client.call("board_share", "", lead.token, device="0" * 64, board=workspace_node.board, shared=True)


def test_poolhouse_project_is_the_projects_command(workspace_node, capsys):
    said = []
    for argv in (["project", "list"], ["project", "share"]):
        status = cli.main(argv)
        out = capsys.readouterr()
        said.append((status, out.out + out.err))
    assert said[0][0] == 0 and "no projects" in said[0][1], said
    assert said[1][0] == 2 and "name the computer" in said[1][1], said


def test_the_node_and_the_library_name_the_same_unattended_runners():
    """The node refuses them to share and the library refuses them a launch: one list, in two languages."""
    node = (Path(__file__).resolve().parents[1] / "app" / "poolhouse-node" / "src" / "unattended.rs").read_text(encoding="utf-8")
    listed = node.split("const RUNNERS", 1)[1].split("= [", 1)[1].split("]", 1)[0]
    assert tuple(re.findall(r'"([\w.]+)"', listed)) == ancestry.UNATTENDED
