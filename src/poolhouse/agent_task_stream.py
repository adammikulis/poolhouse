"""What an agent's harness says as it runs, and how it is followed to its end: the events it prints, what its hook was asked, and the program
every shell command of it runs under.

A run that shows no progress for `NO_PROGRESS_S` while neither the model server, the lead nor a shell command within its timeout has the turn, or
that its caller says must end, raises; `poolhouse.agent_task_resume` then asks its session where it is. Only processes the run started are ever
ended: the harness's own tree while it runs, and each shell command's process group (`BOUNDED`).
"""

from __future__ import annotations

import contextlib
import json
import os
import queue
import subprocess
import threading
import time
from collections.abc import Callable, Mapping
from typing import Any

from poolhouse import (
    agent_task_recorder,
    agent_task_refusals,
    agent_task_resume,
    harness,
    inplace,
    lead_bridge,
)
from poolhouse.isolation import prompt_watch
from poolhouse.isolation.environment import SHELL_DEFAULT_S, SHELL_MAX_S
from poolhouse.isolation.serving import IDLE_SECONDS

__all__ = ["BOUNDED", "NO_PROGRESS_S", "Hooks", "Stopped", "Stream", "allowed_seconds", "follow"]

EDITING = frozenset({"Edit", "Write"})
"""The tools, as the classifier names them, that always change files: a run that called one, or a shell line that writes
(`agent_task_refusals.writes`), tried to change the project."""
SHELL_TOOL = "Bash"
NO_PROGRESS_S = IDLE_SECONDS
"""Seconds a run may print nothing while neither the model server nor the lead has the turn and no shell command is within its timeout, before it
is ended: the project's one request timeout."""
BOUNDED = '''"""Run one shell command of an agent to its timeout and no further: ``bounded.py [ENVIRONMENT] SECONDS SHELL COMMAND``, ENVIRONMENT a
JSON file of every variable the command is given (default: this program's own). What the command left running is ended with it, so nothing runs in
the background; no process the command did not start is signalled."""
import json
import os
import signal
import subprocess
import sys

*given, seconds, shell, command = sys.argv[1:]
seconds = float(seconds)
environment = None
if given:
    with open(given[0], encoding="utf-8") as held:
        environment = json.load(held)
# zsh as a model writes shell: a word that begins with = is text, and a pattern that matches nothing is passed on as it is
loose = ["-o", "NO_EQUALS", "-o", "NO_NOMATCH"] if os.path.basename(shell) == "zsh" else []
child = subprocess.Popen([shell, *loose, "-c", command], start_new_session=True, env=environment)


def end():
    try:
        os.killpg(child.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


def stopped(number, _frame):
    end()
    sys.exit(128 + number)


for each in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
    signal.signal(each, stopped)
try:
    status = child.wait(timeout=seconds)
except subprocess.TimeoutExpired:
    end()
    child.wait()
    print(f"poolhouse: the command was ended at its timeout of {seconds:g}s", flush=True)
    sys.exit(124)
end()
sys.exit(status if status >= 0 else 128 - status)
'''


def allowed_seconds(asked: object) -> float:
    """The timeout a shell call runs under, given the milliseconds it asked for: the default, and never past the maximum."""
    if isinstance(asked, bool) or not isinstance(asked, (int, float)) or not asked > 0:
        return SHELL_DEFAULT_S
    return min(asked / 1000, SHELL_MAX_S)


class Hooks:
    """What the plugin has asked the hook, as the runner heard it: whether the plugin is there at all, the last tool it asked about, whether one
    would change files, and the shell calls that have not ended. ``moved`` is called when a tool is asked about, and ``answered`` with each such
    call: its id, tool and arguments, and whether it was denied."""

    def __init__(self, moved: Callable[[], None] = lambda: None,
                 answered: Callable[[str, str, Mapping[str, Any], bool], None] = lambda *_: None) -> None:
        self.loaded, self.tried, self.tool, self.moved, self.answered = False, False, "", moved, answered
        self.calls = 0
        """The tool calls the harness was let make."""
        self._shells: dict[str, float] = {}
        """The shell calls that have no result yet, by id: when the time each may take is over."""
        self._lock = threading.Lock()

    def heard(self, event: str, payload: Mapping[str, Any], said: Mapping[str, Any]) -> None:
        """Take in one hook event and the answer the harness was given."""
        self.loaded = True
        call = str(payload.get("tool_use_id") or "")
        if event != "pre":
            if not payload.get("loaded"):
                with self._lock:
                    self._shells.pop(call, None)
            return
        name = str(payload.get("tool_name") or "")
        asked = payload.get("tool_input")
        asked = asked if isinstance(asked, dict) else {}
        self.tool = name
        self.tried = self.tried or name in EDITING or (name == SHELL_TOOL and agent_task_refusals.writes(str(asked.get("command") or "")))
        denied = said.get("hookSpecificOutput", {}).get("permissionDecision") == "deny"
        self.calls += not denied
        self.answered(call, name, asked, denied)
        if name == SHELL_TOOL and not denied:
            with self._lock:
                self._shells[call] = time.monotonic() + allowed_seconds(asked.get("timeout"))
        self.moved()

    def running(self) -> bool:
        """Whether a shell command is within its timeout now."""
        with self._lock:
            return any(time.monotonic() < over for over in self._shells.values())


class Stream:
    """What OpenCode has said so far, one line of ``run --format json`` at a time. ``ran`` is given the part of each tool call that has ended, and
    ``record`` every event, to keep in the run's record."""

    def __init__(self, ran: Callable[[Mapping[str, Any]], None] = lambda _part: None, record: agent_task_recorder.Pass | None = None) -> None:
        self.ran, self.record = ran, record
        self.texts: list[str] = []
        self.last: list[str] = []
        """The text of the newest step: the final answer, once a step ends the run."""
        self.tokens = dict.fromkeys(("input", "output", "reasoning", "read", "write"), 0)
        self.turns, self.finished, self.model_s = 0, 0, 0.0
        self.tool, self.reason, self.error, self.session = "", "", "", ""
        self.circles = agent_task_resume.Circles()

    def looked(self, with_model: bool, seconds: float, look: prompt_watch.Look | None = None) -> None:
        """Take in one look at the model server: whether a request is with it, the seconds since the last look and what the bridge knows of the
        requests."""
        self.model_s += seconds if with_model else 0.0
        if self.record is not None:
            self.record.beat(with_model, look)

    def line(self, raw: bytes) -> bool:
        """Take one line in; whether it moved the turns, the last tool or the text."""
        try:
            row = json.loads(raw)
        except ValueError:
            return False
        if not isinstance(row, dict):
            return False
        kind = row.get("type")
        part = row.get("part") if isinstance(row.get("part"), dict) else {}
        if kind == "tool_use":   # first: what the hook kept of the call is heard before the record takes its result
            self.ran(part)
        if self.record is not None:
            self.record.row(row)
        self.session = str(row.get("sessionID") or self.session)
        if kind == "step_start":
            self.turns, self.last, self.reason = self.turns + 1, [], ""
        elif kind == "text" and isinstance(part.get("text"), str):
            self.texts.append(part["text"])
            self.last.append(part["text"])
        elif kind == "tool_use":
            self.tool = str(part.get("tool") or "")
            self.circles.take(part)
        elif kind == "step_finish":
            self._spent(part)
        elif kind == "error":
            told = row.get("error") if isinstance(row.get("error"), dict) else {}
            self.error = f"{told.get('type') or 'unknown'}: {told.get('message') or 'no message'}"
        else:
            return False
        return True

    def _spent(self, part: Mapping[str, Any]) -> None:
        """Take in how a step ended and what it spent."""
        self.finished += 1
        self.turns = max(self.turns, self.finished)
        self.reason = str(part.get("reason") or "")
        used = part.get("tokens") if isinstance(part.get("tokens"), dict) else {}
        cache = used.get("cache") if isinstance(used.get("cache"), dict) else {}
        for key, value in (("input", used.get("input")), ("output", used.get("output")), ("reasoning", used.get("reasoning")),
                           ("read", cache.get("read")), ("write", cache.get("write"))):
            self.tokens[key] += int(value or 0)

    def answer(self, status: int, why: str = "") -> harness.Answer:
        """The run as an answer, given OpenCode's exit status and why it was ended, if it was. A run that was ended, reported an error, exited nonzero
        or whose last step did not stop of itself failed; its answer keeps the text and the usage that had arrived."""
        failed = bool(why or self.error) or status != 0 or self.reason != "stop"
        if failed and not why:
            why = (f"opencode ended with an error: {self.error}" if self.error else
                   f"opencode ended with status {status} and no final answer (its last step ended with {self.reason or 'nothing'}); "
                   "its log is the agent's log")
        spent = harness.Usage(input_tokens=self.tokens["input"], output_tokens=self.tokens["output"] + self.tokens["reasoning"],
                              cache_read_tokens=self.tokens["read"], cache_creation_tokens=self.tokens["write"], turns=self.turns,
                              seconds=round(self.model_s, 2), session_id=self.session, subtype=self.error.split(":")[0] if self.error else self.reason)
        return harness.Answer(text="\n".join(self.texts if failed else self.last or self.texts), spent=spent, is_error=failed, why=why)


class Stopped(SystemExit):
    """The stop signal, with what the run had come to (`answer`): its turns, tokens and text."""

    def __init__(self, answer: harness.Answer) -> None:
        super().__init__(143)
        self.answer = answer


def _chunks(pipe: int) -> queue.Queue[bytes]:
    """What ``pipe`` says, read by a thread of its own (`select` takes no pipe on Windows); an empty chunk is its end."""
    out: queue.Queue[bytes] = queue.Queue()

    def drain() -> None:
        chunk = b" "
        while chunk:
            try:
                chunk = os.read(pipe, 65536)
            except OSError:
                chunk = b""
            out.put(chunk)

    threading.Thread(target=drain, daemon=True).start()
    return out


def follow(running: inplace.Direct, process: subprocess.Popen[bytes], message: bytes, stream: Stream,
           watch: tuple[Callable[[], None], Callable[[], bool], Callable[[], str]]) -> None:
    """Hand the harness its task and read what it says until it has ended and its pipe is read out. ``watch`` is what is called after each event of the
    run, whether the lead or a shell command has the turn, and why the run must be ended now (empty while it need not). A harness that has exited
    is read until nothing more arrives, so a child that holds the pipe does not hold the run. A run that must be ended, or that prints nothing for
    `NO_PROGRESS_S` while neither the model server, the lead nor a shell command within its timeout has the turn, raises."""
    moved_on, held_by_another, over = watch

    def feed() -> None:
        with contextlib.suppress(OSError, ValueError):   # a harness that ended without reading its task says why by its status
            process.stdin.write(message)
            process.stdin.close()

    def check() -> None:
        if why := over():
            raise RuntimeError(why)

    threading.Thread(target=feed, daemon=True).start()
    chunks = _chunks(process.stdout.fileno())
    held, ended = bytearray(), False
    moved = looked = time.monotonic()
    stalled = f"the run showed no progress for {NO_PROGRESS_S:.0f}s, with neither the model nor the lead holding the turn, so it was ended"
    while True:
        try:
            chunk, ready = chunks.get(timeout=lead_bridge.POLL_S), True
        except queue.Empty:
            chunk, ready = b"", False
        now = time.monotonic()
        with_model = running.waiting_for_model()
        stream.looked(with_model, now - looked, running.model_look())
        looked = now
        if ready:
            if not chunk:
                break
            moved = now
            *lines, rest = bytes(held + chunk).split(b"\n")
            held = bytearray(rest)
            for line in lines:
                if stream.line(line):
                    moved_on()
                    check()
        if process.poll() is not None:
            if not ended:
                running.end_processes()
                ended = True
            elif not ready:   # the tree is gone and nothing more is in the pipe
                break
            continue
        if with_model or held_by_another():
            moved = time.monotonic()
        if time.monotonic() - moved > NO_PROGRESS_S:
            raise RuntimeError(stalled)
    stream.line(bytes(held))
    try:
        process.wait(timeout=NO_PROGRESS_S)
    except subprocess.TimeoutExpired:
        raise RuntimeError(stalled) from None
    running.end_processes()
    check()
