"""What is measured while the questions are asked: conversations, timeouts, the cache, traces and memory.

Every fixture here is invented. Nothing reads a real store, a real graph, or a real server.
"""
from __future__ import annotations

import contextlib
import json
import sys
import threading
import time
from dataclasses import asdict

import pytest
from conftest import a_row, fake_memory, fake_process

import poolhouse.bench as bench
import poolhouse.serve.process as process_mod
from poolhouse.bench import (
    SHORT,
    TRACE_CAP,
    TRACE_ENV,
    Counting,
    QuestionTimedOut,
    Row,
    _ask_once,
    _flat,
    asking,
    beyond_weights,
    cache_turns,
    concurrent,
    measure,
    missed,
    prefix_kept,
    prefixed,
    runs,
    save,
    table,
    transcript,
    wants_trace,
    watched,
)
from poolhouse.bench.show import peak
from poolhouse.client import ServerUnreachable, Transport
from poolhouse.client.chat import Reply as _Reply
from poolhouse.testing.stand_ins import fake_psutil
from tests.kit.bench import (
    TINY,
    iris,
)

pytestmark = pytest.mark.usefixtures("bench_context_named")


# -- several conversations at once --------------------------------------------------------

class _Overlapping:
    """Answers after a pause and keeps the interval of every call, so a test can see
    whether two calls were ever in flight together. Looks up one thing that matches
    nothing, then names a person it never found. How many calls a turn takes after that
    is `converse`'s business -- it nudges an answer that lit nothing -- not this fake's."""

    def __init__(self, pause: float = 0.1) -> None:

        self.pause = pause
        self.calls: list[tuple[float, float, list[dict]]] = []
        self._lock = threading.Lock()
        self.sampling: dict = {}

    def chat(self, messages, tools=None, **_):

        began = time.time()
        time.sleep(self.pause)
        with self._lock:
            self.calls.append((began, time.time(), list(messages)))
        raw = {"usage": {"prompt_tokens": 40, "completion_tokens": 8},
               "timings": {"prompt_n": 30, "cache_n": 10, "prompt_ms": 20.0,
                           "predicted_ms": 30.0}}
        if tools and not any(m.get("role") == "tool" for m in messages):
            return type("R", (), {"content": "", "thinking": None, "raw": raw, "tool_calls": [
                {"id": "c1", "function": {"name": "look_up",
                                          "arguments": json.dumps({"texts": ["zzqx"]})}}]})()
        return type("R", (), {"content": "Ada Quill works on compilers.", "thinking": None,
                              "raw": raw, "tool_calls": None})()

    def asked(self, question: str) -> list[dict]:
        """The messages the first call of the turn that asked ``question`` was shown."""
        return next(m for _, _, m in self.calls if m[-1].get("content") == question)

    def overlapped(self) -> bool:
        spans = [(a, b) for a, b, _ in self.calls]
        return any(a1 < b2 and a2 < b1
                   for i, (a1, b1) in enumerate(spans) for (a2, b2) in spans[i + 1:])


def test_conversations_really_run_at_the_same_time():

    model = _Overlapping()
    rows, held = concurrent(asking(TINY), [{"q": f"q{n}?", "expect": ["person:ada"]}
                                           for n in range(6)],
                            conversations=3, turns=2, label="t", client=model, graph=TINY)
    assert len(rows) == 6 and len(model.calls) == sum(r.calls for r in rows)
    assert all(r.calls >= 2 for r in rows), "a look_up and an answer at the least"
    assert model.overlapped(), "three conversations on threads must overlap"
    assert held["concurrency"]["seconds"] < sum(r.seconds for r in rows), \
        "the run's clock is over all of them, not their sum"


def test_a_conversation_carries_its_earlier_turns():

    model = _Overlapping(pause=0.0)
    rows, _ = concurrent(asking(TINY), [{"q": "first?"}, {"q": "second?"}, {"q": "third?"}],
                         conversations=1, turns=3, label="t", client=model, graph=TINY)
    assert [(r.conversation, r.turn, r.question) for r in rows] == [
        (0, 0, "first?"), (0, 1, "second?"), (0, 2, "third?")]
    last = model.asked("third?")
    said = [(m["role"], m["content"]) for m in last if m["role"] in ("user", "assistant")]
    assert said == [("user", "first?"), ("assistant", "Ada Quill works on compilers."),
                    ("user", "second?"), ("assistant", "Ada Quill works on compilers."),
                    ("user", "third?")]
    assert not any(m["role"] == "tool" for m in last), "the working is not carried, the answer is"


def test_each_conversation_asks_its_own_stretch_of_the_questions():

    rows, _ = concurrent(asking(TINY), [{"q": f"q{n}?"} for n in range(4)],
                         conversations=2, turns=2, label="t", client=_Overlapping(0.0))
    assert [(r.conversation, r.question) for r in rows] == [
        (0, "q0?"), (0, "q1?"), (1, "q2?"), (1, "q3?")]
    # fewer questions than turns: it wraps rather than stopping short
    rows, _ = concurrent(asking(TINY), [{"q": "only?"}], conversations=2, turns=2,
                         label="t", client=_Overlapping(0.0))
    assert [r.question for r in rows] == ["only?"] * 4


def test_a_turn_records_its_first_token_and_what_it_spent_waiting():
    """The server says what it spent reading and generating; the wall clock less that is
    the waiting, which is the queueing once there are more conversations than slots."""

    rows, held = concurrent(asking(TINY), [{"q": "q?", "expect": ["person:ada"]}],
                            conversations=1, turns=1, label="t", client=_Overlapping(0.1),
                            graph=TINY)
    row = rows[0]
    assert row.calls >= 2 and row.seconds >= 0.1 * row.calls - 1e-6  # three sleeps of 0.1 are 0.30000000000000004
    # 30ms of generating out of a 100ms pause: the first token waited about 70ms
    # real sleeps: a loaded machine (a benchmark, a parallel suite) stretches them, so the
    # bounds say only that the first token came after the wait and before the answer
    assert 0.05 <= row.first_token < row.seconds
    # every call is 20ms reading and 30ms generating by the server's account
    assert row.queued == pytest.approx(row.seconds - 0.05 * row.calls, abs=0.5)
    assert row.cached_tokens == 10 * row.calls and row.processed_tokens == 30 * row.calls
    assert row.unread == ["Ada Quill"], "named, never looked up"
    assert row.shown == [] and row.hit == 0.0, "and F1 is scored as ever"
    assert held["concurrency"]["queued"] == pytest.approx(row.queued)


def test_the_run_reads_the_slots_and_keeps_the_most_the_server_held(monkeypatch, slots):

    seen = iter([{"base_url": "u", "resident_bytes": 3 * 2**30, "weights_bytes": 2**30},
                 {"base_url": "u", "resident_bytes": 2**30, "weights_bytes": 2**30}])
    monkeypatch.setattr(bench, "footprint", lambda url: dict(next(seen)))
    url = slots([{"is_processing": False}, {"is_processing": False}])
    assert bench.slot_count(url) == 2
    _rows, held = bench.concurrent(bench.asking(TINY), [{"q": "q?"}], conversations=1,
                                  turns=1, label="t", client=_Overlapping(0.0),
                                  base_url=url)
    assert held["concurrency"]["slots"] == 2
    assert held["resident_bytes"] == 3 * 2**30, "the peak, not what was left afterwards"
    assert held["kv_and_run_bytes"] == 2 * 2**30, "and the derived figure follows it"
    assert bench.slot_count("http://127.0.0.1:9") == -1


def test_a_concurrent_run_is_kept_and_shown_with_its_marker(capsys, store):

    rows, held = concurrent(asking(TINY), [{"q": f"q{n}?", "expect": ["person:ada"]}
                                           for n in range(6)],
                            conversations=2, turns=3, label="together",
                            client=_Overlapping(0.0), graph=TINY)
    save(store, rows, server={**held, "context": 32768, "slots": 2, "finder": "chars"})
    save(store, [a_row("q?", expected=["person:ada"], shown=["person:ada"])],
         server={"context": 32768, "slots": 2, "finder": "chars"})

    back = {r["label"]: r for r in runs(store)}
    kept = back["together"]["server"]["concurrency"]
    assert kept["conversations"] == 2 and kept["turns"] == 3 and kept["slots"] == -1
    assert kept["seconds"] >= 0 and kept["queued"] >= 0
    assert {(r["conversation"], r["turn"]) for r in back["together"]["rows"]} == {
        (c, t) for c in range(2) for t in range(3)}
    assert all("first_token" in r and "queued" in r for r in back["together"]["rows"])
    assert back["together"]["unread_named"] == 6

    table(runs(store))
    said = capsys.readouterr().out
    head = said.splitlines()[0]
    assert head.split().index("conc") == head.split().index("find") + 1, "beside find"
    lines = {ln.split()[0]: ln for ln in said.splitlines() if ln[:1].isalpha() and ln[:3] != "run"}
    # `together`'s client reports its cache, so its line has a pfx word and `tried`'s has
    # none: the marker is found by what it says, not by where it falls
    assert "2x3" in lines["together"].split()
    assert not any("x" in w and w[0].isdigit() for w in lines["tried"].split())

    missed(runs(store, "together"), everything=True)
    said = capsys.readouterr().out
    assert "2x3 at once" in said
    assert "conversation 1 turn 2" in said and "first token" in said and "queued" in said


def test_the_concurrent_subcommand_smokes_two_conversations_of_one_turn(
        tmp_path, monkeypatch, capsys, bench_files, store):

    monkeypatch.setattr(bench, "ask_from", lambda spec: _Overlapping)
    graph = bench_files.graph()
    asked = tmp_path / "q.jsonl"
    asked.write_text("\n".join(json.dumps({"q": f"q{n}?", "expect": ["person:ada"]})
                               for n in range(5)) + "\n")
    kept = store
    assert bench.main(["concurrent", "two-at-once", "--smoke", "--conversations", "9",
                       "--turns", "9", "--kept", str(kept), "--graph", str(graph),
                       "--questions", str(asked), "--client", "fake:client",
                       "--store", ""]) == 0
    said = capsys.readouterr().out
    first = next(ln for ln in said.splitlines() if not ln.startswith("estimate:"))
    assert first.startswith("two-at-once: 2 conversations of 1 turn(s) at once")
    assert "kept as bench:two-at-once:" in said

    back = runs(kept)[0]
    assert back["server"]["concurrency"]["conversations"] == 2
    assert back["server"]["concurrency"]["turns"] == 1
    assert back["server"]["finder"] == "chars"
    assert len(back["rows"]) == 2


# -- a question that runs past --per-question -------------------------------------------------

class _Stalling:
    """A client whose first call takes longer than the question is allowed and then fails
    the way urllib does at its socket timeout; every later call answers at once."""

    def __init__(self, stall: float) -> None:
        self.stall = stall
        self.transport = Transport()    # the real client has one, so the cap is handed down
        self.given: list[float | None] = []
        self.calls = 0
        self.sampling: dict = {}

    def chat(self, messages, **kw):

        self.calls += 1
        self.given.append(kw.get("timeout"))
        if self.calls == 1:

            time.sleep(self.stall)
            raise ServerUnreachable("cannot reach http://127.0.0.1:1/completion (timed out)")
        return type("R", (), {"content": "a compiler person", "thinking": None, "raw": {},
                              "tool_calls": None})()


def test_a_question_past_the_cap_is_kept_as_timed_out_and_the_run_moves_on(capsys):

    client = _Stalling(stall=0.3)

    def ask(question, counting):
        return counting.chat([{"role": "user", "content": question}])

    rows = measure(ask, [{"q": "who?", "expect": ["person:iris"]},
                         {"q": "and who else?", "expect": ["person:iris"]}],
                   label="t", client=client, log=print, per_question=0.25)
    first, second = rows
    assert first.timed_out and first.seconds == 0.25 and first.shown == []
    assert first.error == "timed out after 0s" and first.hit == 0.0, "no answer, scored wrong"
    assert client.given[0] == pytest.approx(0.25, abs=0.05), "the cap is the call's timeout"
    assert not second.timed_out and second.error == "", "the next question was asked"
    assert "TIMED OUT" in capsys.readouterr().out


def test_a_deadline_already_spent_stops_the_next_call_before_it_is_made():
    """Three calls get one cap between them, not three."""

    class Prompt:
        def chat(self, messages, **kw):
            return type("R", (), {"raw": {}})()


    counting = Counting(Prompt(), deadline=time.time() - 1)
    with pytest.raises(QuestionTimedOut):
        counting.chat([])
    assert counting.timed_out


def test_an_ask_that_swallows_the_timeout_is_still_scored_wrong():

    client = _Stalling(stall=0.3)

    def ask(question, counting):
        with contextlib.suppress(Exception):
            counting.chat([])
        return {"content": "Iris Tamsin, probably", "show": ["person:iris"]}

    row, = measure(ask, [{"q": "who?", "expect": ["person:iris"]}], label="t", client=client,
                   per_question=0.25)
    assert row.timed_out and row.shown == [] and row.answer_chars == 0 and row.hit == 0.0


def test_the_table_counts_timeouts_and_the_detail_names_them(capsys, store):

    rows = [iris("who?", shown=False),
            iris("and who else?")]
    rows[0].timed_out, rows[0].seconds, rows[0].error = True, 300.0, "timed out after 300s"
    save(store, rows, server={"context": 32768, "slots": 1})
    table(runs(store))
    said = capsys.readouterr().out
    head = said.splitlines()[0].split()
    assert head.index("t/o") == head.index("made") + 1
    line = next(ln for ln in said.splitlines() if ln.startswith("tried"))
    assert line.split()[-3] == "1", "one timed out, before the sampling and the program"
    missed(runs(store))
    said = capsys.readouterr().out
    assert "1 timed out)" in said.splitlines()[1]
    assert "who?   [timed out at 300s]" in said and "ERROR timed out after 300s" in said


# The rest of `sweep --fleet` -- discovering real members, planning and dispatching real jobs
# over them -- is in tests/test_fleet_bench.py, beside the real daemons it needs.


# -- the prompt cache, per turn --------------------------------------------------------------

class _Reporting:
    """A client whose every reply carries the ``(cache_n, prompt_n)`` the script says the
    server reported for that call, and nothing else a bench needs."""

    def __init__(self, script):
        self.script = list(script)
        self.sampling: dict = {}

    def chat(self, messages, tools=None, **_):
        cached, processed = self.script.pop(0)
        raw = {"usage": {"prompt_tokens": cached + processed, "completion_tokens": 5},
               "timings": {"cache_n": cached, "prompt_n": processed}}
        return type("R", (), {"content": "a compiler person", "thinking": None, "raw": raw,
                              "tool_calls": None})()


def _asking_calls(n):
    """An `ask` of ``n`` round trips that then lights the compiler."""
    def ask(question, client, **_):
        for _ in range(n):
            client.chat([{"role": "user", "content": question}])
        return {"content": "a compiler person", "show": ["topic:compiler"]}
    return ask


def _cache_row(script, label="cached"):

    row, _ = _ask_once(_asking_calls(len(script)), Row(label=label, question="who?", expected=["topic:compiler"]),
                       client=_Reporting(script))
    return row


def test_a_prefix_that_survives_and_one_that_breaks_are_told_apart_per_turn():
    """The second call of a question should pay for the tool result and the reply and
    nothing before them. Cached tokens that grow past the previous call's whole prompt
    say the prefix was kept; cached tokens that fall back say the system prompt and the
    tool schemas were read again -- which the run's totals cannot see."""

    grew = _cache_row([(0, 900), (900, 120), (1025, 80), (1100, 60)])
    assert grew.cache_calls == [[0, 900], [900, 120], [1025, 80], [1100, 60]]
    assert (grew.prefix_kept, grew.prefix_turns, grew.prefix_hits) == (3, 3, 1.0)
    assert grew.cached_tokens == 3025 and grew.processed_tokens == 1160, "the totals as before"

    reset = _cache_row([(0, 900), (0, 1020), (700, 400), (0, 1500)])
    assert (reset.prefix_kept, reset.prefix_turns, reset.prefix_hits) == (0, 3, 0.0)

    mixed = _cache_row([(0, 900), (900, 120), (0, 1100), (1100, 50)])
    assert (mixed.prefix_kept, mixed.prefix_turns) == (2, 3)
    assert mixed.prefix_hits == pytest.approx(2 / 3)

    # a template re-rendering the turn boundary re-reads a few tokens: still kept
    assert prefix_kept([(0, 900), (895, 130)]) == (1, 1)
    assert prefix_kept([(0, 900), (880, 130)]) == (0, 1), "more than a few is a break"
    # a server that reports nothing says nothing about its cache; one call has no turn
    silent = _cache_row([(0, 0), (0, 0), (0, 0)])
    assert (silent.prefix_turns, silent.prefix_hits) == (0, None)
    assert _cache_row([(0, 900)]).prefix_hits is None


def test_the_run_the_table_the_detail_and_the_export_carry_the_cache_per_turn(capsys, store):

    grew = _cache_row([(0, 900), (900, 120), (1025, 80), (1100, 60)])
    mixed = _cache_row([(0, 900), (900, 120), (0, 1100), (1100, 50)])
    save(store, [grew, mixed], server={"context": 32768, "slots": 1})
    save(store, [a_row("q?", expected=["topic:compiler"], shown=["topic:compiler"])],
         server={"context": 32768, "slots": 1})               # as a run kept before this
    back = {r["label"]: r for r in runs(store)}
    assert back["cached"]["server"]["prefix_hits"] == pytest.approx(5 / 6)
    assert "prefix_hits" not in back["tried"]["server"], "no turn judged: no key, not 0"
    assert back["cached"]["rows"][1]["cache_calls"] == [[0, 900], [900, 120], [0, 1100],
                                                        [1100, 50]]

    table(runs(store))
    said = capsys.readouterr().out
    head = said.splitlines()[0].split()
    assert head.index("peak") == head.index("cached") + 1
    assert head.index("pfx") == head.index("peak") + 1
    new = next(ln for ln in said.splitlines() if ln.startswith("cached"))
    old = next(ln for ln in said.splitlines() if ln.startswith("tried"))
    assert "83%" in new.split() and "83%" not in old.split()
    assert prefixed(back["cached"]["server"]) == "83%" and prefixed(back["tried"]["server"]) == ""
    assert old.split()[3] == "1" and new.split()[3] == "2", "n is still the fourth word"

    missed(runs(store, "cached"), everything=True)
    said = capsys.readouterr().out
    assert "cache 3/3 turns" in said and "cache 2/3 turns" in said
    assert cache_turns(back["tried"]["rows"][0]) == ""
    missed(runs(store, "tried"), everything=True)
    assert "cache " not in capsys.readouterr().out

    assert _flat(back["cached"])["prefix_hits"] == pytest.approx(5 / 6, abs=1e-4)
    assert _flat(back["tried"])["prefix_hits"] is None


def test_the_table_shows_the_most_a_slot_held_in_any_one_call():
    """With a rolling window the conversation's length says nothing about the cache; the
    peak of cached-plus-read over every call is what a slot's context must hold."""

    rows = [{"cache_calls": [[0, 3000], [3000, 900], [3900, 2500]]},
            {"cache_calls": [[0, 2800], [2800, 11000]]},
            {"cache_calls": []}, {}]
    assert peak(rows) == 13800
    assert peak([]) is None and peak([{"cache_calls": [["x", 1]]}]) is None, \
        "nothing counted is not a slot that held nothing"


def test_show_prints_the_peak_column(capsys, store):

    row = iris("who welds?")
    row.cache_calls = [[0, 4000], [4000, 9000]]
    bench.save(store, [row])
    assert bench._main(["show", "--kept", str(store)]) == 0
    out = capsys.readouterr().out
    assert " peak " in out.splitlines()[0] and "12k" in out


# -- the transcript, not only the totals ---------------------------------------------------

class _Talkative:
    """A model that looks something up, shows what it found, then answers -- with the
    timings a served llama.cpp reports on every reply.

    `Counting` reads its bill off exactly these fields, so a fake that returns none of them
    would prove the counting and nothing about the trace. The tool calls are the point:
    this is what one traced question is made of.
    """

    def __init__(self, found: str = "compiler") -> None:
        self.text = found
        self.seen: list[list[dict]] = []
        self.sampling: dict = {}

    def chat(self, messages, tools=None, **kw):
        self.seen.append([dict(m) for m in messages])
        offered = {str((t.get("function") or {}).get("name")) for t in (tools or [])}
        answered = sum(1 for m in messages if m.get("role") == "tool")
        raw = {"model": "invented-e4b.gguf",
               "usage": {"prompt_tokens": 900 + 40 * answered, "completion_tokens": 20},
               "timings": {"prompt_ms": 120.0, "predicted_ms": 300.0,
                           "prompt_n": 40 if answered else 900,
                           "cache_n": 900 if answered else 0,
                           "predicted_n": 20, "draft_n": 16, "draft_n_accepted": 12}}
        if "look_up" in offered and not answered:
            return _Reply(content="", raw=raw, thinking="thinking about it",
                          finish_reason="tool_calls",
                          tool_calls=[{"id": "c1", "function": {
                              "name": "look_up",
                              "arguments": json.dumps({"texts": [self.text]})}}])
        if "show" in offered and answered == 1:
            return _Reply(content="", raw=raw, finish_reason="tool_calls",
                          tool_calls=[{"id": "c2", "function": {
                              "name": "show",
                              "arguments": json.dumps({"ids": ["topic:compiler"]})}}])
        return _Reply(content="Ada Quill works on the compiler.", raw=raw,
                      finish_reason="stop")


def _one_traced_row():
    """One question asked of `_Talkative` through the ordinary asking, traced."""

    model = _Talkative()
    rows = measure(asking(TINY), [{"q": "who works on compilers?",
                                   "expect": ["topic:compiler"]}],
                   label="traced", client=model, graph=TINY, trace=True)
    return rows[0], model


def test_a_sampled_run_traces_and_the_hundred_does_not(monkeypatch):
    """Traces are on where they are affordable and off where they are not, decided by the
    only thing that knows -- how many questions are being asked -- rather than by a flag
    somebody has to remember. The day's sweep scored thousands of tool calls and kept none
    of them, and there is no way to get those back but to spend the GPU again."""

    monkeypatch.delenv(TRACE_ENV, raising=False)
    assert wants_trace(2) and wants_trace(SHORT)
    assert not wants_trace(SHORT + 1) and not wants_trace(100)
    assert wants_trace(100, True) and not wants_trace(2, False)   # a person said so

    monkeypatch.setenv(TRACE_ENV, "1")
    assert wants_trace(100), "a run whose command line has no flag can still be traced"
    monkeypatch.setenv(TRACE_ENV, "0")
    assert not wants_trace(2)
    assert wants_trace(2, True), "and the flag still wins over the environment"


def test_a_traced_question_keeps_every_call_with_its_arguments_and_timings():
    """What the row could not say: which calls the calls were. Each is kept with the tool,
    the arguments, what came back and what the server spent -- the fields `Spent.note`
    reads, so the per-call record and the per-answer totals are one measurement, twice."""
    row, _model = _one_traced_row()

    assert row.trace and row.shown == ["topic:compiler"]
    kinds = [e["role"] for e in row.trace]
    assert kinds[0] == "tools", "the schemas the model was offered, kept once"
    assert kinds[1:3] == ["system", "user"], "then the prompt it was given, in order"
    assert kinds.count("assistant") == row.calls, "one entry per round trip, no more"

    said = [e for e in row.trace if e["role"] == "assistant"]
    assert [c["name"] for e in said for c in e["tool_calls"]] == ["look_up", "show"]
    assert said[0]["tool_calls"][0]["args"] == {"texts": ["compiler"]}
    assert said[1]["tool_calls"][0]["args"] == {"ids": ["topic:compiler"]}
    assert said[0]["model"] == "invented-e4b.gguf" and said[0]["thinking_chars"] == 17
    assert said[0]["finish"] == "tool_calls" and said[-1]["finish"] == "stop"
    assert "look_up" in said[0]["offered"], "and which tools it had to choose from"
    assert said[0]["timings"]["prompt_n"] == 900 and said[1]["timings"]["cache_n"] == 900
    assert said[0]["timings"]["draft_n_accepted"] == 12
    assert said[-1]["content"] == "Ada Quill works on the compiler."

    # the totals are these numbers added up, not a second measurement of the same thing
    assert row.completion_tokens == sum(e["tokens"]["completion"] for e in said)
    assert row.prompt_tokens == sum(e["tokens"]["prompt"] for e in said)
    assert row.draft_taken == sum(e["timings"]["draft_n_accepted"] for e in said)
    assert row.calls == len(said)

    results = [e for e in row.trace if e["role"] == "tool"]
    assert [e["name"] for e in results] == ["look_up", "show"]
    assert results[0]["ids"] == 1, "how many entries came back, not only how many bytes"
    assert results[0]["chars"] == len(results[0]["content"])


def test_a_question_asked_without_a_trace_keeps_none_of_it():
    """The default for a hundred questions, and what every run kept before today: the
    totals, and nothing measured in kilobytes."""

    rows = measure(asking(TINY), [{"q": "who works on compilers?",
                                   "expect": ["topic:compiler"]}],
                   label="untraced", client=_Talkative(), graph=TINY, trace=False)
    assert rows[0].calls >= 2 and rows[0].trace == []


def test_a_tool_result_is_cut_at_two_thousand_characters_and_says_how_long_it_was():
    """A tool result is the largest thing in a conversation and the least of what is being
    taught -- the lesson is the call, not the graph's answer. The whole length is kept
    beside the cut text, so what it cost is not lost with the bytes."""


    class Once:
        def chat(self, messages, **kw):
            return _Reply(content="done", raw={}, finish_reason="stop")

    counting = Counting(Once(), trace=True)
    huge = json.dumps([{"id": f"person:n{i}", "label": "Ada Quill"} for i in range(400)])
    counting.chat([{"role": "user", "content": "who?"},
                   {"role": "tool", "name": "look_up", "content": huge}])
    kept = next(e for e in counting.trace if e["role"] == "tool")
    assert len(kept["content"]) == TRACE_CAP and kept["cut"] is True
    assert kept["chars"] == len(huge) > TRACE_CAP
    assert kept["ids"] == 400, "counted before the cut, not after it"


def test_a_traced_run_reads_back_out_of_the_store_with_its_trace_whole(store):
    """The read-back is the only proof a run exists, and a trace that the store quietly
    dropped would be a fine-tune's data gone the same way twelve runs once went."""
    pytest.importorskip("ladybug", reason="the store needs poolhouse[store]")
    row, _ = _one_traced_row()
    kept = store

    key = save(kept, [row], server={"model": "invented-e4b.gguf", "context": 32768})
    back = next(r for r in runs(kept) if r["key"] == key)
    assert back["traced"] == 1, "the run says how many of its rows carry a transcript"
    assert back["rows"][0]["trace"] == json.loads(json.dumps(row.trace))


def test_an_untraced_run_is_kept_exactly_as_it_was_before_traces_existed(store):
    """A field nobody filled in is a key that says nothing. Every row of every run carrying
    an empty list is how a store grows without measuring anything."""
    pytest.importorskip("ladybug", reason="the store needs poolhouse[store]")
    kept = store
    key = save(kept, [a_row("who?", expected=["person:ada"], shown=["person:ada"])])
    back = next(r for r in runs(kept) if r["key"] == key)
    assert "trace" not in back["rows"][0] and back["traced"] == 0


def test_show_trace_prints_one_line_per_call_with_what_it_called_and_what_it_cost(capsys):
    """`python -m poolhouse.bench show --trace LABEL`: the table says a question took three calls, and
    this says which three. It is where a wrong answer is diagnosed and where a training
    example is read before thousands of them are written from the same rows."""


    row, _ = _one_traced_row()
    kept = [{"label": "e4b-shortlist", "at": "2026-09-02T19:00:00",
             "rows": [asdict(row)], "server": {}}]

    transcript(kept, "e4b")
    said = capsys.readouterr().out
    assert "e4b-shortlist  who works on compilers?" in said
    assert 'look_up({"texts": ["compiler"]})' in said
    assert 'show({"ids": ["topic:compiler"]})' in said
    assert "read 900+0 cached in 120ms" in said and "wrote 20 in 300ms" in said
    assert "accepted 12/16" in said, "what the draft head was worth, call by call"
    assert "2 ids" not in said and "1 ids" in said

    transcript(kept, "e4b", "nothing like this question")
    assert "no traced question found" in capsys.readouterr().out
    transcript([], "")
    assert "POOLHOUSE_BENCH_TRACE=1" in capsys.readouterr().out, "and how to get one"


# -- what the machine was asked for while it was answering -------------------------------------
#
# Flash-Next was described as "about 90G" from readings taken after the last answer, and
# nobody could say whether 90G was its peak or its trough -- so "how many users fit on this
# box" had no number behind it. The sampler reads both figures Activity Monitor shows,
# every couple of seconds, and keeps the worst.

G = 2 ** 30


def _machine(wired, free, inactive):
    """One reading of the machine around the served process."""
    return fake_memory(total=128 * G, available=free + inactive, wired=wired, free=free, inactive=inactive, percent=50.0, used=0)


def test_the_sampler_keeps_the_worst_of_a_rising_series(monkeypatch):
    """Sampled while the questions are asked, both figures, and the machine around them.

    The series is what a load looks like: the resident set climbs as slots fill, the
    footprint climbs behind it, wired follows, and the memory that is there for the asking
    falls. What the run records is the worst of each -- and the worst of `available` is its
    lowest, not its highest.
    """


    footprints = iter([40 * G, 62 * G, 71 * G, 68 * G])
    monkeypatch.setattr(process_mod, "_rusage_footprint", lambda pid: next(footprints))
    monkeypatch.setitem(sys.modules, "psutil", fake_psutil(
        fake_process(["llama-server", "--port", "8099"], [70 * G, 88 * G, 91 * G, 87 * G], pid=4242),
        [_machine(*each) for each in [(84 * G, 30 * G, 6 * G), (92 * G, 14 * G, 5 * G),
                                      (96 * G, 9 * G, 4 * G), (95 * G, 11 * G, 4 * G)]]))
    monkeypatch.setattr("poolhouse.procscan.psutil", sys.modules["psutil"])

    watcher = bench.Watching("http://127.0.0.1:8099", every=0.01,
                                 baseline={"wired": 41 * G}, start=False)
    for _ in range(4):
        watcher._once()
    got = watcher.peaks

    assert got["resident_peak"] == 91 * G, "Real Mem: the highest resident set seen"
    assert got["footprint_peak"] == 71 * G, "Memory: the highest phys_footprint seen"
    assert got["wired_peak"] == 96 * G and got["wired_baseline"] == 41 * G
    assert got["wired_baseline_before_load"] is True
    assert got["available_low"] == 13 * G, "free + inactive at its lowest, not its highest"
    assert got["samples"] == 4 and got["sampled_every"] == 0.01
    assert "sampled" not in got, "a run that sampled a real process says nothing extra"


def test_a_run_against_someone_elses_server_samples_nothing_and_says_so(monkeypatch):
    """Not sampled is not zero: a `--base-url` this machine does not own has no process to
    read, and a row of 0.00G would read as a model that costs nothing."""


    monkeypatch.setattr(process_mod, "_rusage_footprint", lambda pid: 0)
    monkeypatch.setitem(sys.modules, "psutil",
                        fake_psutil(None, [_machine(80 * G, 20 * G, 4 * G)]))
    watcher = bench.Watching("http://elsewhere:8099", every=0.01, start=False)
    watcher._once()
    got = watcher.peaks
    assert got["sampled"] == "no served process on this machine"
    assert "resident_peak" not in got and "footprint_peak" not in got
    assert got["wired_peak"] == 80 * G, "the machine is still this machine"


def test_the_footprint_takes_the_peak_and_the_kv_follows_it(capsys, store):
    """A reading after the last answer is the trough. `footprint` folds in what was sampled
    while the questions were being asked, and `kv+run` is computed from that."""

    watched("http://127.0.0.1:8099", {"resident_peak": 91 * G, "footprint_peak": 71 * G,
                                      "wired_peak": 96 * G, "wired_baseline": 41 * G,
                                      "wired_baseline_before_load": True,
                                      "available_low": 13 * G, "sampled_every": 2.0})
    held = beyond_weights({"resident_bytes": 70 * G, "weights_bytes": 60 * G,
                           "resident_peak": 91 * G, "context": 32768, "slots": 1})
    assert held["resident_bytes"] == 91 * G, "the peak, not the reading taken afterwards"
    assert held["kv_and_run_bytes"] == 31 * G, "and the cache is measured against the peak"

    save(store, [iris("who?")],
         server={"context": 32768, "slots": 1, "resident_bytes": 91 * G,
               "resident_peak": 91 * G, "footprint_peak": 71 * G, "wired_peak": 96 * G,
               "wired_baseline": 41 * G, "wired_baseline_before_load": True,
               "kv_and_run_bytes": 31 * G})
    table(runs(store))
    said = capsys.readouterr().out
    head = said.splitlines()[0]
    assert "real" in head and "mem" in head and "wired" in head
    line = next(ln for ln in said.splitlines() if ln.startswith("tried"))
    assert "91.00G" in line and "71.00G" in line, "Real Mem and Memory, both on the line"
    assert "96.0G+55.0" in line, "the machine's wired, and what the server brought to it"


def test_the_table_says_nothing_rather_than_zero_for_a_run_that_sampled_none(capsys, store):
    save(store, [iris("who?")],
         server={"context": 32768, "slots": 1})
    table(runs(store))
    line = next(ln for ln in capsys.readouterr().out.splitlines() if ln.startswith("tried"))
    assert "0.00G" not in line and "0.0G" not in line, "not sampled is not zero"


def test_the_kernel_read_is_behind_a_seam_and_never_raises(monkeypatch):
    """The one ctypes call in the package. It may fail on any machine, and a memory reading
    is never worth a run not finishing."""

    class _Boom:
        pid = 7
        def memory_info(self):
            raise OSError("gone")

    monkeypatch.setattr(process_mod, "_rusage_footprint", lambda pid: 0)
    assert bench.footprint_of(_Boom()) == 0
    monkeypatch.setattr(process_mod, "_rusage_footprint", lambda pid: 5 * G)
    assert bench.footprint_of(_Boom()) == 5 * G, "the kernel read stands in for psutil"

    plain = fake_process(["llama-server"], 3 * G, pid=7)

    monkeypatch.setattr(process_mod, "_rusage_footprint", lambda pid: 0)
    assert bench.footprint_of(plain) == 3 * G, \
        "no footprint anywhere: on Linux and Windows it is the resident set, said twice"
