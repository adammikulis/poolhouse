"""Interventions on an agent: a refusal reaches the model as a tool error at once, with its
reason, nothing waits for an answer, guidance rides on the next turn, and a hook that fails refuses.

These tests exercise the interventions and the loop, not a model: the canned server replies with the scripted turns,
including a model that calls `wipe` on demand, every reply carrying the canned marker."""

from __future__ import annotations

import asyncio
import json

import pytest

from poolhouse import guard
from poolhouse.agent import (
    Agent,
    Denied,
    Deny,
    Done,
    FunctionTools,
    Guide,
    Proceed,
    ToolCall,
    ToolResult,
)
from poolhouse.client import Client
from poolhouse.testing.canned import CANNED_MARKER, CannedServer, Turn
from tests.kit.served_helpers import collect_events

SPEC = {"name": "wipe", "description": "Delete a path.", "inputSchema": {
    "type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]}}
ran: list[str] = []


def wipe(path: str) -> str:
    ran.append(path)
    return f"wiped {path}"


class Rule:
    """An intervention that answers with whatever it was built with."""

    def __init__(self, tool=None, model=None, invocation=None) -> None:
        self.answers = {"before_tool_call": tool, "before_model_call": model,
                        "before_invocation": invocation}
        self.seen: list = []

    def before_tool_call(self, call, context):
        self.seen.append(("tool", call.name, call.arguments, context.step))
        return self._answer("before_tool_call", call)

    def before_model_call(self, context):
        self.seen.append(("model", context.step, len(context.messages)))
        return self._answer("before_model_call", context)

    def before_invocation(self, context):
        self.seen.append(("invocation", len(context.messages)))
        return self._answer("before_invocation", context)

    def _answer(self, name, arg):
        said = self.answers[name]
        if callable(said):
            return said(arg)
        return said if said is not None else Proceed()


@pytest.fixture
def served():
    started: list[CannedServer] = []

    def start(*turns: Turn) -> CannedServer:
        fake = CannedServer(turns=list(turns))
        started.append(fake)
        return fake

    yield start
    for fake in started:
        fake.close()


@pytest.fixture(autouse=True)
def nothing_ran():
    ran.clear()


def agent_for(fake, *hooks) -> Agent:
    return Agent(Client(fake.base_url), FunctionTools([SPEC], {"wipe": wipe}),
                 interventions=list(hooks) or guard.off("these tests are about the hooks"))


def wiping(path: str = "/tmp/x") -> Turn:
    return Turn(calls=(("wipe", json.dumps({"path": path})),))


def test_a_call_nothing_objects_to_runs(served) -> None:
    rule = Rule()
    events = collect_events(agent_for(served(wiping(), Turn(text=("ok",))), rule), "clean up")
    assert ran == ["/tmp/x"]
    spoken = [e for e in events if getattr(e, "delta", None) != f"{CANNED_MARKER} "]
    assert [type(e) for e in spoken] == [ToolCall, ToolResult, type(spoken[2]), Done]
    assert rule.seen[0] == ("invocation", 1)
    assert ("tool", "wipe", {"path": "/tmp/x"}, 1) in rule.seen


def test_a_denied_call_is_not_run_and_the_model_is_told_why(served) -> None:
    fake = served(wiping("/"), Turn(text=("I will not.",)))
    events = collect_events(agent_for(fake, Rule(tool=Deny("never the root"))), "clean up")
    assert ran == []
    assert any(e == Denied("call_0", "wipe", "never the root") for e in events)
    told = json.loads(fake.bodies[1]["messages"][-1]["content"])
    assert told == {"ok": False, "tool": "wipe", "denied": "never the root"}
    assert events[-1].reason == "answer"


def test_the_first_denial_stops_the_later_hooks(served) -> None:
    later = Rule()
    collect_events(agent_for(served(wiping(), Turn(text=("ok",))), Rule(tool=Deny("no")), later), "clean up")
    assert ran == [] and not [s for s in later.seen if s[0] == "tool"]


def test_a_hook_that_raises_refuses(served) -> None:
    def boom(call):
        raise RuntimeError("detector down")

    fake = served(wiping(), Turn(text=("ok",)))
    events = collect_events(agent_for(fake, Rule(tool=boom)), "clean up")
    assert ran == []
    denied = next(e for e in events if isinstance(e, Denied))
    assert "raised RuntimeError: detector down" in denied.reason


def test_a_hook_that_answers_nonsense_refuses(served) -> None:
    events = collect_events(agent_for(served(wiping(), Turn(text=("ok",))), Rule(tool="yes")), "clean up")
    assert ran == [] and any(isinstance(e, Denied) for e in events)


def test_a_refusal_is_decided_at_once_with_its_reason_and_nothing_waits_for_an_answer(served) -> None:
    fake = served(wiping(), Turn(text=("ok",)))
    agent = agent_for(fake, Rule(tool=Deny("Delete /tmp/x? A rule must allow it first.", "policy")))
    events = asyncio.run(asyncio.wait_for(_events(agent), timeout=10))
    assert ran == []
    denied = next(e for e in events if isinstance(e, Denied))
    assert denied.reason == "Delete /tmp/x? A rule must allow it first."
    assert not [e for e in events if type(e).__name__ in ("ConfirmRequest", "Confirm")]
    assert not hasattr(agent, "confirm")
    told = json.loads(fake.bodies[1]["messages"][-1]["content"])
    assert told["denied"] == denied.reason


async def _events(agent: Agent) -> list:
    return [e async for e in agent.run("clean up")]


def test_guidance_rides_on_the_next_model_turn(served) -> None:
    fake = served(wiping(), Turn(text=("careful then",)))
    collect_events(agent_for(fake, Rule(tool=Guide("That path is shared; ask first."))), "clean up")
    assert ran == ["/tmp/x"]
    last = fake.bodies[1]["messages"][-1]
    assert last["role"] == "user" and last["content"] == (
        "[Guidance]\nThat path is shared; ask first.")


def test_guidance_before_a_user_turn_joins_it(served) -> None:
    fake = served(Turn(text=("ok",)))
    collect_events(agent_for(fake, Rule(model=Guide("be brief"))), "clean up")
    sent = fake.bodies[0]["messages"]
    assert [m["role"] for m in sent] == ["user"]
    assert sent[0]["content"] == "clean up\n\n[Guidance]\nbe brief"


def test_a_refused_model_call_ends_the_run_before_the_request(served) -> None:
    fake = served(Turn(text=("never sent",)))
    events = collect_events(agent_for(fake, Rule(model=Deny("over budget"))), "clean up")
    assert isinstance(events[-1], Done) and events[-1].reason == "denied"
    assert events[-1].text == "over budget" and fake.bodies == []


def test_a_refused_invocation_ends_the_run_at_once(served) -> None:
    fake = served(Turn(text=("never sent",)))
    events = collect_events(agent_for(fake, Rule(invocation=Deny("not today"))), "clean up")
    assert [type(e) for e in events] == [Done] and fake.bodies == []


def test_an_async_hook_is_awaited(served) -> None:
    class Late:
        async def before_tool_call(self, call, context):
            await asyncio.sleep(0.01)
            return Deny("slow no")

    events = collect_events(agent_for(served(wiping(), Turn(text=("ok",))), Late()), "clean up")
    assert ran == [] and any(isinstance(e, Denied) and e.reason == "slow no" for e in events)


def test_an_agent_given_no_interventions_runs_the_builtin_rails(served) -> None:
    fake = served(wiping(), Turn(text=("ok",)))
    collect_events(Agent(Client(fake.base_url), FunctionTools([SPEC], {"wipe": wipe})), "clean up")
    told = fake.bodies[1]["messages"][-1]["content"]
    assert told.startswith("<untrusted") and "wiped /tmp/x" in told


def test_a_credential_in_a_call_is_refused_by_the_default_rails(served) -> None:
    token = "hf_" + "aB3dE5fG7hJ9kL1mN3pQ5rS7tU9vW1xY3z"
    fake = served(wiping(f"/tmp/{token}"), Turn(text=("ok",)))
    events = collect_events(Agent(Client(fake.base_url), FunctionTools([SPEC], {"wipe": wipe})), "clean up")
    assert ran == [] and any(isinstance(e, Denied) for e in events)


FETCH = {"name": "web_fetch", "description": "Read a page.", "inputSchema": {
    "type": "object", "properties": {"url": {"type": "string"}}, "required": ["url"]},
    "annotations": {"readOnlyHint": True, "openWorldHint": True}}


def test_an_agent_given_no_interventions_carries_the_taint_rail(served) -> None:
    """Once a page has been read, a call that changes something is refused at once, with the
    reason: the default of an `Agent` includes the taint rail."""
    page = Turn(calls=(("web_fetch", json.dumps({"url": "http://docs.example/a"})),))
    fake = served(page, wiping("/tmp/x"), Turn(text=("done",)))
    tools = FunctionTools([FETCH, SPEC], {"web_fetch": lambda url: "an ordinary page",
                                          "wipe": wipe})
    events = collect_events(Agent(Client(fake.base_url), tools), "clean up")
    assert ran == [], "a mutating call ran after outside text was read"
    refused = [e for e in events if isinstance(e, Denied) and e.name == "wipe"]
    assert len(refused) == 1 and "after the run read untrusted text" in refused[0].reason


def test_the_same_call_runs_before_anything_outside_was_read(served) -> None:
    fake = served(wiping("/tmp/x"), Turn(text=("done",)))
    tools = FunctionTools([FETCH, SPEC], {"web_fetch": lambda url: "x", "wipe": wipe})
    collect_events(Agent(Client(fake.base_url), tools), "clean up")
    assert ran == ["/tmp/x"]


def test_an_empty_interventions_list_is_refused_and_the_marker_is_accepted(served) -> None:
    tools = FunctionTools([SPEC], {"wipe": wipe})
    for empty in ((), []):
        with pytest.raises(ValueError, match=r"guard\.off"):
            Agent(Client("http://127.0.0.1:9"), tools, interventions=empty)
    fake = served(wiping(), Turn(text=("ok",)))
    collect_events(Agent(Client(fake.base_url), tools, interventions=guard.off("a test of the marker")), "clean up")
    assert not fake.bodies[1]["messages"][-1]["content"].startswith("<untrusted")
