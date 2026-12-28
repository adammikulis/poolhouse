"""Turn this device's test shards off or back on, and see whose tests it takes:

    python -m poolhouse.testfarm.consent off | on | status [--json]

Nothing here is needed for tests to run: a device takes tests from, and sends them to, every member of its pool that a person let in (founded it,
or joined with a code or a tap; never one that joined under policy `open`), with no approval. This is the one switch a person, or an agent on the
person's order, has to opt a device out: `off` stops the next upload and the next send at once, `on` takes it back, and it replaces a
`shards.json` of an older shape (which reads as off) with no migration. It asks nobody: the node writes it to the pool board. The Python 3.13
and the package folder that run a shard are the ones the node was started with; nothing here sets them.
"""

from __future__ import annotations

import json
import sys

from poolhouse import node_health
from poolhouse.board import person, person_key, session as board_session
from poolhouse.board.client import Client, NodeError
from poolhouse.log import say
from poolhouse.testfarm.client import ShardError, pool_devices

ACTIONS = ("on", "off", "status")
USAGE = "usage: python -m poolhouse.testfarm.consent off | on | status [--json]"


def switch(action: str, client: Client | None = None) -> dict:
    """Apply ``action`` through this device's node; what the node now holds. The switch is the device's, so it needs no project."""
    state = node_health.default_state()
    session = board_session.device(client or Client(state, person=person_key.provider(state, acting=person.acting(state))))
    params: dict = {"mode": action} if action in ("on", "off") else {}
    return session.client.call("shard_consent", "", session.token, **params)


def options(argv: list[str]) -> dict | None:
    """The command line as a dict (``action``, ``json``), or None when it is malformed."""
    found: dict = {"action": "", "json": ""}
    for word in argv:
        if word == "--json":
            found["json"] = "1"
        elif not found["action"] and word in ACTIONS:
            found["action"] = word
        else:
            return None
    return found if found["action"] else None


def describe(held: dict, names: dict[str, str] | None = None) -> str:
    """The line a person reads: whether this device is on, and the members whose tests it takes now (``names`` maps a fingerprint to its pool name)."""
    names = names or {}
    taken = [names.get(fp) or fp[:12] for fp in held.get("accepts", [])]
    who = f"takes tests from {len(taken)} device(s): {', '.join(taken)}" if taken else "takes tests from no device"
    if held["mode"] == "off":
        return f"test shards: off here, {who}"
    return f"test shards: on, {who} (python {held['python']}, code {held['source']})"


def run(argv: list[str]) -> int:
    """Set or show the switch; 1 when the node refuses, 2 for a usage error."""
    given = options(argv)
    if given is None:
        say(USAGE)
        return 2
    try:
        held = switch(given["action"])
        names = {} if given["json"] else {d["fingerprint"]: d["name"] for d in pool_devices()}
    except (NodeError, ShardError) as exc:
        say(f"test shards: {exc}")
        return 1
    say(json.dumps(held) if given["json"] else describe(held, names))
    return 0


if __name__ == "__main__":
    sys.exit(run(sys.argv[1:]))
