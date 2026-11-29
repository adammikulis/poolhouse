"""Turn this device's test shards off or back on, and see whose tests it takes:

    python -m poolhouse.testfarm.consent off | on [--python PATH] [--repo PATH] | status [--json]

Nothing here is needed for tests to run: a device takes tests from, and sends them to, every member of its pool that a person let in (founded it,
or joined with a code or a tap; never one that joined under policy `open`), with no approval. This is the one switch a person, or an agent on the
person's order, has to opt a device out: `off` stops the next upload and the next send at once, `on` takes it back. It asks nobody: the node
writes it to the pool board. ``--python`` and ``--repo`` name a Python 3.13 and a checkout other than the ones that started the node.
"""

from __future__ import annotations

import json
import sys

from poolhouse import node_launch
from poolhouse.board import person, person_key, session as board_session
from poolhouse.board.client import Client, NodeError
from poolhouse.log import say
from poolhouse.testfarm.client import ShardError, pool_devices

ACTIONS = ("on", "off", "status")
USAGE = "usage: python -m poolhouse.testfarm.consent off | on [--python PATH] [--repo PATH] | status [--json]"


def switch(action: str, python: str = "", repo: str = "", client: Client | None = None) -> dict:
    """Apply ``action`` through this device's node; what the node now holds. The switch is the device's, so it needs no project."""
    state = node_launch.default_state()
    session = board_session.device(client or Client(state, person=person_key.provider(state, acting=person.acting(state))))
    params: dict = {"mode": action} if action in ("on", "off") else {}
    if python:
        params["python"] = python
    if repo:
        params["repo"] = repo
    return session.client.call("shard_consent", "", session.token, **params)


def options(argv: list[str]) -> dict | None:
    """The command line as a dict (``action``, ``python``, ``repo``, ``json``), or None when it is malformed."""
    found: dict = {"action": "", "python": "", "repo": "", "json": ""}
    words = iter(argv)
    for word in words:
        if word in ("--python", "--repo"):
            value = next(words, "")
            if not value or value.startswith("-"):
                return None
            found[word[2:]] = value
        elif word == "--json":
            found["json"] = "1"
        elif not found["action"] and word in ACTIONS:
            found["action"] = word
        else:
            return None
    if (found["python"] or found["repo"]) and found["action"] != "on":
        return None
    return found if found["action"] else None


def describe(held: dict, names: dict[str, str] | None = None) -> str:
    """The line a person reads: whether this device is on, and the members whose tests it takes now (``names`` maps a fingerprint to its pool name)."""
    names = names or {}
    taken = [names.get(fp) or fp[:12] for fp in held.get("accepts", [])]
    who = f"takes tests from {len(taken)} device(s): {', '.join(taken)}" if taken else "takes tests from no device"
    if held["mode"] == "off":
        return f"test shards: off here, {who}"
    return f"test shards: on, {who} (python {held['python']}, checkout {held['repo']})"


def run(argv: list[str]) -> int:
    """Set or show the switch; 1 when the node refuses, 2 for a usage error."""
    given = options(argv)
    if given is None:
        say(USAGE)
        return 2
    try:
        held = switch(given["action"], given["python"], given["repo"])
        names = {} if given["json"] else {d["fingerprint"]: d["name"] for d in pool_devices()}
    except (NodeError, ShardError) as exc:
        say(f"test shards: {exc}")
        return 1
    say(json.dumps(held) if given["json"] else describe(held, names))
    return 0


if __name__ == "__main__":
    sys.exit(run(sys.argv[1:]))
