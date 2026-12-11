"""What belongs to the device needs no project, and the first command of a session in a repository registers what is missing.

The node is a scripted stand-in for the few plumbing calls these paths make (project lookup, project add, session lookup, register); no model is
involved. The same paths against a real node are walked by the live proof in the pull request.
"""

from __future__ import annotations

import argparse
import os
import subprocess
from pathlib import Path

import pytest

from poolhouse.board import credentials, place, session as board_session
from poolhouse.board.client import Denied, Quota
from poolhouse.testfarm import client as testfarm_client, consent
from poolhouse.workspace import board_cli

NOT_PART = "this directory is not part of a project: register it with project_add"
NO_SESSION = "no session of that harness and id is registered on this board"
NATIVE = "native-session-1"


MOST = 256
"""How many projects a node holds: the node's `MAX_PROJECTS` in app/poolhouse-node/src/registry.rs, mirrored here."""
FULL = ("a node holds as many projects as it may, and no project's folder is gone, so nothing more could be freed "
        f"(the limit is {MOST}, set by MAX_PROJECTS in registry.rs).")
"""What the node says when it is full and no project's folder is gone: `Projects::add` in app/poolhouse-node/src/registry.rs."""


def folder_is_gone(where: str) -> bool:
    """Whether a registered folder is gone: its entries cannot be listed because the name is no folder at all or no
    name at all. A folder whose entries a permission denies — an unmounted volume, any other denial — answers only the
    denial, which is no folder that is gone: the way `Projects::place_readable` in app/poolhouse-node/src/registry.rs
    reads a place."""
    try:
        os.listdir(where)
    except (FileNotFoundError, NotADirectoryError):
        return True
    except OSError:
        return False
    return False


def forget_gone(places: dict[str, str]) -> int:
    """What the node's registry does before it refuses at the bound: forget the projects of ``places`` whose folder
    is gone (`folder_is_gone`), and say how many went. The room they left is what the next registration takes.
    `ScriptedNode` holds this name, so a test of a node that prunes nothing gives it one that does."""
    gone = [each for each, where in places.items() if folder_is_gone(where)]
    for each in gone:
        del places[each]
    return len(gone)


class ScriptedNode:
    """A node that holds the projects and sessions a test gives it, and records every call.

    Its registry is a dict of board -> folder. `project_add` answers as the node's `Projects::add` does: when the
    node is full it first runs `prunes_gone` — by default `forget_gone`, what the fix's registry does before it
    refuses — takes the place, and refuses with the node's own sentence (`FULL`) when that leaves no room."""

    def __init__(self, state: Path, project: str | None = None) -> None:
        self.state = state
        self.person = None
        self.autostart = False
        self.timeout = 2.0
        self.project = project
        self.registry: dict[str, str] = {}
        self.sessions: dict[tuple[str, str], str] = {}
        self.calls: list[tuple[str, str, dict]] = []
        self.most = MOST
        self.prunes_gone = forget_gone
        """The pruner a full registry runs before it refuses (`forget_gone`); a test of the node that prunes nothing
        gives this one a pruner that forgets nothing."""

    def call(self, method: str, board: str = "", token: str = "", **params):
        self.calls.append((method, board, params))
        if method == "project_resolve":
            if self.project is None:
                raise Denied("denied", NOT_PART)
            return {"board": self.project}
        if method == "project_add":
            if len(self.registry) >= self.most:
                self.prunes_gone(self.registry)
            if len(self.registry) >= self.most:
                raise Quota("quota", FULL)
            self.registry[params["id"]] = str(Path(params["path"]).resolve())
            self.project = params["id"]
            return {}
        if method == "session_lookup":
            found = self.sessions.get((board, params["session"]))
            if found is None:
                raise Denied("denied", NO_SESSION)
            return {"name": found, "parent": ""}
        if method == "project_list":
            return [{"id": each, "sources": [{"kind": "git", "path": where}]} for each, where in self.registry.items()]
        if method == "project_remove":
            del self.registry[params["id"]]
            return {}
        if method == "register":
            name = f"agent-{len(self.sessions) + 1:06x}"
            self.sessions[(board, params["session"])] = name
            return {"name": name, "token": f"token-of-{name}", "parent": "", "created": True}
        if method == "shard_consent":
            return {"enabled": True, "allowed": [], "python": params.get("python", ""), "repo": params.get("repo", "")}
        raise AssertionError(f"unscripted call {method}")

    def methods(self) -> list[str]:
        return [method for method, _, _ in self.calls]

    def boards_of(self, method: str) -> list[str]:
        return [board for name, board, _ in self.calls if name == method]


@pytest.fixture
def harness(tmp_path, monkeypatch):
    """A Claude Code session at a directory: its native id in the environment, every other way to be named removed, tokens kept in memory."""
    for name in ("POOLHOUSE_WORKSPACE_AGENT", "POOLHOUSE_WORKSPACE_TOKEN", "POOLHOUSE_SUBAGENT", "CODEX_THREAD_ID", "POOLHOUSE_SESSION_ID",
                 "POOLHOUSE_SESSION_HARNESS", place.BOARD_ENV):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", NATIVE)
    kept: dict[tuple[str, str], str] = {}
    monkeypatch.setattr(credentials, "store", lambda state, board, name, token, parent="": kept.__setitem__((board, name), token))
    monkeypatch.setattr(credentials, "load", lambda state, board, name: kept[(board, name)])
    return tmp_path


def repository(root: Path) -> Path:
    root.mkdir()
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    return root


def test_a_session_outside_every_project_gets_its_own_session_on_the_device_board(harness, monkeypatch):
    node = ScriptedNode(harness)
    monkeypatch.chdir(harness)
    held = board_session.device(node)
    assert held.board == place.DEVICE and held.name.startswith("agent-")
    assert node.boards_of("register") == [place.DEVICE], "the session registered on the device's own board"
    assert "project_add" not in node.methods(), "a device-level session adds no project"
    again = board_session.device(node)
    assert again.name == held.name and node.boards_of("register") == [place.DEVICE], "asked again it is the same session, registered once"


def test_a_session_inside_a_project_keeps_its_project_session(harness, monkeypatch):
    node = ScriptedNode(harness, project="shop-abc123")
    monkeypatch.chdir(harness)
    assert board_session.device(node).board == "shop-abc123"
    assert place.DEVICE not in node.boards_of("register")


def test_the_test_shard_commands_ask_for_the_device_session_not_a_project(harness, monkeypatch):
    node = ScriptedNode(harness)
    monkeypatch.chdir(harness)
    monkeypatch.setattr(consent, "pool_devices", lambda: [])
    held = consent.switch("on", python="/py", repo="/repo", client=node)
    assert held["enabled"] is True and node.boards_of("register") == [place.DEVICE]
    shards = testfarm_client.Shards(board_session.device(node))
    assert shards.session.board == place.DEVICE


def test_the_shards_of_a_command_connect_on_the_device_board(harness, monkeypatch):
    node = ScriptedNode(harness)
    monkeypatch.chdir(harness)
    monkeypatch.setattr(board_session, "Client", lambda *a, **k: node)
    assert testfarm_client.Shards().session.board == place.DEVICE


def command(**over) -> argparse.Namespace:
    return argparse.Namespace(**{"token_file": "", "agent": "", "board": "", **over})


def test_the_first_command_in_a_repository_the_node_does_not_hold_registers_it_and_the_session(harness, monkeypatch):
    node = ScriptedNode(harness)
    repo = repository(harness / "shop")
    monkeypatch.chdir(repo)
    monkeypatch.setattr(board_cli, "Client", lambda *a, **k: node)
    monkeypatch.setattr(board_cli.node_launch, "default_state", lambda: harness)
    held = board_cli.connect(command())
    assert node.methods().count("project_add") == 1 and held.board == node.project and held.name.startswith("agent-")
    assert board_cli.connect(command()).name == held.name and node.methods().count("project_add") == 1, "the second command registers nothing more"


def a_full_node(harness: Path, most: int = MOST) -> ScriptedNode:
    """A scripted node at its limit: projects `p0`..``most``-1, each at the folder ``harness``/p{i}, which the test
    gives or takes away as it please."""
    node = ScriptedNode(harness)
    node.registry = {f"p{i}": str(harness / f"p{i}") for i in range(most)}
    node.most = most
    return node


def test_a_registration_forgets_the_project_whose_folder_is_gone_and_keeps_the_one_whose_folder_only_cannot_be_read(harness, monkeypatch):
    node = a_full_node(harness)
    for i in range(MOST - 2):
        (harness / f"p{i}").mkdir()
    (harness / "p254").mkdir()
    (harness / "p254" / "inside").mkdir()
    os.chmod(harness / "p254", 0o000)
    if os.access(harness / "p254", os.R_OK):
        os.chmod(harness / "p254", 0o755)
        return  # a root process passes the bit: the hold cannot be built here, and a test without it would check nothing
    (harness / "p255").mkdir()
    (harness / "p255").rmdir()  # a scratch clone the node made, and a cleaned workspace left its folder no more
    repo = repository(harness / "shop")
    monkeypatch.chdir(repo)
    board = place.add(node, repo)
    assert "p255" not in node.registry, "the project whose folder is gone is forgotten for the room it left"
    assert "p254" in node.registry, "and the project whose folder only cannot be read keeps its room: it is not gone"
    assert node.registry[board] == str(repo.resolve()) and len(node.registry) == MOST, "the new registration takes the room"
    os.chmod(harness / "p254", 0o755)  # let the folder's own removal clean it


def test_a_registration_at_the_limit_of_folders_that_are_all_there_says_what_holds_the_room(harness, monkeypatch):
    node = a_full_node(harness)
    for i in range(MOST):
        (harness / f"p{i}").mkdir()  # every folder stands there: nothing a registration could free
    (harness / "p0" / "inside").mkdir()
    os.chmod(harness / "p0", 0o000)
    if os.access(harness / "p0", os.R_OK):
        return  # a root process passes the bit, and a test without the hold would check nothing
    repo = repository(harness / "shop")
    monkeypatch.chdir(repo)
    with pytest.raises(Quota) as refused:
        place.add(node, repo)
    assert "nothing more could be freed" in str(refused.value) and "the limit is 256" in str(refused.value), \
        "the refusal says in one plain sentence what happened: no folder was gone, so nothing could be freed, and names the limit"
    assert len(node.registry) == MOST and all(each in node.registry for each in ("p0", "p255")), "a refusal prunes nothing"
    os.chmod(harness / "p0", 0o755)


def test_a_full_node_holds_the_room_a_gone_folder_left_when_it_prunes_nothing(harness, monkeypatch):
    """Unchanged behaviour, pinned with the registry the new tests build: a full node whose pruner forgets nothing
    — the way the node before this change looked at no folder it holds — takes no room back, refuses, and holds
    the gone folder's registration. The refusal itself, at a node that looks at nothing, is pinned at HEAD by
    `a_node_holds_a_bounded_number_of_projects` here and `a_node_holds_a_bounded_number_of_projects` and
    `a_removed_project_frees_its_place_for_another_and_stays_removed_when_reopened` in registry.rs."""
    node = a_full_node(harness)
    for i in range(MOST):
        (harness / f"p{i}").mkdir()
    (harness / "p255").rmdir()  # a scratch clone the node made, and a cleaned workspace left its folder no more
    node.prunes_gone = lambda places: 0  # the node before this change: it looks at no folder it holds, and forgets nothing
    repo = repository(harness / "shop")
    monkeypatch.chdir(repo)
    with pytest.raises(Quota):
        place.add(node, repo)
    assert len(node.registry) == MOST and "p255" in node.registry, "a node that prunes nothing holds the gone folder's registration, and is refused"



def test_a_folder_that_is_no_repository_stays_refused_and_nothing_is_added(harness, monkeypatch):
    node = ScriptedNode(harness)
    monkeypatch.chdir(harness)
    monkeypatch.setattr(board_cli, "Client", lambda *a, **k: node)
    monkeypatch.setattr(board_cli.node_launch, "default_state", lambda: harness)
    with pytest.raises(Denied, match="not part of a project"):
        board_cli.connect(command())
    assert "project_add" not in node.methods()


def test_a_board_that_was_named_is_used_as_named_and_adds_no_project(harness, monkeypatch):
    node = ScriptedNode(harness)
    repo = repository(harness / "shop")
    monkeypatch.chdir(repo)
    monkeypatch.setattr(board_cli, "Client", lambda *a, **k: node)
    monkeypatch.setattr(board_cli.node_launch, "default_state", lambda: harness)
    assert board_cli.connect(command(board="chosen")).board == "chosen"
    assert "project_add" not in node.methods()
