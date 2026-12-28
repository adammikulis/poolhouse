"""An invented graph and stand-in models; the tools run for real against it."""

from __future__ import annotations

import json
import struct
import zlib
from dataclasses import replace

from poolhouse.client import Reply
from poolhouse.graph.prompts import OVER
from poolhouse.testing import ScriptedModel

GRAPH = {"nodes": [{"id": "person:ada", "kind": "person", "label": "Ada Lovelace", "mentions": 4,
    "attrs": {"role": "analyst", "location": "Turin"}, "messages": ["m1"]}, {"id": "person:bea",
    "kind": "person", "label": "Bea Marlow", "mentions": 2, "attrs": {}, "messages": ["m2"]}, {
    "id": "topic:compilers", "kind": "topic", "label": "compilers", "mentions": 3, "attrs": {},
    "messages": ["m1", "m2"]}, {"id": "org:pellard", "kind": "org", "label": "Pellard Foundry",
    "mentions": 1, "attrs": {"type": "company"}, "messages": []}], "edges": [{
    "source": "person:ada", "target": "topic:compilers", "rel": "interested_in", "weight": 3}, {
    "source": "person:bea", "target": "topic:compilers", "rel": "interested_in", "weight": 2}, {
    "source": "person:ada", "target": "org:pellard", "rel": "works_at", "weight": 1}], "messages": {
    "m1": {"text": "I am Ada and I have spent years on compilers."}, "m2": {
    "text": "compilers are what I do too, mostly."}}}


SCRATCH = "Actually the look_at shows Ada; need to check Bea. Wait \u2014 maybe compilers?"


def call(name, **args):
    return (name, args)


def use(*calls) -> Reply:
    """A reply that calls each ``(name, args)`` of ``calls`` and says nothing."""
    return Reply(content="", tool_calls=[{"id": f"c{n}", "function": {"name": name, "arguments": json.dumps(args)}}
                                         for n, (name, args) in enumerate(calls)])


def names(tools) -> tuple[str, ...]:
    return tuple(str((t.get("function") or {}).get("name")) for t in (tools or []))


def show_of(tools):
    return next(t for t in tools if t["function"]["name"] == "show")


def told_to_stop(messages) -> bool:
    return any(m.get("role") == "user" and m.get("content") == OVER for m in messages)


def refused(messages) -> bool:
    return any(m.get("role") == "tool" and "refused" in str(m.get("content")) for m in messages)


def turns(model, role: str = "tool") -> list[dict]:
    """Every message with ``role`` that ``model`` was shown, call by call."""
    return [m for turn in model.seen for m in turn if m.get("role") == role]


class Playing:
    """A model whose every reply is ``reply(model, messages)``; ``seen`` and ``offered`` keep each call, ``calls`` counts them."""
    def __init__(self, reply) -> None:
        self.reply = reply
        self.seen: list[list[dict]] = []
        self.offered: list[tuple[str, ...]] = []
    @property
    def calls(self) -> int:
        return len(self.seen)
    def chat(self, messages, tools=None, **_):
        self.seen.append(list(messages))
        self.offered.append(names(tools))
        return self.reply(self, messages)


def saying(*replies) -> Playing:
    """A model that gives each of ``replies`` in turn and repeats the last."""
    return Playing(lambda model, messages: replies[min(model.calls, len(replies)) - 1])


class Answering(ScriptedModel):
    """Plays its script while tools are offered, then replies with ``answer(messages)``."""
    def __init__(self, script, answer) -> None:
        super().__init__(script)
        self.then = answer
    def chat(self, messages, tools=None, **kw):
        if tools and self.script:
            self.seen.append(list(messages))
            return use(self.script.pop(0))
        self.seen.append(list(messages))
        return self.then(messages)


class SayingModel(ScriptedModel):
    """A scripted model whose answer is chosen, and that keeps what tools it was offered."""
    def __init__(self, script, answer):
        super().__init__(script)
        self.answer = answer
        self.offered: list[list[dict]] = []
    def chat(self, messages, tools=None, **kw):
        self.offered.append(list(tools or []))
        reply = super().chat(messages, tools=tools, **kw)
        if not reply.tool_calls:
            reply = replace(reply, content=self.answer)
        return reply


def tiny_png() -> bytes:
    """A one-pixel PNG, built by hand so the test owns its own fixture."""
    def chunk(tag: bytes, data: bytes) -> bytes:
        return (struct.pack(">I", len(data)) + tag + data
                + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))
    header = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)          # 1x1, 8-bit RGB
    pixel = zlib.compress(b"\x00\x00\x00\x00")                    # filter byte + one pixel
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", pixel) + chunk(b"IEND", b"")


def picture_tool(images):
    def look(args):
        return {"url": str(args.get("url") or ""), "title": "Tinsley Works", "text": "a kiln",
                "_images": images}
    return ({"type": "function", "function": {"name": "web_look",
        "description": "Fetch a page and what it looks like.", "parameters": {"type": "object",
        "properties": {"url": {"type": "string"}}, "required": ["url"]}}}, look)
