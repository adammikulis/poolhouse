"""Sharing one project's board with another computer of the pool: `poolhouse project share`, `join` and `unshare`.

The node decides who may share and what counts as an offer (``app/poolhouse-node/src/sharing.rs``). Two computers sync a board only when both hold
it and each shares it: `share` does the first computer's half, and the node offers the board to the second; `join` registers that computer's
checkout on the offered board and does the second half. An offer only says where a board is: a matching folder name picks among offers and grants
nothing.
"""

from __future__ import annotations

import contextlib
import os
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from poolhouse import caller, errors
from poolhouse.board import person, place, session as sessions
from poolhouse.board.client import Client, Denied, NodeError

__all__ = ["Joined", "acting", "join", "member", "share"]


@dataclass(frozen=True, slots=True)
class Joined:
    """What `join` did: the board the folder is on, the computer it is now shared with, and the board the folder left (empty when it was on none
    or on this one already) with the entries of work that stay on it."""

    board: str
    device: str
    left: str = ""
    left_entries: int = 0


def acting(client: Client, board: str, *, token_file: str = "", agent: str = "") -> sessions.Session:
    """The caller's own session on ``board``: the agent's where the process is an agent's, else the person's of this terminal."""
    if token_file or agent or caller.marked() or os.environ.get(sessions.AGENT_ENV) or os.environ.get(sessions.TOKEN_ENV):
        return sessions.connect(token_file=token_file, agent=agent, board=board, client=client)
    return person.on(client, board)


def member(client: Client, device: str) -> dict[str, Any]:
    """The one other active computer of this pool that ``device`` names, by name or fingerprint."""
    others = [m for m in client.call("pool_status")["members"] if m["status"] == "active" and not m["self"]]
    found = [m for m in others if device in (m["name"], m["fingerprint"])]
    if len(found) != 1:
        there = ", ".join(str(m["name"]) for m in others) or "none"
        raise errors.Denied(f"{'no' if not found else 'more than one'} other computer of this pool is called {device!r} (there: {there})")
    return dict(found[0])


def share(session: sessions.Session, device: str, *, shared: bool = True) -> dict[str, Any]:
    """Share the board of ``session`` with the computer ``device`` of this pool, or with ``shared=False`` stop; that computer. What was already
    sent stays with it."""
    if session.board == place.DEVICE:
        raise errors.Denied("the device board is no project's: run this in a project's folder")
    target = member(session.client, device)
    session.call("board_share", device=target["fingerprint"], board=session.board, shared=shared)
    return target


def _offer(offers: list[dict[str, str]], tree: Path, source: str) -> dict[str, str]:
    """The one offer that is for the checkout ``tree``: by the name of its folder, among those of the computer ``source`` when one is named, whose
    only offer is taken whatever its folder is called."""
    if source:
        offers = [each for each in offers if source in (each["name"], each["device"])]
    if not offers:
        nothing = f"{source} offers this computer no project" if source else "no other computer of this pool has offered this computer a project"
        raise errors.Denied(f"{nothing}: on the computer that has it, run `poolhouse project share <this computer>` in the project's folder, "
                            "then try again once they have synced")
    named = [each for each in offers if place.word(each["folder"]) == place.word(tree.name)]
    if not named and source and len(offers) == 1:
        named = offers
    if len(named) != 1:
        listed = ", ".join(f"{each['folder']!r} from {each['name']}" for each in offers)
        which = "none of the offers is for" if not named else "more than one offer is for"
        raise errors.Denied(f"{which} a project named {tree.name!r} (offered: {listed}); `--from DEVICE` picks the computer")
    return named[0]


def _places(client: Client, board: str) -> list[str]:
    """The places of the registered project ``board``, each as ``kind path``; empty when this computer holds none."""
    return [f"{source['kind']} {str(source['path']).removeprefix(chr(92) * 2 + '?' + chr(92))}"
            for row in client.call("project_list") if str(row["id"]) == board for source in row["sources"]]


def _written(session: sessions.Session) -> int:
    """The entries of work on the board of ``session``: everything but who registered and the node's own record."""
    return sum(int(count) for kind, count in session.status()["entries"].items() if kind not in ("identity", "audit"))


def join(client: Client, where: Path, *, source: str, session: Callable[[str], sessions.Session],
         drop: Callable[[str], object]) -> Joined:
    """Register the checkout ``where`` is in under the board another computer offers for it, and share that board back.

    ``session`` gives the caller's session on a board and ``drop`` removes this folder's registration. Nothing is merged or deleted: a board the
    folder was on stays on disk. Whatever is refused leaves the registration as it was.
    """
    found = place.board_id(where)
    if found is None:
        raise errors.Denied("`project join` runs in the project's checkout: this folder is in no git repository")
    tree = found[1]
    try:
        current = place.at_path(client, where)
    except Denied:
        current = ""
    offer = _offer(session(current or place.DEVICE).call("project_offers")["offers"], tree, source)
    board, name = offer["board"], offer["name"]
    if current != board and (held := _places(client, board)):
        raise errors.Denied(f"this computer already holds the board {board} for {', '.join(held)}: an offer does not move it here")
    if current and current != board:
        mine = _places(client, current)
        if len(mine) != 1 or os.path.normcase(mine[0]) != os.path.normcase(f"git {tree}"):
            raise errors.Denied(f"this folder's board {current} is registered as more than this checkout ({', '.join(mine)}): nothing was changed")
    here = session(board)
    if not source and (written := _written(here)):
        raise errors.Denied(f"this computer already holds {written} entries of work on the board {board}, and joining would send them to "
                           f"{name}: run it again with `--from {name}` to do that")
    share(here, offer["device"])
    if current == board:
        return Joined(board, name)
    left = _written(session(current)) if current else 0
    registered = False
    try:
        if current:
            drop(str(tree))
        place.take(client, where, tree, board=board)
        registered = True
    finally:
        if not registered:  # put the folder back on its board and take the share back
            if current:
                with contextlib.suppress(NodeError):
                    place.take(client, where, tree, board=current)
            with contextlib.suppress(NodeError):
                share(here, offer["device"], shared=False)
    return Joined(board, name, current, left)
