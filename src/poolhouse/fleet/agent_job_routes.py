"""The local-model agent runs a page shows, read from their records (`poolhouse.agent_job_record`): ``/ui/agent-jobs`` lists this computer's,
with the backlog jobs as the job commands last listed them and the projects an agent may be started in, and ``/ui/agent-jobs/NAME?after=N`` is
one run and the next events of its record. A POST of ``{"text": ...}`` to a running one is the owner's message to it, sent as the person's own
session (`poolhouse.agent_job_steer.from_person`), which the run reads after a tool call; ``{"stop": true}`` stops it; a POST of
``{"project": BOARD, "task": ...}`` to the list starts one.

``/ui/agent-devices`` is the same for the pool's other devices (`fleet.agent_devices`), and a POST of ``{"op": ...}`` to
``/ui/agent-devices/DEVICE`` reads, steers, stops or starts there. Everything that does something, and everything of another device, is taken
only from a page signed in with a credential. All of it is answered to this computer alone: a record holds the commands a run made and what
they printed."""

from __future__ import annotations

import re
from importlib import import_module
from typing import Any

from poolhouse import agent_job_record, backlog_ledger

ROUTE = re.compile(rf"/ui/agent-jobs(?:/({agent_job_record.NAME.pattern}))?")
DEVICES = re.compile(r"/ui/agent-devices(?:/([0-9a-f]{64}))?")
RUNS = "poolhouse.agent_devices"
"""What reads and acts on runs, here and on other devices: it speaks to the workspace board, a layer above this one, so it is loaded by name."""


class AgentJobRoutes:
    def route(self) -> bool:
        here, there = ROUTE.fullmatch(self.path), DEVICES.fullmatch(self.path)
        if here is None and there is None:
            return super().route()
        if self.client_ip not in {"127.0.0.1", "::1"} or not self.ui.host_ok(self.host_header):
            self.send(403, {"error": "agent runs are shown on the computer that runs them"})
            return True
        if (there or self.method != "GET") and not self.ui.credentialed(self.cookie):
            self.send(401, {"error": "sign in from the Poolhouse window first"})
            return True
        agent_devices = import_module(RUNS)
        try:
            self.send(200, self._there(agent_devices, there[1]) if there else self._here(agent_devices, here[1]))
        except agent_devices.Refused as no:
            self.send(no.status, {"error": no.why})
        return True

    def _here(self, agent_devices: Any, name: str | None) -> dict[str, Any]:
        if self.method == "GET":
            if name is None:
                return {"runs": agent_devices.listing(), "jobs": backlog_ledger.published(), "projects": self._projects(agent_devices)}
            return agent_devices.shown(name, self.asked("after", "0"))
        if self.method != "POST":
            raise agent_devices.Refused(405, "a message goes to one run")
        asked = self._object()
        if name is None:
            return agent_devices.start(agent_devices.client_of(self.ui.pool.state), str(asked.get("project") or ""), asked.get("task"),
                                       edit=asked.get("edit") is True)
        return agent_devices.stop(name) if asked.get("stop") is True else agent_devices.steer(name, asked.get("text"))

    def _there(self, agent_devices: Any, device: str | None) -> dict[str, Any]:
        identity = getattr(self.ui, "studio_identity", None)   # the certificate this daemon serves with, where it was given one
        asking = agent_devices.Asking(self.ui.pool, identity() if identity else None)
        try:
            if device is None and self.method == "GET":
                return {"devices": asking.everywhere()}
            if device is None or self.method != "POST":
                raise agent_devices.Refused(405, "a question goes to one device")
            return asking.ask(device, {key: value for key, value in self._object().items() if key != "key"})
        except (PermissionError, OSError) as why:   # a device in no pool has no others to ask
            if self.method == "GET":
                return {"devices": []}
            raise agent_devices.Refused(502, str(why)) from None

    def _projects(self, agent_devices: Any) -> list[dict[str, str]]:
        try:
            return [{"board": each["board"], "name": each["name"]} for each in
                    agent_devices.projects(agent_devices.client_of(self.ui.pool.state))]
        except (OSError, ValueError, KeyError, AttributeError):   # no node to ask: the list of runs is still shown
            return []

    def _object(self) -> dict[str, Any]:
        asked = self.body()
        return asked if isinstance(asked, dict) else {}
