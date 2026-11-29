"""Read only this native Codex thread's configured model through its supported metadata API."""
from __future__ import annotations

import json
import os
import queue
import subprocess
import threading
import time
from contextlib import suppress
from pathlib import Path

import psutil

from poolhouse import modelid, owned_process
from poolhouse.board import codex_native
from poolhouse.board.client import NodeError
from poolhouse.log import warn

WAIT_S = 2.0  # advisory metadata must stay inside the existing notification connection budget
FRAME_BYTES = 65536  # same bounded native metadata line limit as codex_native.MAX_HEADER
FRAMES = 16  # at most 1 MiB pending metadata, matching the native hook event's TOTAL bound


def _query(command: list[str], identifier: str, *, cwd: Path | None = None) -> str:
    """Ask only thread/read with includeTurns=false; never start, resume, or invoke a model."""
    replies: queue.Queue = queue.Queue(FRAMES)
    owner = owned_process.start(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, cwd=cwd)
    process = owner.process
    def read() -> None:
        with process.stdout:
            while True:
                line = process.stdout.readline(FRAME_BYTES + 1)
                if not line or len(line) > FRAME_BYTES:
                    line = None
                try:
                    replies.put_nowait(line)
                except queue.Full:
                    return
                if line is None:
                    return
    reader = threading.Thread(target=read, name="codex-model-metadata", daemon=True)
    reader.start()
    deadline = time.monotonic() + WAIT_S
    def request(identifier, method, params):
        process.stdin.write((json.dumps({"id": identifier, "method": method, "params": params}) + "\n").encode())
        process.stdin.flush()
    def response(identifier):
        while True:
            line = replies.get(timeout=max(0, deadline - time.monotonic()))
            if line is None:
                raise ValueError("native model metadata ended before its reply")
            row = json.loads(line)
            if isinstance(row, dict) and row.get("id") == identifier:
                if row.get("error"):
                    raise ValueError("native model metadata was unavailable")
                return row.get("result")
    try:
        request(1, "initialize", {"clientInfo": {"name": "poolhouse-model-metadata", "version": "1"}})
        response(1)
        process.stdin.write(b'{"method":"initialized"}\n')
        request(2, "thread/read", {"threadId": identifier, "includeTurns": False})
        result = response(2)
        thread = result.get("thread") if isinstance(result, dict) else None
        if not isinstance(thread, dict) or thread.get("id") != identifier or thread.get("turns"):
            return ""
        model = thread.get("model")
        return modelid.safe(model) if isinstance(model, str) else ""
    finally:
        with suppress(OSError):
            process.stdin.close()
        owner.close()  # retain custody until the whole owned group/job is ended, even after its leader exits
        process.wait()
        reader.join(timeout=max(0, deadline - time.monotonic()))


def _binary() -> str:
    """Use the exact executable of our live native Codex ancestor, never PATH or the project directory."""
    try:
        for process in psutil.Process().parents():
            if process.name().lower() in {"codex", "codex.exe", "codex-cli", "codex-tui"}:
                binary = Path(process.exe())
                if binary.is_absolute() and binary.is_file():
                    return str(binary.resolve(strict=True))
    except (psutil.Error, OSError):
        pass
    return ""


def current(identifier: str) -> str:
    """The current thread's configured/persisted model, claimed rather than verified telemetry."""
    if identifier != os.environ.get("CODEX_THREAD_ID"):
        return ""
    try:
        native, _ = codex_native.record(identifier)
        binary = _binary()
        return _query([binary, "app-server", "--stdio"], identifier, cwd=native.parents[4]) if binary else ""
    except (OSError, ValueError, TypeError, queue.Empty):
        return ""


def record(actor, identifier: str) -> None:
    """Refresh attribution after authentication; a rejected metadata claim cannot block the original work."""
    if model := current(identifier):
        try:
            actor.whoami(model=model, harness="codex")
        except (NodeError, OSError, ValueError) as error:
            warn(f"Codex model metadata could not be recorded: {error}")
