"""Read only this native Codex thread's configured model through its supported metadata API."""
from __future__ import annotations

import json
import os
import queue
import shutil
import subprocess
import threading
import time

from poolhouse import modelid, platform
from poolhouse.board import codex_native
from poolhouse.board.client import NodeError
from poolhouse.log import warn

WAIT_S = 2.0  # advisory metadata must stay inside the existing notification connection budget
FRAME_BYTES = 65536  # same bounded native metadata line limit as codex_native.MAX_HEADER
FRAMES = 16  # at most 1 MiB pending metadata, matching the native hook event's TOTAL bound


def _query(command: list[str], identifier: str) -> str:
    """Ask only thread/read with includeTurns=false; never start, resume, or invoke a model."""
    replies: queue.Queue = queue.Queue(FRAMES)
    process = platform.start_process(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    def read() -> None:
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
        process.stdin.close()
        try:
            process.wait(timeout=max(0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            platform.terminate_process_group(process, force=True)  # only this metadata process group
            process.wait()
        reader.join(timeout=WAIT_S)
        process.stdout.close()


def current(identifier: str) -> str:
    """The current thread's configured/persisted model, claimed rather than verified telemetry."""
    if identifier != os.environ.get("CODEX_THREAD_ID"):
        return ""
    try:
        native, _ = codex_native.record(identifier)
        if not next(native.parents[4].glob("state_*.sqlite"), None):
            return ""  # no native runtime index: there is no configured/persisted model to query
        binary = shutil.which("codex")
        return _query([binary, "app-server", "--stdio"], identifier) if binary else ""
    except (OSError, ValueError, TypeError, queue.Empty):
        return ""


def record(actor, identifier: str) -> None:
    """Refresh attribution after authentication; a rejected metadata claim cannot block the original work."""
    if model := current(identifier):
        try:
            actor.whoami(model=model, harness="codex")
        except (NodeError, OSError, ValueError) as error:
            warn(f"Codex model metadata could not be recorded: {error}")
