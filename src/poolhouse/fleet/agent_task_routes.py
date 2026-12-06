"""The local-model agent runs of this account, read from their records (`poolhouse.agent_task_record`): ``/ui/agent-tasks`` lists them, with the
session cards as the card commands last listed them, and ``/ui/agent-tasks/NAME?after=N`` is one run and the next events of its record. A POST of
``{"text": ...}`` to a running one is the owner's message to it, sent as the person's own session (`poolhouse.agent_task_steer.from_person`), which
the run reads after a tool call. It is taken only from a page signed in with a credential, and nothing else gives a message the owner's label.
All of it is answered to this computer alone: a record holds the commands a run made and what they printed."""

from __future__ import annotations

import re
from importlib import import_module

from poolhouse import agent_task_record, cards_ledger
from poolhouse.errors import Error

ROUTE = re.compile(rf"/ui/agent-tasks(?:/({agent_task_record.NAME.pattern}))?")


MOST = 4000
"""The characters of one message, which is what the record keeps of a text."""
ENDED = "This run has ended and cannot be steered."
STEER = "poolhouse.agent_task_steer"
"""What sends a message: it speaks to the workspace board, a layer above this one, so it is loaded by name when a message is sent."""


class AgentTaskRoutes:
    def route(self) -> bool:
        match = ROUTE.fullmatch(self.path)
        if match is None:
            return super().route()
        if self.client_ip not in {"127.0.0.1", "::1"} or not self.ui.host_ok(self.host_header):
            self.send(403, {"error": "agent runs are shown on the computer that runs them"})
            return True
        name = match[1]
        if self.method != "GET" and not (self.method == "POST" and name):
            self.send(405, {"error": "a message goes to one run; everything else here is read-only"})
            return True
        if name is None:
            runs = sorted(agent_task_record.runs(), key=lambda run: not run["live"])
            self.send(200, {"runs": runs, "cards": cards_ledger.published()})
            return True
        seen = agent_task_record.view(name)
        if not seen:
            self.send(404, {"error": "no such agent run"})
            return True
        if self.method == "POST":
            self._steer(name, seen["live"])
            return True
        after = self.asked("after", "0")
        events, following, more = agent_task_record.read(name, int(after) if after.isdecimal() and len(after) < 16 else 0)
        self.send(200, {"run": seen, "events": events, "next": following, "more": more})
        return True

    def _steer(self, name: str, live: bool) -> None:
        if not self.ui.credentialed(self.cookie):
            self.send(401, {"error": "sign in from the Poolhouse window to send a message"})
            return
        asked = self.body()
        text = asked.get("text") if isinstance(asked, dict) else None
        text = text.strip() if isinstance(text, str) else ""
        if not text or len(text) > MOST:
            self.send(400, {"error": f"write a message of at most {MOST} characters"})
        elif not live:
            self.send(409, {"error": ENDED})
        else:
            try:
                self.send(200, {"sent": import_module(STEER).from_person(name, text)})
            except (Error, OSError, ValueError, KeyError) as why:
                self.send(502, {"error": f"not sent: {why}"})
