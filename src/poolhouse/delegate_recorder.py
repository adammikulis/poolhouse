"""The launcher's side of a delegate's record (`poolhouse.delegate_record`): it takes in what the harness prints, what the box's hook asks and what
the launcher sees, as each arrives, and keeps what the run is doing now in its status.

Everything it is given from a box is data. It decides nothing about the run: a record that cannot be written is said in the run's log and the run
goes on.
"""

from __future__ import annotations

import functools
import threading
import time
from collections.abc import Callable, Mapping
from typing import Any

from poolhouse import delegate_candidate, delegate_record, delegate_store as store, delegate_testrun
from poolhouse.errors import Denied
from poolhouse.guard import shellscan
from poolhouse.isolation import test_run
from poolhouse.log import say
from poolhouse.redact.secrets import env_secrets

__all__ = ["Pass", "Recorder", "of"]

SHELL = ("shell", "bash")
FILES = ("file_path", "path", "filePath")
ABOUT = ("pattern", "question", "text")
"""The argument that says what a call is about, of a tool that has no command and no file."""
SILENT = frozenset({"cd", "export", "set", "test", "[", "true", "mkdir"})
"""The commands that may stand beside a test run on its line: they print nothing that could be read as its result."""
CUTS = frozenset({"head", "tail", "tee"})
"""The commands a test run's output may be piped into: they cut or copy it, and add nothing to it."""
WITNESSED = frozenset({"attempt", "result", "test"})
"""The kinds of event a review is told the work's test runs from (`delegate_review.tested`)."""
REREAD = 32_000
"""The tokens a step may read without the server's cache, past which, when it also reused less than half of the conversation the step before left,
the history was read again."""


def _never_ends_a_run(method: Callable[..., None]) -> Callable[..., None]:
    """``method``, with a failure to record said in the log and nothing raised: what is recorded is a box's data and a disk can be full."""
    @functools.wraps(method)
    def recorded(*args: Any, **more: Any) -> None:
        try:
            method(*args, **more)
        except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError) as why:
            say(f"this step is missing from the run's record: {type(why).__name__}: {why}")

    return recorded


def _own(command: str, test: Mapping[str, Any]) -> bool:
    """Whether what the shell line ``command`` printed and exited with, read as ``test``, is its tests' own: nothing else on it can print a
    result or end it well in a failed test's place. A line that cannot be read for sure is not."""
    segments, unread = shellscan.segments(command)
    at = [number for number, each in enumerate(segments) if delegate_testrun.runs(each.argv)]
    if unread or not at:
        return False
    for number, each in enumerate(segments):
        program = each.argv[0] if each.argv else ""
        cut = each.piped and number > at[0] and program in CUTS
        if each.background or not (number in at or cut or (program in SILENT and not each.piped)):
            return False
    # a pipe hides the status, so only counts the run itself printed say that its tests passed
    return not (test["ok"] and test["passed"] is None and any(each.piped for each in segments[at[0] + 1:]))


class Recorder:
    """What the runner of delegate ``name`` writes in its record. ``hide`` names the run's own tokens, which are replaced wherever they appear."""

    def __init__(self, name: str) -> None:
        self.name = name
        self.spent: dict[str, float] = {}
        self.shells: set[tuple[str, int]] = set()
        """The passes, by phase and round, whose model was let run a shell command."""
        self.contexts: dict[tuple[str, int], int] = {}
        """The tokens of each pass's conversation as its last step left it, by phase and round: about what its next prompt holds, in a later
        attempt too."""
        self.witnessed: list[dict[str, Any]] = []
        """The events of `WITNESSED` kinds as this process wrote them: what a review is told of the work's test runs, read from here and not
        from the record's file, which a test the work runs outside its box can write."""
        self.submitted: dict[str, str] = {}
        """The files each background test job was submitted with (`delegate_candidate.stamp`), by its id: what its `wait` or `result` is
        judged by, whatever the files are by the time it is asked."""
        self.lock = threading.RLock()

    def hide(self, *values: str) -> None:
        delegate_record.hide(self.name, *values)

    @_never_ends_a_run
    def add(self, kind: str, **fields: Any) -> None:
        """One event of the record; anything but a notice to the lead is also when the run was last heard."""
        row = delegate_record.append(self.name, kind, **fields)
        if row and kind in WITNESSED:
            with self.lock:
                self.witnessed.append(row)
        if kind != "notice":
            store.note(self.name, heard=time.time())

    def clean(self, value: object, limit: int = delegate_record.SHORT) -> str:
        return delegate_record.cleaned(value, limit, delegate_record.hidden(self.name))

    def spend(self, **more: float) -> None:
        with self.lock:
            for key, value in more.items():
                self.spent[key] = round(self.spent.get(key, 0) + value, 2)
            store.note(self.name, spent=dict(self.spent))

    def of_pass(self, ask: Any, asking: Callable[[], bool] = lambda: False) -> Pass:
        """The recorder of one session of the model, the pass ``ask`` (`delegate_review.Pass`); ``asking`` says whether a question of it waits for
        the lead."""
        return Pass(self, ask, asking)

    def ended(self, ask: Any, ran: Any, seconds: float) -> None:
        """The attempt ``ask`` is over, with what it came to (`delegate_review.Ran`)."""
        used = ran.answer.spent
        self.add("attempt_end", phase=ask.phase, round=ask.round, attempt=ask.attempt, seconds=round(seconds, 2), turns=used.turns,
                 input_tokens=used.input_tokens, output_tokens=used.output_tokens, cache_read_tokens=used.cache_read_tokens,
                 why=ran.answer.why if ran.answer.is_error else "", interrupted=ran.broke)


class Pass:
    """One attempt as it runs. `row` takes each line the harness prints, `asked` each tool call the hook was asked about, `beat` each look the
    launcher takes at whether a request is with the model server and what the bridge knows of it."""

    def __init__(self, recorder: Recorder, ask: Any, asking: Callable[[], bool]) -> None:
        self.recorder, self.ask, self.asking = recorder, ask, asking
        self.turn = 0
        self._open: dict[str, tuple[str, str, float]] = {}
        """The calls the hook let through that have no result yet, by id: the tool, what it is about and when it was asked."""
        self._busy, self._looked, self._model_s = False, time.monotonic(), 0.0
        self._doing: tuple[str, str] | None = None
        self._compactions = 0
        self._compacted = False
        """Whether a compaction was asked for and its request is not yet over: the conversation's size says nothing after it."""
        self._model: dict[str, Any] | None = None
        self._rewritten: set[str] = set()
        self._files: Callable[[], str] | None = None
        """What names the files of this attempt as they are now (`delegate_candidate.stamp`); None where that cannot be told."""
        self._stamps: dict[str, str] = {}
        """The files as each test command found them, by the command."""
        self._runs: test_run.Runs | None = None
        """The launcher's own test runs for this attempt's box (`isolation.test_run`), the evidence of every test run it made."""
        self._marks: dict[str, tuple[int, int]] = {}
        """How many of those runs there were, and how many that went past their call, when each test command was asked."""
        self._lock = threading.RLock()

    @_never_ends_a_run
    def boxed(self, box: Any) -> None:
        """The confinement of this attempt is proved: its tokens are never written, and what its preflight found is recorded."""
        self._files = lambda: delegate_candidate.stamp(delegate_candidate.made(box))
        self._runs = next((each for each in box.made.services if isinstance(each, test_run.Runs)), None)
        self.recorder.hide(*env_secrets(box.env), *(str(getattr(each, "token", "")) for each in box.made.services))
        lacks, untested = str(box.made.lacks), str(box.untested)
        self.recorder.add("preflight", ok=not untested and "The preflight " not in lacks, untested=untested, lacks=lacks, phase=self.ask.phase)

    @_never_ends_a_run
    def started(self) -> None:
        """The harness is about to be started: an attempt, and with a number above 0 a restart of one that was broken off."""
        self.recorder.add("attempt", phase=self.ask.phase, round=self.ask.round, attempt=self.ask.attempt)
        with self._lock:
            self._looked = time.monotonic()
            self._show()

    def after(self, answered: Callable[[str, str, Mapping[str, Any], bool], None]) -> Callable[[str, str, Mapping[str, Any], bool], None]:
        """``answered``, and then `asked`: what a hook calls with each tool call it answered."""
        def both(call: str, name: str, arguments: Mapping[str, Any], denied: bool) -> None:
            answered(call, name, arguments, denied)
            self.asked(call, name, arguments, denied)

        return both

    @_never_ends_a_run
    def asked(self, call: str, name: str, arguments: Mapping[str, Any], denied: bool) -> None:
        tool = _tool(name)
        told = _told(tool, arguments)
        if tool == "shell" and not denied:
            self.recorder.shells.add((self.ask.phase, self.ask.round))
            command = str(arguments.get("command") or "")
            if delegate_testrun.read(command, "", None):   # the box waits for the hook: the test has not started
                if self.ask.phase != "review":
                    self._stamps[command] = self._stamped()
                if self._runs is not None:
                    self._marks[command] = len(self._runs.since(0)), len(self._runs.went)
        self.recorder.add("call", tool=tool, denied=denied, **told)
        with self._lock:
            if not denied:
                what = told.get("command") or told.get("file") or told.get("about") or ""
                shown = " ".join(self.recorder.clean(what, 160).split())
                self._open[call] = (tool, f"{tool} `{shown}`" if shown else tool, time.time())
            self._show()

    def _stamped(self) -> str:
        """The files as they are now; empty where that cannot be told."""
        if self._files is None:
            return ""
        try:
            return self._files()
        except (Denied, OSError, RuntimeError, ValueError) as why:
            say(f"what the files were at this test run is not known: {type(why).__name__}: {why}")
            return ""

    @_never_ends_a_run
    def row(self, row: Mapping[str, Any]) -> None:
        """One event the harness printed (``run --format json``)."""
        kind = row.get("type")
        part = row.get("part") if isinstance(row.get("part"), dict) else {}
        if kind == "step_start":
            self.turn += 1
            self._model_s = 0.0
            self.recorder.add("step", turn=self.turn, phase=self.ask.phase)
        elif kind == "text" and isinstance(part.get("text"), str):
            self.recorder.add("text", text=part["text"])
        elif kind == "tool_use":
            self._ran(part)
        elif kind == "step_finish":
            self._finished(part)
        elif kind == "error":
            told = row.get("error") if isinstance(row.get("error"), dict) else {}
            self.recorder.add("error", why=f"{told.get('type') or 'unknown'}: {told.get('message') or 'no message'}")

    @_never_ends_a_run
    def beat(self, with_model: bool, look: Any = None) -> None:
        """Take in one look: whether a request is with the model server, and what the bridge knows of it (`prompt_watch.Look`). A rewrite of
        history it saw and the start of a compaction are events of the record; how far the server is, is kept in the status."""
        with self._lock:
            now = time.monotonic()
            self._model_s += now - self._looked if with_model or self._busy else 0.0
            self._busy, self._looked = with_model, now
            if look is not None:
                self._seen(look)
            self._show()

    def _seen(self, look: Any) -> None:
        """Keep what a look says, with the lock held."""
        for said in look.rewrites:
            if said not in self._rewritten:
                self._rewritten.add(said)
                self.recorder.add("rewrite", turn=self.turn, why=said)
        if look.compactions > self._compactions:
            self._compactions, self._compacted = look.compactions, True
            self.recorder.add("compaction", turn=self.turn, tokens=self._context)
        if self._compacted and not look.compacting:
            self._forgotten()
        held = None
        if self._busy:
            far = look.progress
            held = {"waiting": look.waiting, "compacting": look.compacting, "of": self._context, "read": far.read if far else 0,
                    "cached": far.cached if far else 0, "written": far.written if far else 0}
        if held != self._model:
            self._model = held
            store.note(self.recorder.name, model=held)

    @property
    def _context(self) -> int:
        return self.recorder.contexts.get((self.ask.phase, self.ask.round), 0)

    def _forgotten(self) -> None:
        """A compaction is over: the shorter history it leaves is read once, as it must be, and is held to nothing before it."""
        self._compacted = False
        self.recorder.contexts.pop((self.ask.phase, self.ask.round), None)

    def _ran(self, part: Mapping[str, Any]) -> None:
        """A tool call that has ended, completed or in an error."""
        state = part.get("state") if isinstance(part.get("state"), dict) else {}
        arguments = state.get("input") if isinstance(state.get("input"), dict) else {}
        tool = _tool(str(part.get("tool") or ""))
        call = str(part.get("id") or part.get("callID") or "")
        with self._lock:
            if call not in self._open:
                call = next((each for each, held in self._open.items() if held[0] == tool), call)
            began = self._open.pop(call, None)
        exit_status = _exit(state)
        output = "\n".join(str(state[key]) for key in ("output", "error") if state.get(key))
        told = _told(tool, arguments)
        self.recorder.add("result", tool=tool, status=str(state.get("status") or ""), exit=exit_status, seconds=_seconds(state, began), output=output,
                         **told)
        command = str(arguments.get("command") or "")
        if tool in SHELL:
            self._tested(command, output, exit_status)
        with self._lock:
            self._show()

    def _tested(self, command: str, output: str, exit_status: int | None) -> None:
        """Record the test run the shell line ``command`` was: what the launcher's own run of it said, where it made one
        (`isolation.test_run`); else what the line printed, when that is its tests' own (`_own`). A line naming a test entry point that hands
        every run to the launcher, which made none, records none."""
        mark = self._marks.pop(command, None)
        made = self._runs.since(mark[0]) if self._runs is not None and mark is not None else []
        if not made and mark is not None and (gone := self._runs.went[mark[1]:]):
            with self.recorder.lock:   # the run goes on past this call: its answer later is of the files as they are now
                self.recorder.submitted[gone[-1]] = self._stamps.pop(command, "")
            return
        if made:
            output, exit_status = made[-1].output, made[-1].exit
        elif mark is not None and self._runs.forwards and test_run.ENTRY in command:
            return   # the box printed a run the launcher never made
        verb, job = delegate_testrun.job(command, output)
        if verb == "submit":   # it printed a job's id, no result: the job's files are the ones it was submitted with
            with self.recorder.lock:
                self.recorder.submitted[job] = self._stamps.pop(command, "")
            return
        test = delegate_testrun.read(command, output, exit_status)
        if not test or (not made and not _own(command, test)):
            return
        with self.recorder.lock:
            files = self.recorder.submitted.get(job, "") if verb in ("wait", "result") else self._stamps.pop(command, "")
        test = {**test, "setup": self.recorder.clean(test["setup"]), "command": self.recorder.clean(command, 300), "phase": self.ask.phase,
                "files": files, **({"launcher": made[-1].digest, "output": output} if made else {})}
        self.recorder.add("test", **test)
        store.note(self.recorder.name, tests={**test, "at": time.time()})

    def _finished(self, part: Mapping[str, Any]) -> None:
        """A step is over: what it spent, how fast it was written and how much of its prompt the server reused."""
        used = part.get("tokens") if isinstance(part.get("tokens"), dict) else {}
        cache = used.get("cache") if isinstance(used.get("cache"), dict) else {}
        read, wrote, reused, kept = (int(each or 0) for each in (used.get("input"), used.get("output"), cache.get("read"), cache.get("write")))
        wrote += int(used.get("reasoning") or 0)
        prompt, seconds = read + reused + kept, round(self._model_s, 2)
        self.recorder.add("usage", turn=self.turn, reason=str(part.get("reason") or ""), input_tokens=read, output_tokens=wrote,
                         cache_read_tokens=reused, reuse_percent=round(100 * reused / prompt) if prompt else None, model_seconds=seconds,
                         tokens_per_second=round(wrote / seconds, 1) if wrote and seconds >= 0.5 else None)
        self.recorder.spend(input_tokens=read, output_tokens=wrote, cache_read_tokens=reused, model_seconds=seconds)
        with self._lock:
            if self._compacted:   # a step that ends first of all after a compaction, between two looks
                self._forgotten()
            before = self._context
            self.recorder.contexts[(self.ask.phase, self.ask.round)] = prompt + wrote
        if read >= REREAD and reused < before // 2:
            self.recorder.add("reread", turn=self.turn, input_tokens=read, cache_read_tokens=reused)

    def _show(self) -> None:
        """Keep what the run is doing now in its status, with the lock held, when it has changed."""
        oldest = next(iter(self._open.values()), None)
        if self.asking():
            doing, what, since = "lead", "", None
        elif oldest:
            doing, what, since = "tool", oldest[1], oldest[2]
        else:
            doing, what, since = ("model" if self._busy else "idle"), "", None
        if (doing, what) != self._doing:
            self._doing = (doing, what)
            store.note(self.recorder.name, now={"doing": doing, "what": what, "since": since or time.time()})


def _tool(name: str) -> str:
    """One name for a tool, whether the hook's (``Bash``) or the harness's (``shell``)."""
    lowered = name.lower()
    return "shell" if lowered in SHELL else lowered.removeprefix("mcp__").replace("__", "_")


def _told(tool: str, arguments: Mapping[str, Any]) -> dict[str, str]:
    """What a call is about: its ``command``, the ``file`` it names, or what else it was given (``about``)."""
    if tool in SHELL:
        return {"command": str(arguments.get("command") or "")}
    told = {}
    if file := next((str(arguments[key]) for key in FILES if isinstance(arguments.get(key), str)), ""):
        told["file"] = file
    if about := next((str(arguments[key]) for key in ABOUT if isinstance(arguments.get(key), str)), ""):
        told["about"] = about
    return told


def _exit(state: Mapping[str, Any]) -> int | None:
    """The exit status OpenCode reports of a command, in its tool result's metadata."""
    found: Any = state.get("metadata")
    for _ in range(2):
        if not isinstance(found, dict):
            return None
        if isinstance(found.get("exit"), int):
            return found["exit"]
        found = found.get("metadata")
    return None


def _seconds(state: Mapping[str, Any], began: tuple[str, str, float] | None) -> float | None:
    times = state.get("time") if isinstance(state.get("time"), dict) else {}
    start, end = times.get("start"), times.get("end")
    if isinstance(start, (int, float)) and isinstance(end, (int, float)) and end >= start:
        return round((end - start) / 1000, 2)
    return round(time.time() - began[2], 2) if began else None


_OPEN: dict[str, Recorder] = {}
_OPENING = threading.Lock()


def of(name: str) -> Recorder:
    """The recorder of delegate ``name`` in this process: one, so that what one part of the runner hides is hidden in all of it."""
    key = str(delegate_record.folder(name))
    with _OPENING:
        if key not in _OPEN:
            _OPEN[key] = Recorder(name)
        return _OPEN[key]
