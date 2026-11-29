"""A native hook event of any length, read in bounded memory.

A tool-call event carries the tool's input and result, so it is as long as they are. Notification hooks act on the short members
that name the session, the agent, the call and the stage, so the event is read piece by piece and every top-level member longer
than `KEPT` is left out. No event is refused for its length. A guard that judges a tool's input reads the whole event itself and
does not use this.

The hooks load this file by its path, under whatever Python runs them (the one macOS ships included), so it needs the standard
library alone and nothing newer.
"""

from __future__ import annotations

import json
import re

CHUNK = 65_536
KEPT = 65_536
"""The bytes of the longest top-level member (name and value) that is kept."""
TOTAL = 1_048_576
"""The bytes of all the members kept of one event."""

ESCAPE = re.compile(rb"\\.", re.S)
MARK = re.compile(rb'["{}\[\],]')
NOT_AN_OBJECT = "hook event must be an object"


class NotAnObject(ValueError):
    """The input is JSON, or starts as it might, and is no object."""


class _Members:
    """The top-level members of an object, given piece by piece: each short enough is parsed, a longer one is dropped."""

    def __init__(self) -> None:
        self.kept: dict = {}
        self.room = TOTAL
        self.part = bytearray()
        self.long = False

    def take(self, piece: bytes) -> None:
        if not self.long and len(self.part) + len(piece) <= KEPT:
            self.part += piece
        elif piece:
            self.long = True
            self.part.clear()

    def end(self) -> None:
        if not self.long and self.part.strip() and len(self.part) <= self.room:
            self.room -= len(self.part)
            self.kept.update(json.loads(b"{" + bytes(self.part) + b"}"))
        self.part.clear()
        self.long = False


class _Object:
    """Where the object being read stands between two pieces of it."""

    def __init__(self) -> None:
        self.members = _Members()
        self.depth = 0
        self.quoted = self.ended = False
        self.start = 0
        """Where in the present piece the bytes of the present member begin that were not taken yet."""

    def piece(self, chunk: bytes) -> None:
        masked = ESCAPE.sub(b"__", chunk)  # the same length, with no escaped quote left to end a string
        at = self.start = 0
        while at < len(masked):
            if self.quoted:
                end = masked.find(b'"', at)
                if end < 0:
                    break
                self.quoted, at = False, end + 1
                continue
            found = MARK.search(masked, at)
            if self.depth == 0 and (masked[at:found.start() if found else len(masked)].strip()
                                    or (found and (self.ended or found[0] != b"{"))):
                if not self.ended:
                    json.loads(chunk)  # what is no JSON at all says so as the parser does
                raise NotAnObject(NOT_AN_OBJECT)
            if not found:
                break
            at = found.end()
            self._mark(found[0], chunk, at)
        if self.depth:
            self.members.take(chunk[self.start:])

    def _mark(self, mark: bytes, chunk: bytes, after: int) -> None:
        """Follow ``mark``, a quote, bracket or comma outside a string, which ends at ``after``."""
        if mark == b'"':
            self.quoted = True
        elif mark in (b"{", b"["):
            self.depth += 1
            if self.depth == 1:
                self.start = after
        elif mark in (b"}", b"]"):
            self.depth -= 1
            if self.depth == 0:
                if mark != b"}":
                    raise NotAnObject(NOT_AN_OBJECT)
                self._member(chunk, after)
                self.ended = True
        elif self.depth == 1:  # a comma between two members
            self._member(chunk, after)

    def _member(self, chunk: bytes, after: int) -> None:
        self.members.take(chunk[self.start:after - 1])
        self.members.end()
        self.start = after


def read(stream) -> dict | None:
    """The event on ``stream`` (a binary or text stream, read to its end) without its long members; None when it holds nothing.

    Raises ValueError when what it holds is not one JSON object. A member that is left out is only checked for where it ends.
    """
    stream = getattr(stream, "buffer", stream)
    state, carried = _Object(), b""
    while chunk := stream.read(CHUNK):
        if isinstance(chunk, str):
            chunk = chunk.encode("utf-8", "surrogatepass")
        chunk = carried + chunk
        # An odd run of backslashes at the end escapes the first byte of the next piece: its last one waits for it.
        held = (len(chunk) - len(chunk.rstrip(b"\\"))) % 2
        chunk, carried = (chunk[:-1], chunk[-1:]) if held else (chunk, b"")
        state.piece(chunk)
    if state.depth or state.quoted or carried:
        raise ValueError("hook event ends before its object does")
    return state.members.kept if state.ended else None
