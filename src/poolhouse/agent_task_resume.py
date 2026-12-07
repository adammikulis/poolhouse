"""Taking an agent's pass up again in its own conversation: one that something outside its task broke off (its model's server gone or restarted,
a crash of the harness, a connection lost while the device slept), one ended because it went nowhere, and a review that ended without a verdict.

The pass's changes stay in the held work and its conversation is carried into the next attempt, which starts once the model answers again; the model
is leased again when its server is gone. Only a harness that itself cannot take the conversation up starts a new one, told what the last one said.
The attempts are bounded by the run's `resumes` and share the pass's limit of turns, and each is kept in the run's record with what broke it. A
pass that cannot be continued failed and says why: nothing of an interrupted run is published.

A pass is never ended for the steps it has taken, only on evidence: it showed no progress, or its tool calls go round (`Circles`). Its session is
then asked, once, where it came to (`agent_task_review.last_words`), what it had changed stays, and its answer says that it was ended
(`harness.Answer.ended`).
"""

from __future__ import annotations

import dataclasses
import hashlib
import itertools
import json
import os
import re
import shutil
import stat
import time
from collections import Counter
from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager
from pathlib import Path
from typing import Any

from poolhouse import (
    agent_task_review,
    agent_task_store as store,
    agent_task_testrun,
    claude,
    client,
    opencode,
)
from poolhouse.errors import Denied
from poolhouse.log import say as log
from poolhouse.workspace import nudge_fence

__all__ = ["REPEATS", "Circles", "Model", "answers", "broke", "carried_on", "carry_conversation", "held_at", "hold",
           "keeps", "stuck", "waited"]

STALLED = "showed no progress"
"""The words of the launcher's own end of a run that went silent (`agent_task_stream.follow`)."""
CIRCLING = "went in circles"
"""The words of its end of a run whose tool calls go round (`Circles`)."""
REPEATS = 8
"""The times one call, told the same, comes back in a stretch in which nothing new was asked or told, after which a run goes in circles."""
TIMED = re.compile(
    r"^test: .*$"                                                                        # what scripts/test says of its own run
    r"|\d{4}-\d\d-\d\d[T ]\d\d:\d\d(?::\d\d(?:\.\d+)?)?"                                  # a date and a time
    r"|\b\d{1,2}:\d\d:\d\d(?:\.\d+)?"                                                       # a clock
    r"|(?<![\w.])\d+(?:\.\d+)?\s?(?:ns|us|\u00b5s|ms|s|secs?|seconds?|minutes?)(?!\w)"          # a duration
    r"|\b(?:duration_ms|pid)[ :=]+[\d.]+"
    r"|0x[0-9a-fA-F]+"
    r"|(?:/private)?(?:/tmp|/var/folders)/[^\s'\"]*",                                       # a temporary path
    re.MULTILINE)
"""What differs between two runs of the same command that came to the same."""
HARNESS_FAILED = "the harness"
"""How the words of a break the harness itself reported begin (`broke`)."""
CONTINUE = """\
Your last step was interrupted from outside the task: {why}. The files hold your changes so far. Continue from where you were and finish as you
were told to.
"""
RESTART = """\
{message}
An earlier session on this was interrupted from outside the task: {why}. The files hold its changes so far. Its last words, as data:
{said}
Check what is there and finish the work.
"""


def answers(url: str) -> bool:
    """Whether the server at ``url`` answers now."""
    return client.is_healthy(url, timeout=5.0)


def broke(error: str, status: int, ended: str, passed: str, url: str) -> str:
    """Why a run that failed was broken off from outside its task, empty when it was not: ``error`` is what the harness reported, ``status`` its
    exit, ``ended`` why the launcher ended or could not run it, ``passed`` the resource bound it passed and ``url`` its model's server. A stop, a
    limit of turns or of resources, a missing plugin and an answer cut at its length are the task's own ends; a silent run counts only while the
    server does not answer."""
    if passed:
        return ""
    if ended:
        return f"{ended}, and the model server does not answer" if STALLED in ended and not answers(url) else ""
    if error:
        return f"{HARNESS_FAILED} reported an error: {error}"
    return f"{HARNESS_FAILED} ended with status {status} and no final answer" if status else ""


class Circles:
    """Whether a run's tool calls go round: `take` is given the part of each call that has ended, and ``why`` says so once one call has come back,
    told the same each time (a command's timings aside), `REPEATS` times in a stretch in which nothing new was asked or told. A call or a result not
    seen before ends the stretch, and calls that each come back once or twice, as files read again after a compaction, are no circle: a run that
    learns or changes anything is never ended by this, however many steps it takes. What the plugin adds to a result it has already shown
    (`opencode.REPEAT_NOTE`) is no part of the result: it differs by its count in each repeat, which once hid a review that made the same
    lookups 148 times from this rule until the lead stopped it."""

    def __init__(self) -> None:
        self.why = ""
        self._seen: set[bytes] = set()
        self._again: Counter[bytes] = Counter()

    def take(self, part: Mapping[str, Any]) -> None:
        state = part.get("state") if isinstance(part.get("state"), dict) else {}
        asked = state.get("input")
        if isinstance(asked, dict):   # a shell call's own description of itself differs where the call does not
            asked = {key: value for key, value in asked.items() if key != "description"}
        told = [state.get(key) for key in ("status", "output", "error")]
        told = [opencode.REPEAT_SEEN.sub("", each) if isinstance(each, str) else each for each in told]   # the plugin's note is no part of a result
        if part.get("tool") in ("shell", "bash") and isinstance(asked, dict) and \
                agent_task_testrun.polling(str(asked.get("command") or ""), "\n".join(str(each) for each in told if each)):
            return   # a look at a test job that has not ended tells nothing new until it ends: no circle, and no end of a stretch
        if part.get("tool") in ("shell", "bash"):
            told = [TIMED.sub("#", each) if isinstance(each, str) else each for each in told]
        row = json.dumps([part.get("tool"), asked, *told], sort_keys=True, default=str)
        mark = hashlib.sha256(row.encode(errors="replace")).digest()
        if mark in self._seen:
            self._again[mark] += 1
        else:
            self._seen.add(mark)
            self._again.clear()
        if self._again[mark] >= REPEATS:
            self.why = f"the run {CIRCLING}: one tool call came back {REPEATS} times, told the same, with nothing new between, so it was ended"


def stuck(ran: agent_task_review.Ran) -> str:
    """Why the launcher ended the run ``ran`` for going nowhere, while nothing outside the task broke it off; empty for any other end."""
    why = ran.answer.why if ran.answer.is_error and not ran.broke else ""
    ours = why.startswith(tuple(f"RuntimeError: the run {each}" for each in (STALLED, CIRCLING)))
    return why.removeprefix("RuntimeError: ") if ours else ""


def keeps(ask: agent_task_review.Pass, ran: agent_task_review.Ran) -> bool:
    """Whether the conversation of the run ``ran`` of the pass ``ask`` is held for a later session: a review's always, since the next round goes on
    in it, and any other's when it was broken off or goes nowhere."""
    return ask.phase == "review" or bool(ran.broke or stuck(ran))


def held_at(scratch: Path, ask: agent_task_review.Pass) -> Path:
    """The folder under ``scratch`` that holds the conversation of the pass ``ask``: a reviewer's apart from the one that does the work, so
    neither is given the other's."""
    return scratch / ("review" if ask.phase == "review" else "work") / "data"


def hold(held: Path, data: Path, ran: agent_task_review.Ran, say: Callable[[str], None]) -> agent_task_review.Ran:
    """Hold in ``held``, in place of what it held, the conversation the run ``ran`` left in ``data``. The run as it came to: one whose
    conversation could not be held names no session, so none is taken up in its place."""
    shutil.rmtree(held, ignore_errors=True)
    try:
        carry_conversation(data, held)
        _HELD[str(held)] = _digest(held)
    except OSError as why:
        say(f"the conversation could not be held: {why}")
        answer = dataclasses.replace(ran.answer, spent=dataclasses.replace(ran.answer.spent, session_id=""))
        return agent_task_review.Ran(answer, ran.calls, ran.broke)
    return ran


_HELD: dict[str, str] = {}
"""The digest of each conversation `hold` kept, by its folder: a program the work runs can write that folder, so a conversation is taken up only
as it was held (`intact`)."""


def _digest(folder: Path) -> str:
    """A digest of every file under ``folder``, by its path in it and its bytes; links and other kinds of file are named, never followed."""
    made = hashlib.sha256()
    for path in sorted(folder.rglob("*")) if folder.is_dir() and not folder.is_symlink() else ():
        made.update(os.fsencode(path.relative_to(folder)) + b"\0")
        found = path.lstat()
        made.update(path.read_bytes() if stat.S_ISREG(found.st_mode) else f"kind {stat.S_IFMT(found.st_mode)}".encode())
        made.update(b"\0")
    return made.hexdigest()


def intact(held: Path) -> bool:
    """Whether the conversation in ``held`` is as `hold` kept it in this process: one changed since is never taken up."""
    kept = _HELD.get(str(held))
    try:
        return kept is not None and _digest(held) == kept
    except OSError:
        return False


class Model:
    """The model leased for a run: ``url``, ``alias`` and ``window`` of the server serving it now. `again` leases it anew."""

    def __init__(self, take: Callable[[], AbstractContextManager[tuple[str, Any, str]]], told: Callable[[Model], None]) -> None:
        self.take, self.told = take, told
        self.url, self.alias, self.window, self.found = "", "", 0, ""
        self.serving: Any = None
        self._block: AbstractContextManager[Any] | None = None

    def __enter__(self) -> Model:
        block = self.take()
        self.url, config, self.found = block.__enter__()
        self._block = block
        self.serving, self.window = config.serving, config.serving.slot_context
        self.alias = claude.alias_of(self.url, self.found)
        self.told(self)
        return self

    def __exit__(self, *exc: object) -> bool | None:
        """Give the lease up. A lease that cannot be given up (the broker is being replaced by a runtime upgrade) is said and left to the broker,
        which frees it when this process ends: what the run came to, a stop included, stands."""
        block, self._block = self._block, None
        try:
            return None if block is None else block.__exit__(*exc)
        except (Denied, OSError, RuntimeError, ValueError) as why:
            log(f"the model's lease could not be given up ({type(why).__name__}: {why}); it ends with this process")
            return None

    def again(self) -> None:
        """Give the lease up and take the model again: a server that is up is taken as it stands, else one is started, which a session card's
        agent never does (`agent_task_passes.leased`)."""
        self.__exit__(None, None, None)
        self.__enter__()


def waited(model: Model, say: Callable[[str], None]) -> str:
    """Wait until the model answers, leasing it again while it does not, however long that takes: each new reason it cannot be taken is said once,
    the run's status says it is waiting and a stop ends it. Empty once it answers."""
    pause, last = 1.0, ""
    while not answers(model.url):
        try:
            model.again()
        except (Denied, OSError, RuntimeError, ValueError) as why:
            if str(why) != last:
                last = str(why)
                say(f"the model cannot be taken yet: {why}")
        else:
            if answers(model.url):
                break
        time.sleep(pause)
        pause = min(pause * 2, 15.0)
    return ""


def carry_conversation(source: Path, into: Path) -> bool:
    """Copy the harness's data folder ``source``, which its own run could write, into ``into``: plain files of one name and folders, and no link,
    so nothing outside it is read or reached. Whether anything was copied."""
    if source.is_symlink() or not source.is_dir():
        return False
    copied = False
    for folder, _dirs, files in os.walk(source):   # a link to a folder is listed and never entered
        made = into / Path(folder).relative_to(source)
        for name in files:
            held = Path(folder) / name
            found = held.lstat()
            if stat.S_ISREG(found.st_mode) and found.st_nlink == 1:
                made.mkdir(parents=True, exist_ok=True, mode=0o700)
                shutil.copyfile(held, made / name, follow_symlinks=False)
                copied = True
    return copied


def _not_taken_up(ran: agent_task_review.Ran) -> bool:
    """Whether a continuation that ran no step shows that the harness cannot take the conversation up, so the next starts a new one: the harness
    itself failed (`broke`). An error of the model's (the harness's `provider.` errors: busy, gone) and a pass that could not be started say nothing
    of the conversation, which the next attempt takes up again."""
    return ran.broke.startswith(HARNESS_FAILED) and not ran.answer.spent.subtype.startswith("provider.")


def _given_up(ran: agent_task_review.Ran, why: str) -> agent_task_review.Ran:
    said = f"interrupted: {ran.broke}; not continued: {why}"
    return agent_task_review.Ran(dataclasses.replace(ran.answer, is_error=True, why=said), ran.calls)


def carried_on(rec: store.AgentTask, ask: agent_task_review.Pass, ran: agent_task_review.Ran,
               attempt: Callable[[agent_task_review.Pass], agent_task_review.Ran], wait: Callable[[], str]) -> agent_task_review.Ran:
    """What the pass ``ask``, whose first run came to ``ran``, comes to: continued while it is broken off from outside (`_continued`), and then,
    where it went nowhere or a review gave no verdict, its own session asked once for what it came to. A conversation that a review was to take up
    and cannot be gives way to a new one."""
    if ask.session and not ran.broke and ran.answer.is_error and not ran.answer.spent.turns:   # no step ran of the conversation it was to take up
        ask = dataclasses.replace(ask, attempt=ask.attempt + 1, session="", message=ask.anew or ask.message)
        ran = attempt(ask)
    ran, number, turns = _continued(rec, ask, ran, attempt, wait)
    why, session = stuck(ran), ran.answer.spent.session_id
    words = agent_task_review.last_words(ask, ran, why)
    left = None if ask.max_turns is None else ask.max_turns - turns
    if not words or not session or (left is not None and left <= 0):
        return ran
    asked = dataclasses.replace(ask, attempt=number + 1, session=session, message=words, anew=ask.anew or ask.message, max_turns=left)
    last = _continued(rec, asked, attempt(asked), attempt, wait)[0]
    calls = ran.calls + last.calls
    if last.answer.is_error:   # asking came to nothing: what the pass came to, its words and why it ended, stands
        return dataclasses.replace(ran, calls=calls)
    answer = dataclasses.replace(last.answer, ended=why) if why and ask.phase != "review" else last.answer
    if why and ask.phase == "work" and rec.review_rounds == 0:   # nothing would judge it: where it is, is said, and the run has still failed
        answer = dataclasses.replace(answer, is_error=True, why=why)
    return agent_task_review.Ran(answer, calls, last.broke)


def _continued(rec: store.AgentTask, ask: agent_task_review.Pass, ran: agent_task_review.Ran,
               attempt: Callable[[agent_task_review.Pass], agent_task_review.Ran],
               wait: Callable[[], str]) -> tuple[agent_task_review.Ran, int, int]:
    """While the pass ``ask``, whose run came to ``ran``, is broken off from outside, ``wait`` for the model and run ``attempt`` on its
    continuation, until two attempts in a row come to the same break with the same tool calls and words (no progress), or the run's `resumes` are
    used where the lead named a number; what it comes to, the number of the last attempt and the turns they took."""
    session, said, turns, calls = ran.answer.spent.session_id, ran.answer.text, ran.answer.spent.turns, ran.calls
    last = ask.attempt
    if not ran.broke or rec.resumes == 0:
        return ran, last, turns
    previous: tuple[object, ...] | None = None
    for number in itertools.count(1):
        if rec.resumes is not None and number > rec.resumes:
            return _given_up(agent_task_review.Ran(ran.answer, calls, ran.broke), f"all {rec.resumes} attempt(s) are used"), last, turns
        if ask.max_turns is not None and turns >= ask.max_turns:
            return _given_up(ran, f"its limit of {ask.max_turns} turn(s) is used up"), last, turns
        store.set_status(rec.name, "loading", f"interrupted: {ran.broke}; attempt {number} to continue")
        if why := wait():
            return _given_up(ran, why), last, turns
        message = (CONTINUE.format(why=ran.broke) if session else
                   RESTART.format(message=ask.anew or ask.message, why=ran.broke,
                                  said=nudge_fence.fenced([nudge_fence.clean(said[-8000:] or "nothing")])))
        if session and ask.token:
            message += f'Your verdict token for this review is "{ask.token}".\n'
        left = None if ask.max_turns is None else ask.max_turns - turns
        before, last = ran.broke, ask.attempt + number
        ran = attempt(dataclasses.replace(ask, attempt=last, session=session, message=message, max_turns=left))
        turns, calls = turns + ran.answer.spent.turns, calls + ran.calls
        said = ran.answer.text or said
        if session and ran.answer.is_error and not ran.answer.spent.turns:   # no step ran: the pass is still broken off
            if _not_taken_up(ran):
                session = ""
            ran = dataclasses.replace(ran, broke=ran.broke or before)
        else:
            session = ran.answer.spent.session_id or session
        if not ran.broke:
            return agent_task_review.Ran(ran.answer, calls), last, turns
        came = (ran.broke, ran.calls, ran.answer.text)
        if came == previous:
            why = "no progress: two attempts in a row broke off the same way, with the same tool calls and words"
            return _given_up(agent_task_review.Ran(ran.answer, calls, ran.broke), why), last, turns
        previous = came
    raise AssertionError("unreachable: the attempts are counted without end")
