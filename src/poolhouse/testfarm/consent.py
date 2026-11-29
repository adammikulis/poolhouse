"""Change how this device's node treats test shards, and see whose tests it takes:

    python -m poolhouse.testfarm.consent on [--from DEVICE]... [--python PATH] [--repo PATH]     the default
    python -m poolhouse.testfarm.consent gated [--from DEVICE]...     ask first: only the devices named, one by one
    python -m poolhouse.testfarm.consent allow DEVICE... | deny DEVICE... | off | status [--json]

Nothing here is needed for the default: a device takes tests from, and sends them to, the members a person vouched for in a secure pool
(joined with a code or a tap, or founded it; never one that joined under policy `open`). Run at the device by its person, or by its agent on
the person's order, to change that. A DEVICE is a name from `poolhouse test-devices` or a fingerprint. `gated` takes tests only from the
devices `allow` or `--from` name (each a typed yes), `off` takes none, `deny` refuses one device in any mode, and `on` returns to the default.
Every change is audited on the pool board and the next upload obeys it at once.
"""

from __future__ import annotations

import json
import re
import sys

from poolhouse import node_launch
from poolhouse.board import person, person_key, session as board_session
from poolhouse.board.client import Client, NodeError
from poolhouse.log import say
from poolhouse.testfarm.client import ShardError, choose, pool_devices

ACTIONS = ("on", "gated", "off", "status", "allow", "deny")
MODES = ("on", "gated", "off")
FINGERPRINT = re.compile(r"^[0-9a-f]{64}$")
USAGE = ("usage: python -m poolhouse.testfarm.consent on [--from DEVICE]... | gated [--from DEVICE]... | allow DEVICE... | deny DEVICE... | off | status "
         "[--python PATH] [--repo PATH] [--json]")


def fingerprints(named: list[str]) -> list[str]:
    """The fingerprints of the devices ``named`` (pool names or fingerprints); ShardError when one is not in the pool."""
    if "all" in named:
        raise ShardError("name the devices one by one: `all` is not a device")
    devices = pool_devices()
    return [choose(name, devices)[0]["fingerprint"] if not FINGERPRINT.match(name) else name for name in named]


def switch(action: str, python: str = "", repo: str = "", devices: list[str] | None = None, client: Client | None = None) -> dict:
    """Apply ``action`` through this device's node; what the node now holds. The switch is the device's, so it needs no project."""
    state = node_launch.default_state()
    session = board_session.device(client or Client(state, person=person_key.provider(state, acting=person.acting(state))))
    params: dict = {"mode": action} if action in MODES else {}
    if python:
        params["python"] = python
    if repo:
        params["repo"] = repo
    named = fingerprints(devices or [])
    if action in ("on", "gated", "allow") and named:
        params["allow"] = named
    if action == "deny":
        params["deny"] = named
    return session.client.call("shard_consent", "", session.token, **params)


def options(argv: list[str]) -> dict | None:
    """The command line as a dict (``action``, ``python``, ``repo``, ``json``, ``devices``), or None when it is malformed."""
    found: dict = {"action": "", "python": "", "repo": "", "json": "", "devices": []}
    words = iter(argv)
    for word in words:
        if word in ("--python", "--repo", "--from"):
            value = next(words, "")
            if not value or value.startswith("-"):
                return None
            if word == "--from":
                found["devices"].append(value)
            else:
                found[word[2:]] = value
        elif word == "--json":
            found["json"] = "1"
        elif not found["action"] and word in ACTIONS:
            found["action"] = word
        elif found["action"] in ("allow", "deny") and not word.startswith("-"):
            found["devices"].append(word)
        else:
            return None
    if found["devices"] and found["action"] not in ("on", "gated", "allow", "deny"):
        return None
    if found["action"] in ("allow", "deny") and not found["devices"]:
        return None
    return found if found["action"] else None


def describe(held: dict, names: dict[str, str] | None = None) -> str:
    """The line a person reads: the mode, and the devices whose tests this one takes now (``names`` maps a fingerprint to its pool name)."""
    names = names or {}
    taken = [names.get(fp) or fp[:12] for fp in held.get("accepts", [])]
    who = f"takes tests from {len(taken)} device(s): {', '.join(taken)}" if taken else "takes tests from no device"
    refused = f"; refused: {', '.join(names.get(fp) or fp[:12] for fp in held['denied'])}" if held.get("denied") else ""
    mode = held["mode"]
    if mode == "off":
        return f"test shards: off here, {who}{refused}"
    where = f"(python {held['python']}, checkout {held['repo']})"
    if mode == "gated":
        return f"test shards: gated, takes tests only from the devices a person allowed: {who}{refused} {where}"
    return f"test shards: on, takes tests from the members a person vouched for in a secure pool: {who}{refused} {where}"


def run(argv: list[str]) -> int:
    """Set or show the mode; 1 when the node refuses, 2 for a usage error."""
    given = options(argv)
    if given is None:
        say(USAGE)
        return 2
    try:
        held = switch(given["action"], given["python"], given["repo"], given["devices"])
        names = {} if given["json"] else {d["fingerprint"]: d["name"] for d in pool_devices()}
    except (NodeError, ShardError) as exc:
        say(f"test shards: {exc}")
        return 1
    say(json.dumps(held) if given["json"] else describe(held, names))
    return 0


if __name__ == "__main__":
    sys.exit(run(sys.argv[1:]))
