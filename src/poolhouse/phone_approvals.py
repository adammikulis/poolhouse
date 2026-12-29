"""The phone's watch for requests that wait for it: its daemon asks each computer of the pool (`agent_devices`, op ``approvals``) and writes
what waits where the app's service reads it, which posts the notification (`NodeService`).

A computer answers with requests only to the phone whose key chose what waits there (`poolhouse_node::approvals::waits`), so a phone that
chose nothing is told of nothing.
"""

from __future__ import annotations

import threading
import time
from pathlib import Path

from poolhouse import agent_devices, errors, files, home
from poolhouse.board.client import NodeError
from poolhouse.fleet import service_pool
from poolhouse.log import warn

__all__ = ["EVERY_S", "WAITING", "keep", "turn"]

WAITING = "approvals-waiting.json"
"""The file of the state root that lists what waits: ``[{id, title, computer}]``."""
EVERY_S = 15.0


def turn(asking: agent_devices.Asking, path: Path) -> list[dict[str, str]]:
    """Ask every other device what waits for this one and keep the list at ``path``."""
    found = []
    for row in asking.devices():
        try:
            told = asking.ask(row.device, {"op": "approvals"})
        except agent_devices.Refused:   # a computer that is off or gave this phone no project has nothing to show
            continue
        for each in told.get("approvals") or []:
            if isinstance(each, dict) and isinstance(each.get("id"), str) and isinstance(each.get("title"), str):
                found.append({"id": each["id"], "title": each["title"], "computer": row.name})
    files.write_json(path, found)
    return found


def _watch() -> None:
    path = home.state(WAITING)
    said = ""
    while True:
        time.sleep(EVERY_S)
        try:
            turn(agent_devices.Asking(service_pool.default()), path)
            said = ""
        except (errors.Error, NodeError, OSError, ValueError, RuntimeError) as why:   # one failed turn must not end the watch
            if str(why) != said:
                said = str(why)
                warn(f"approvals: {said}")


def keep() -> None:
    """The phone daemon's keeper: watch while it runs."""
    threading.Thread(target=_watch, name="phone-approvals", daemon=True).start()
