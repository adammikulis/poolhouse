"""A scripted model, and the script entries every fake client reads: a reply, a tool call, words, JSON or a function."""

from __future__ import annotations

import inspect
import json
from collections.abc import Callable
from typing import Any

from poolhouse.client.chat import Client, Reply
from poolhouse.client.settings import Request, Transport

__all__ = ["ScriptedModel", "entries", "offered", "reply_from", "tool_turns"]


def reply_from(entry: Any, messages: list[dict[str, Any]],
               tools: list[dict[str, Any]] | None) -> Reply:
    """One script entry as the `Reply` a server would have sent.

    A `Reply` is itself; a ``str`` is the answer; a ``dict`` is the answer as JSON (what an
    extraction returns); a ``(name, args)`` tuple is one tool call; a callable is asked with
    ``(messages, tools)`` and whatever it returns is read the same way.
    """
    if callable(entry) and not isinstance(entry, type):
        return reply_from(entry(messages, tools), messages, tools)
    if isinstance(entry, Reply):
        return entry
    if entry is None:
        return Reply(content="")
    if isinstance(entry, str):
        return Reply(content=entry)
    if isinstance(entry, dict):
        return Reply(content=json.dumps(entry))
    if _is_call(entry):
        name, args = entry
        return Reply(content="", tool_calls=[{"id": "c1", "function": {
            "name": name, "arguments": json.dumps(args)}}])
    raise TypeError(f"a script entry is a Reply, str, dict, (name, args) or callable, "
                    f"not {type(entry).__name__}")


def _is_call(entry: Any) -> bool:
    """A ``(name, args)`` pair: one tool call."""
    return (isinstance(entry, tuple) and len(entry) == 2
            and isinstance(entry[0], str) and isinstance(entry[1], dict))


def entries(replies: Any) -> list[Any]:
    """``replies`` as the list it spends: one entry stays one entry, a callable is none."""
    if callable(replies) and not isinstance(replies, type):
        return []
    if isinstance(replies, (str, dict, Reply)) or replies is None or _is_call(replies):
        return [replies]
    return list(replies)


def offered(tools: list[dict[str, Any]] | None) -> set[str]:
    return {str((t.get("function") or {}).get("name")) for t in (tools or [])}


def tool_turns(seen: list[list[dict[str, Any]]]) -> str:
    return " ".join(str(m.get("content") or "") for turn in seen for m in turn
                    if m.get("role") == "tool")


# ---------------------------------------------------------------- the graph tests' model

class ScriptedModel:
    """Answers with the tool calls it was told to, then with words.

    A model can only call what it was offered: the next scripted call is issued when its tool is on offer, else
    ``answer`` in words without spending it. Every turn keeps its ``seen`` messages, the ``tools`` offered, the
    ``systems`` prompt and the ``extras`` it was asked with; ``told()`` is what the tools answered.
    ``each_conversation`` makes the script a conversation's: its first call is issued, unspent, in every one with no tool
    answer yet. `takes_what_client_takes` binds a `Client`'s constructor arguments. Not a `Client`; its ``chat`` has
    `Client.chat`'s signature.
    """

    ANSWER = "Ada and Bea both work on compilers."

    def __init__(self, script: list[tuple[str, dict[str, Any]]] | None = None, *,
                 answer: str = ANSWER, each_conversation: bool = False) -> None:
        self.script = list(script or [])
        self.answer = answer
        self.each_conversation = each_conversation
        self.seen: list[list[dict[str, Any]]] = []
        self.tools: list[list[dict[str, Any]]] = []
        self.systems: list[str] = []
        self.extras: list[dict[str, Any]] = []
        self.base_url = "http://127.0.0.1:8080"
        self.model = self.pinned_family = None
        self.request, self.transport = Request(), Transport()
        self.sampling = self.request.sampling()
        self.card: dict[str, Any] = {"temperature": 1.0, "top_k": 64}

    def takes_what_client_takes(self, base_url: str, **settings: Any) -> ScriptedModel:
        """Take ``Client(base_url, **settings)``'s arguments, or refuse the one the real client would not take, by name."""
        inspect.signature(Client.__init__).bind(None, base_url, **settings)
        self.base_url, self.model, self.pinned_family = base_url, settings.get("model"), settings.get("family")
        self.request, self.transport = settings.get("request") or Request(), settings.get("transport") or Transport()
        self.sampling = self.request.sampling()
        return self

    def chat(
        self,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None = None,
        tool_choice: str = "auto",
        timeout: float | None = None,
        on_delta: Callable[[str, str], None] | None = None,
        **extra: Any,
    ) -> Reply:
        self.seen.append(list(messages))
        self.tools.append(list(tools or []))
        self.systems.append(next((str(m.get("content") or "") for m in messages if m.get("role") == "system"), ""))
        self.extras.append({"tool_choice": tool_choice, "timeout": timeout, **extra})
        if self.script and self.script[0][0] in offered(tools):
            if not self.each_conversation:
                return reply_from(self.script.pop(0), messages, tools)
            if not any(m.get("role") == "tool" for m in messages):
                return reply_from(self.script[0], messages, tools)
        return Reply(content=self.answer)

    def told(self) -> str:
        """What the tools answered, as the model saw it."""
        return tool_turns(self.seen)
