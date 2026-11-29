"""``python -m poolhouse.lead_mcp --state DIR --board B --lead L --name N [--home DIR --source DIR]``: the stdio MCP server `lead` of a delegate.

Its two tools, `ask` and `note`, go to the session that started the delegate, as the delegate's own session. A delegate with its project's memory
(``--source`` the project, ``--home`` the account's home, where the memory's key is found) has `recall` and `remember` besides
(`poolhouse.delegate_memory`). It reads standard input and writes standard output, and listens on no port.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Mapping, Sequence
from typing import IO, Any

from poolhouse import delegate_memory, delegate_store as store, files, lead_bridge, node_launch
from poolhouse.board.client import NodeError
from poolhouse.errors import Denied
from poolhouse.isolation import client, session_verbs
from poolhouse.workspace.harness_session import HarnessSession

__all__ = ["news", "run"]


def _bridge(board: str, lead: str, name: str, cursor: Mapping[str, int] | None = None) -> lead_bridge.Bridge:
    """Delegate ``name``'s own session on ``board`` as its two ways to ``lead``."""
    mine = HarnessSession(name, board=board, state=node_launch.default_state())
    return lead_bridge.Bridge(mine.session(), lead, name, lambda said, detail="": store.set_status(name, said, detail), cursor)


def news(board: str, lead: str, name: str) -> str:
    """What ``lead`` sent delegate ``name`` since the last call, headed as the lead's, for its hook to add to a tool's result; empty for none.
    Where it was read to is kept in the delegate's folder, so each pass goes on from there."""
    kept = store.folder(name) / "inbox.json"
    held = files.read_json(kept, {})
    bridge = _bridge(board, lead, name, held if isinstance(held, dict) else {})
    said = bridge.news()
    files.write_json(kept, bridge.cursor)
    return said


def run(argv: Sequence[str] | None = None, stdin: IO[str] | None = None, stdout: IO[str] | None = None) -> int:
    """Serve the delegate's tools until standard input ends."""
    words = list(sys.argv[1:] if argv is None else argv)
    given = dict(zip(words[::2], words[1::2], strict=True))
    state, board, lead, name = (given[key] for key in ("--state", "--board", "--lead", "--name"))
    source = given.get("--source", "")
    os.environ["POOLHOUSE_HOME"] = state   # the delegate's own home holds no state
    if "--home" in given:
        os.environ["HOME"] = given["--home"]
    verbs = {**session_verbs.LEAD, **(session_verbs.MEMORY if source else {})}
    held: list[lead_bridge.Bridge] = []

    def bridge() -> lead_bridge.Bridge:
        if not held:
            held.append(_bridge(board, lead, name))
        return held[0]

    handler = lead_bridge.reach(bridge).run

    def listed() -> list[dict[str, Any]]:
        return [client.tool(tool, verb.help, verb.argument, verb.hint) for tool, verb in verbs.items()]

    def called(tool: str, arguments: Mapping[str, Any]) -> tuple[bool, str]:
        try:
            if source and tool == "recall":
                return True, delegate_memory.recall(name, source, str(arguments["query"]))
            if source and tool == "remember":
                return True, delegate_memory.propose(name, str(arguments["fact"]))
            return True, str(handler(tool, arguments))
        except (Denied, NodeError, OSError, RuntimeError, ValueError, KeyError, ImportError) as why:
            return False, f"{tool} failed: {type(why).__name__}"

    return client.serve(client.Streams(stdin or sys.stdin, stdout or sys.stdout, sys.stderr), listed, called)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(run())
