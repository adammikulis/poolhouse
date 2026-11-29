"""A native hook event as long as a tool's input and result is acted on, in bounded memory."""

from __future__ import annotations

import argparse
import io
import json
import os
import random
import subprocess
import sys
import tracemalloc
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
HOOKS = ROOT / "scripts" / "hooks"
MIB = 1024 * 1024
LONG = 48 * MIB
"""Longer than the 32 MiB the hooks once refused."""
SAID = 'a line with "quotes", a back\\slash and a { brace [\n'


def large(path: Path, **members: object) -> Path:
    """A synthetic tool-call event of more than `LONG` bytes in ``path``, with short members before and after the long ones."""
    block = json.dumps(SAID * 1000)[1:-1]
    with path.open("w", encoding="utf-8") as out:
        out.write('{"hook_event_name": "PostToolUse", "session_id": "native-lead-1", "tool_input": {"parts": [')
        out.write(",".join(['{"a": ["}", 1]}'] * 1000))
        out.write(']}, "tool_response": {"stdout": "')
        for _ in range(LONG // len(block) + 1):
            out.write(block)
        out.write('"}, ' + json.dumps(members)[1:])
    return path


class Pieces:
    """A stream that makes a long event as it is read, so that what is held is the reader's own."""

    def __init__(self, length: int) -> None:
        block = b"x\\n" * 21_845
        self.parts = iter([b'{"session_id": "s", "tool_response": "', *([block] * (length // len(block))),
                           b'", "agent_id": "a"}'])

    def read(self, size: int) -> bytes:
        return next(self.parts, b"")


def test_a_long_event_keeps_its_short_members_in_bounded_memory():
    from poolhouse.workspace import hook_event
    stream = Pieces(64 * MIB)
    tracemalloc.start()
    try:
        value = hook_event.read(stream)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert value == {"session_id": "s", "agent_id": "a"}
    assert peak < 4 * MIB


def test_many_short_members_are_kept_only_up_to_the_total():
    from poolhouse.workspace import hook_event
    text = json.dumps({f"k{n}": "v" * 1000 for n in range(3000)})
    kept = hook_event.read(io.StringIO(text))
    assert 0 < len(kept) < 1100


@pytest.mark.parametrize("piece", [1, 2, 3, 7, 64])
def test_every_piece_boundary_reads_as_json_does(monkeypatch, piece):
    from poolhouse.workspace import hook_event
    monkeypatch.setattr(hook_event, "CHUNK", piece)
    chosen = random.Random(piece)
    letters = ['"', "\\", "{", "}", "[", "]", ",", ":", " ", "\n", "e", "é", "\U0001f600"]

    def value(depth: int = 0):
        kind = chosen.randrange(6 if depth < 3 else 3)
        if kind == 0:
            return chosen.choice([None, True, -1.5e9, 7])
        if kind < 3:
            return "".join(chosen.choice(letters) for _ in range(chosen.randrange(12)))
        if kind < 5:
            return {str(value(3)): value(depth + 1) for _ in range(chosen.randrange(3))}
        return [value(depth + 1) for _ in range(chosen.randrange(3))]

    for number in range(150):
        event = {str(value(3)) + str(n): value() for n in range(chosen.randrange(5))}
        text = " " + json.dumps(event, ensure_ascii=bool(number % 2)) + "\n"
        assert hook_event.read(io.BytesIO(text.encode())) == event


@pytest.mark.parametrize("text", ["[]", "7", '"{}"', "{} {}", "{}x", "x{}", '{"a": 1', '{"a": "', '{"a": }', '{"a": 1]', "{}\\"])
def test_what_is_not_one_object_is_refused(text):
    from poolhouse.workspace import hook_event
    with pytest.raises(ValueError):
        hook_event.read(io.StringIO(text))


def test_a_stream_that_holds_nothing_is_no_event():
    from poolhouse.workspace import hook_event
    assert hook_event.read(io.StringIO(" \n")) is None


MEASURED = """
import runpy, sys, tracemalloc
sys.path.insert(0, sys.argv[2])
tracemalloc.start()
status = 0
try:
    runpy.run_path(sys.argv[1], run_name="__main__")
except SystemExit as done:
    status = done.code
print("peak", tracemalloc.get_traced_memory()[1], file=sys.stderr)
raise SystemExit(status)
"""


@pytest.mark.parametrize("script", ["claude-lead-attention", "claude-tool-milestones", "claude-hook-failures"])
def test_each_post_tool_hook_handles_a_long_event_in_bounded_memory(tmp_path, script):
    path = large(tmp_path / "event.json", agent_id="abcdef12345", tool_use_id="toolu_1")
    state = tmp_path / "hookstate"
    environment = {**os.environ, "POOLHOUSE_HOOK_STATE": str(state), "POOLHOUSE_HOOK_FAILURES_DEADLINE_S": "60"}
    with path.open("rb") as event:
        done = subprocess.run([sys.executable, "-c", MEASURED, str(HOOKS / script), str(HOOKS)], stdin=event, env=environment,
                              cwd=tmp_path, capture_output=True, text=True, timeout=90, check=False)
    assert done.returncode == 0, done.stderr
    assert done.stderr.startswith("peak "), done.stderr  # no warning and no traceback before the measure
    assert int(done.stderr.split()[1]) < 24 * MIB
    assert "did not do its work" not in done.stdout
    if script == "claude-tool-milestones":
        assert [file.read_bytes() for file in state.rglob("*.count")] == [b"."]


def test_a_long_codex_event_reaches_the_worker_without_its_long_members(monkeypatch, capsys):
    from poolhouse.workspace import codex_hooks
    short = {"hook_event_name": "PostToolUse", "session_id": "s", "cwd": "/no-project"}
    sent = []

    def worker(command, **kwargs):
        sent.append(kwargs["input"])
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({**short, "tool_response": "x" * (2 * MIB)})))
    monkeypatch.setattr(codex_hooks.subprocess, "run", worker)
    assert codex_hooks.run(argparse.Namespace(assigned="", completion=False, worker=False)) == 0
    assert [json.loads(text) for text in sent] == [short]
    assert not capsys.readouterr().err
