"""What a run kept says when it is read back: the score, the table, the sample and the export.

Every fixture here is invented. Nothing reads a real store, a real graph, or a real server.
"""
from __future__ import annotations

import json
import pathlib
from argparse import Namespace
from dataclasses import asdict, dataclass
from typing import ClassVar

import pytest
from conftest import a_row

import poolhouse.bench as bench
from poolhouse.bench import (
    SHORT,
    Row,
    _hit,
    _how_many,
    _idle,
    _plain,
    _precision,
    _recall,
    busy,
    derived,
    drafting,
    empties,
    export,
    forget,
    invented_digest,
    missed,
    pareto,
    plot,
    rates,
    runs,
    sample,
    sampled,
    sampling_from,
    save,
    table,
)
from poolhouse.bench.score import COSTS
from poolhouse.graph.community import QUESTIONS, graph
from poolhouse.graph.store import GraphStore
from poolhouse.testing.fakes import fake_serve
from tests.kit.bench import (
    iris,
    offline_serving,
    preflight_ok,
    tiny_store,
)

pytestmark = pytest.mark.usefixtures("bench_context_named")


def test_hit_is_how_well_what_was_shown_matched_what_was_wanted():
    """F1, not recall. Recall alone made a 2B model look more accurate than a 120B, because
    it showed six entries where fewer than two were wanted and was charged nothing for it."""
    assert _hit({"expected": ["person:iris"], "shown": ["person:iris"]}) == 1.0
    assert _hit({"expected": ["person:iris"], "shown": []}) == 0.0
    assert _hit({"expected": ["person:iris"], "shown": ["topic:welding"]}) == 0.0
    assert _hit({"expected": [], "shown": ["person:iris"]}) == -1.0    # nothing to score

    # half of what was wanted, and all of what was shown was wanted
    assert _hit({"expected": ["person:iris", "person:otto"],
                 "shown": ["person:iris"]}) == pytest.approx(2 / 3)
    # everything wanted was found, but half of what was shown was noise
    assert _hit({"expected": ["person:iris"],
                 "shown": ["person:iris", "org:pellard"]}) == pytest.approx(2 / 3)


def test_showing_everything_does_not_score_well():
    """The test that was missing. A model that lights the whole graph on every question had
    a perfect score under recall, which is how a gameable metric goes unnoticed for a day."""

    graph_ids = [f"n{i}" for i in range(17)]
    everything = {"expected": ["n3", "n9"], "shown": graph_ids}

    assert _recall(everything) == 1.0            # it did find them, technically
    assert _precision(everything) == pytest.approx(2 / 17)
    assert _hit(everything) < 0.25               # and it is not a good answer

    # a precise answer that misses one beats a complete answer that shows everything
    careful = {"expected": ["n3", "n9"], "shown": ["n3"]}
    assert _recall(careful) < _recall(everything)
    assert _hit(careful) > _hit(everything)


def test_showing_nothing_does_not_score_well_either():
    """Precision alone is the opposite trap: saying nothing is perfect by it."""

    silent = {"expected": ["n3"], "shown": []}
    assert _precision(silent) == 0.0
    assert _hit(silent) == 0.0


def test_recall_and_precision_are_kept_beside_the_score():
    """The pair is what says *how* a run was wrong; the single number cannot."""

    spraying = {"rows": [{"expected": ["n1"], "shown": ["n1", "n2", "n3", "n4"],
                          "seconds": 1.0, "processed_tokens": 10, "completion_tokens": 1}],
                "server": {}}
    d = derived(spraying)
    assert d["recall"] == 1.0
    assert d["precision"] == pytest.approx(0.25)
    assert d["shown_per_question"] == 4.0 and d["wanted_per_question"] == 1.0
    assert d["right"] == pytest.approx(0.4)


def test_row_hit_and_the_kept_form_agree():
    """`Row.hit` and `_hit` read the same row, one live and one out of a store."""
    row = a_row("who welds?", expected=["person:iris", "person:otto"], shown=["person:otto"])

    assert row.hit == _hit(asdict(row)) == pytest.approx(2 / 3)
    assert row.recall == 0.5 and row.precision == 1.0


def test_missed_prints_the_questions_that_fell_short_and_not_the_others(capsys):
    kept = [{"label": "tried", "at": "2026-01-01T00:00:00", "rows": [
        {"question": "who welds?", "expected": ["person:iris"], "shown": ["person:iris"],
         "calls": 4, "answer_chars": 300},
        {"question": "who sells?", "expected": ["person:otto"], "shown": [],
         "calls": 2, "answer_chars": 90},
    ]}]
    missed(kept)
    said = capsys.readouterr().out
    assert "who sells?" in said
    assert "who welds?" not in said              # a question answered in full is not a miss
    assert "person:otto" in said and "(nothing)" in said
    assert "2 calls, 90 chars" in said           # the cost is what explains the miss

    missed(kept, everything=True)
    assert "who welds?" in capsys.readouterr().out


def test_missed_says_so_when_a_run_answered_everything(capsys):
    missed([{"label": "tried", "rows": [
        {"question": "who welds?", "expected": ["person:iris"], "shown": ["person:iris"]}]}])
    assert "every question answered in full" in capsys.readouterr().out


def test_missed_shows_an_error_and_skips_unscored_rows(capsys):
    missed([{"label": "tried", "rows": [
        {"question": "hello", "expected": [], "shown": []},          # not a scored question
        {"question": "who welds?", "expected": ["person:iris"], "shown": [],
         "error": "TimeoutError: no reply"},
    ]}])
    said = capsys.readouterr().out
    assert "hello" not in said
    assert "TimeoutError: no reply" in said


def test_missed_on_nothing(capsys):
    missed([])
    assert "nothing kept yet" in capsys.readouterr().out


def test_a_run_kept_reads_back_as_it_was_written(store):
    rows = [iris("who welds?"),
            a_row("who sells?", expected=["person:otto"], shown=[])]
    key = save(store, rows, server={"context": 32768, "slots": 2})
    assert key.startswith("bench:tried:")

    back = runs(store)
    assert len(back) == 1
    assert back[0]["label"] == "tried"
    assert back[0]["server"]["context"] == 32768
    assert [r["question"] for r in back[0]["rows"]] == ["who welds?", "who sells?"]
    assert [_hit(r) for r in back[0]["rows"]] == [1.0, 0.0]

    assert runs(store, "tried") == back
    assert runs(store, "never-run") == []        # a label nobody used is empty, not an error


def test_table_reads_a_kept_run(capsys, store):
    save(store, [iris("who welds?")],
         server={"context": 32768, "slots": 2, "kv_and_run_bytes": 2 * 2**30,
               "bytes_per_1k_context": 32 * 2**20})
    table(runs(store))
    said = capsys.readouterr().out
    assert "tried" in said
    assert "32k x2" in said                      # the context is on the line, always
    assert "100%" in said
    assert "2.00G" in said and "32.0M" in said


def test_the_table_says_how_many_questions_a_run_answered(capsys, store):
    """A run of ten against a run of nine is two measurements, not one comparison.

    Adding a question changes every score after it. Without the count on the line the two
    sit adjacent looking comparable, which is how an 85% got read against an earlier 72%
    when the only difference was a question that had not existed before.
    """
    save(store, [iris(f"q{n}?")
                 for n in range(9)], server={"context": 32768, "slots": 2})
    save(store, [iris(f"q{n}?")
                 for n in range(10)], server={"context": 32768, "slots": 2})

    table(runs(store))
    lines = [ln for ln in capsys.readouterr().out.splitlines() if ln.startswith("tried")]
    assert len(lines) == 2
    # "tried  32k x2  9 ..." -- the context field carries a space, so n is the fourth word
    assert lines[0].split()[3] == "9"
    assert lines[1].split()[3] == "10"


def test_table_on_nothing(capsys):
    table([])
    assert "nothing kept yet" in capsys.readouterr().out


def test_two_runs_in_one_second_do_not_replace_each_other(store):
    """A run took minutes when the key was a timestamp. Cached, it takes no time at all."""
    first = save(store, [iris("q?")])
    second = save(store, [iris("q?", shown=False)])
    assert first != second
    kept_runs = runs(store, "tried")
    assert len(kept_runs) == 2
    assert [_hit(r["rows"][0]) for r in kept_runs] == [1.0, 0.0]     # both, in order


def test_the_table_records_the_sampling_and_the_draft_a_run_used(capsys, store):
    """A run at one temperature against a run at another is two measurements.

    Same lesson as `ctx` and `n`: the only way to know later is to write it down now, and a
    column is cheaper than remembering which afternoon a setting changed.
    """
    row = iris("who?")
    row.draft_tokens, row.draft_taken = 54, 41
    save(store, [row], server={"context": 32768, "slots": 4,
                             "sampling": {"temperature": 1.0, "top_p": 0.95, "top_k": 64}})
    table(runs(store))
    said = capsys.readouterr().out
    assert "t1 p.95 k64" in said
    assert "76%" in said                       # 41 of 54 guesses kept
    assert "sampling" in said                  # and the column is named


def test_a_run_with_no_draft_and_no_recorded_sampling_says_so(capsys):

    assert drafting([{"draft_tokens": 0, "draft_taken": 0}]) == "none", \
        "a llama-server that drafted nothing has no head"
    assert drafting([{"draft_tokens": None, "draft_taken": None}]) == "-", \
        "a program that does not say drafted is not a program with no head"
    assert drafting([{"draft_tokens": 10, "draft_taken": 5}]) == "50%"
    assert sampled({}) == "-"
    assert sampled({"sampling": {}}) == "-"
    assert sampled({"sampling": {"temperature": 0.0}}) == "t0"


def test_sampling_overrides_are_only_what_was_asked_for():
    """Anything not given falls through to the model's own card, rather than being defaulted
    here — which would quietly overrule a publisher."""


    assert sampling_from(Namespace(temperature=None, top_p=None, top_k=None, min_p=None)) == {}
    assert sampling_from(Namespace(temperature=0.0, top_p=None, top_k=None, min_p=None)) \
        == {"temperature": 0.0}                # nought is a choice, not an absence
    assert sampling_from(Namespace(temperature=1.0, top_p=0.95, top_k=64, min_p=None)) \
        == {"temperature": 1.0, "top_p": 0.95, "top_k": 64}


def test_derived_puts_accuracy_over_each_scarcity():
    """A score alone cannot choose between a model that is better and one that is cheaper."""

    run = {"server": {"kv_and_run_bytes": 2 * 2**30},
           "rows": [{"expected": ["a"], "shown": ["a"], "seconds": 10.0, "calls": 2,
                     "processed_tokens": 800, "completion_tokens": 200},
                    {"expected": ["b"], "shown": [], "seconds": 10.0, "calls": 2,
                     "processed_tokens": 800, "completion_tokens": 200}]}
    d = derived(run)
    assert d["right"] == 0.5 and d["questions"] == 2
    assert d["seconds"] == 20.0 and d["paid_tokens"] == 2000
    assert d["right_per_minute"] == pytest.approx(0.5 * 60 / 20)
    assert d["right_per_1k"] == pytest.approx(0.5 * 1000 / 2000)
    assert d["right_per_gb"] == pytest.approx(0.25)
    # one right answer out of two questions took all twenty seconds and all two thousand
    assert d["seconds_per_right"] == pytest.approx(20.0)
    assert d["tokens_per_right"] == pytest.approx(2000.0)


def test_derived_on_a_run_that_got_nothing_right_divides_by_nothing():

    d = derived({"rows": [{"expected": ["a"], "shown": [], "seconds": 5.0,
                           "processed_tokens": 100, "completion_tokens": 10}]})
    assert d["right"] == 0.0
    assert d["right_per_minute"] == 0.0            # a rate of nothing is still a rate
    assert "seconds_per_right" not in d            # but the inverse has no meaning
    assert derived({"rows": []}) == {}


def test_the_frontier_keeps_only_what_nothing_beats_on_both_axes():

    def run(label, right, seconds):
        rows = [{"expected": ["a"], "shown": ["a"] if n < right else [], "seconds": seconds / 10,
                 "processed_tokens": 10, "completion_tokens": 1} for n in range(10)]
        return {"label": label, "rows": rows, "server": {}}

    fast = run("fast", 5, 10.0)          # 50% in 10s
    good = run("good", 9, 100.0)         # 90% in 100s
    both = run("both", 7, 50.0)          # 70% in 50s -- beaten by neither
    worse = run("worse", 5, 80.0)        # 50% in 80s -- fast is as good and quicker

    on = [str(o["label"]) for o in pareto([fast, good, both, worse], cost="seconds")]
    assert on == ["fast", "both", "good"]          # cheapest first
    assert "worse" not in on


def test_the_frontier_can_be_drawn_against_tokens_instead_of_time():

    def run(label, right, tokens):
        return {"label": label, "server": {},
                "rows": [{"expected": ["a"], "shown": ["a"] if n < right else [],
                          "seconds": 1.0, "processed_tokens": tokens // 10,
                          "completion_tokens": 0} for n in range(10)]}

    thrifty, lavish = run("thrifty", 8, 1000), run("lavish", 8, 9000)
    on = [str(o["label"]) for o in pareto([thrifty, lavish], cost="paid_tokens")]
    assert on == ["thrifty"]             # same accuracy, nine times the tokens


def test_the_frontier_compares_runs_per_question_and_not_by_their_totals(tmp_path, capsys):
    """Twenty questions at 30 s each is 600 s; a hundred at 27 s each is 2700 s. On the
    totals the short run is the cheaper; per question the long one is."""

    def run(label, questions, each, tokens, *, counted=True):
        rows = [{"expected": ["a"], "shown": ["a"] if n % 2 else [], "seconds": each,
                 "processed_tokens": tokens, "completion_tokens": 0, "calls": 3,
                 **({"unread_named": 1 if n == 0 else 0} if counted else {})}
                for n in range(questions)]
        return {"label": label, "rows": rows, "server": {"kv_and_run_bytes": 2**30}}

    short, long = run("short", 20, 30.0, 300), run("long", 100, 27.0, 250)
    got = derived(long)
    assert got["seconds_per_question"] == pytest.approx(27.0)
    assert got["tokens_per_question"] == pytest.approx(250.0)
    assert got["calls_per_question"] == pytest.approx(3.0)
    assert got["made_per_question"] == pytest.approx(0.01)
    assert derived(run("older", 10, 1.0, 1, counted=False))["made_per_question"] is None, \
        "a run from before the count is not one that made nothing up"

    assert COSTS == {"seconds": "seconds_per_question", "paid_tokens": "tokens_per_question",
                     "kv_bytes": "kv_bytes", "generated_tokens": "generated_per_question"}
    assert [o["label"] for o in pareto([short, long], cost="seconds")] == ["long"]
    assert [o["label"] for o in pareto([short, long], cost="paid_tokens")] == ["long"]
    # what a conversation holds is not divided by how many were asked
    assert {o["label"] for o in pareto([short, long], cost="kv_bytes")} == {"short", "long"}

    rates([short, long])
    said = capsys.readouterr().out
    by_label = {ln.split()[0]: ln for ln in said.splitlines() if ln.startswith(("short", "long"))}
    assert "*" in by_label["long"] and "*" not in by_label["short"]
    assert "per question" in said

    drawn = pathlib.Path(plot([short, long], tmp_path / "f.html")).read_text()
    assert "per question" in drawn.split("<svg")[0], "the title names the axis"
    assert "27.0 s per question" in drawn and "30.0 s per question" in drawn


def test_the_plot_is_self_contained_and_names_what_it_drew(tmp_path):
    """It has to open on a machine with no network and no packages."""

    where = plot([{"label": "tried", "server": {"kv_and_run_bytes": 2**30},
                   "rows": [{"expected": ["a"], "shown": ["a"], "seconds": 5.0,
                             "processed_tokens": 100, "completion_tokens": 20}]}],
                 tmp_path / "f.html")
    said = pathlib.Path(where).read_text()
    assert "<svg" in said and "tried" in said
    assert "http://" not in said and "https://" not in said     # nothing to fetch
    assert "<script" not in said


def test_busy_counts_the_slots_that_are_working(slots):

    assert busy(slots([{"is_processing": True}, {"is_processing": False},
                       {"is_processing": True}])) == 2
    assert busy(slots([{"is_processing": False}, {"is_processing": False}])) == 0


def test_a_server_that_will_not_say_is_not_treated_as_idle(slots):
    """Unknown is not idle. Guessing idle is how the guard would fail open."""

    assert busy("http://127.0.0.1:9") == -1          # nothing listening
    assert busy(slots({"not": "a list"})) == -1


def test_a_busy_server_is_refused_and_anyway_overrides(capsys, slots):
    """A timing taken while another run has the same GPU is not a timing.

    This happened: several sweeps were left running in the background against one server,
    and every wall clock measured during the overlap was two runs sharing a machine.
    """


    url = slots([{"is_processing": True}])
    assert _idle(url, Namespace(anyway=False)) is False
    said = capsys.readouterr().err
    assert "already working on 1 request" in said
    assert "--anyway" in said                         # and how to proceed on purpose

    assert _idle(url, Namespace(anyway=True)) is True
    assert _idle(slots([{"is_processing": False}]), Namespace(anyway=False)) is True

    # a server that will not say lets the run proceed, but says so rather than staying quiet
    assert _idle("http://127.0.0.1:9", Namespace(anyway=False)) is True
    assert "would not say whether it is busy" in capsys.readouterr().err


def test_a_short_run_still_asks_about_everything():
    """A shorter benchmark that has stopped asking about places is not a shorter benchmark,
    it is a different one. The first n are all of one kind because the set is written in
    groups; an even stride over a set that is two-thirds people returns two-thirds people."""

    kind = {n["id"]: n["kind"] for n in graph()["nodes"]}
    whole = {kind[e] for q in QUESTIONS for e in q["expect"]}
    assert len(whole) >= 6, "the full set should cover every kind the page draws"

    for n in (SHORT, 8, 10, 14, 24):
        short = sample(QUESTIONS, n)
        assert len(short) == n
        covered = {kind[e] for q in short for e in q["expect"]}
        assert covered == whole, f"sample({n}) dropped {whole - covered}"
        assert any(not q["expect"] for q in short), \
            f"sample({n}) asks nothing whose right answer is nobody"

    # the naive versions this replaced, shown failing
    first = QUESTIONS[:8]
    assert {kind[e] for q in first for e in q["expect"]} != whole
    stride = [QUESTIONS[int(i * len(QUESTIONS) / 8)] for i in range(8)]
    assert {kind[e] for q in stride for e in q["expect"]} != whole


def test_a_short_run_is_the_same_short_run_twice():
    """Two runs of a short set have to be comparable with each other, or the shortening has
    bought speed by giving up the only thing a benchmark is for."""

    assert sample(QUESTIONS, 9) == sample(QUESTIONS, 9)
    assert [q["q"] for q in sample(QUESTIONS, len(QUESTIONS) + 1)] == [q["q"] for q in QUESTIONS]
    assert sample(QUESTIONS, 0) == [dict(q) for q in QUESTIONS]


def test_drafts_counts_the_client_it_is_measuring():
    """`measure` wraps the client it is given and hands *that* to the asking. An asking that
    closes over a client of its own is never counted: every token and call comes back zero
    while the wall clock says otherwise, and the table reads as though nothing happened.
    That shipped once."""

    seen = {}

    class Reply:
        content = "an answer"
        raw: ClassVar[dict] = {"usage": {"prompt_tokens": 100, "completion_tokens": 20},
                               "timings": {"prompt_n": 90, "cache_n": 10, "draft_n": 8,
                                           "draft_n_accepted": 5}}
        tool_calls = None

    class Model:
        def chat(self, messages, **kw):
            return Reply()

    def fake_ask(graph, **kw):
        def ask(question, client):
            seen["client"] = client
            client.chat([{"role": "user", "content": question}])
            return type("A", (), {"content": "an answer", "show": [], "ids": [],
                                  "read": [], "found": [], "path": [], "why": ""})()
        return ask

    rows = bench.measure(fake_ask(None), [{"q": "who?", "expect": ["n1"]}],
                         label="tried", client=Model())
    assert type(seen["client"]).__name__ == "Counting", \
        "the asking must be handed the counted client"
    assert rows[0].calls == 1
    assert rows[0].prompt_tokens == 100 and rows[0].completion_tokens == 20
    assert rows[0].draft_tokens == 8 and rows[0].draft_taken == 5


def test_what_a_server_holds_is_reported_even_when_the_derived_number_is_not(capsys, store):
    """`resident - weights` assumes every weight is resident. llama.cpp mmaps them, so a
    page is resident only once touched, and an MoE using ten experts of five hundred never
    touches most. Flash-Next sat at 70G resident against 87G on disk: the subtraction goes
    negative, clamps to zero, and prints as a dash that reads as "not measured" rather than
    "not meaningful"."""
    row = iris("who?")
    save(store, [row], server={"context": 32768, "slots": 2,
                             "resident_bytes": 70 * 2**30, "mmapped": True})
    save(store, [row], server={"context": 32768, "slots": 2,
                             "resident_bytes": 12 * 2**30,
                             "kv_and_run_bytes": 3 * 2**30,
                             "bytes_per_1k_context": 30 * 2**20})
    table(runs(store))
    said = capsys.readouterr().out
    assert "70.00G" in said, "what it actually holds is always reported"
    assert "mmap" in said, "and why the derived number is missing, rather than a bare dash"
    assert "3.00G" in said and "30.0M" in said, "a fully resident model still reports both"


def test_the_footprint_does_not_invent_a_negative_cost(monkeypatch):
    """Clamping to zero produced a dash; the honest answer is that the subtraction does not
    apply, and that has to be distinguishable from never having looked."""

    def props(url, **kw):
        return {"model_path": "/models/thing-00001-of-00003.gguf", "total_slots": 2,
                "default_generation_settings": {"n_ctx": 32768}}

    monkeypatch.setattr(bench, "request_json", props, raising=False)

    # mmapped: less resident than the weights on disk
    out = {"resident_bytes": 70 * 2**30, "weights_bytes": 87 * 2**30}
    beyond = out["resident_bytes"] - out["weights_bytes"]
    assert beyond < 0

    # what the code must do with that: no kv_and_run, but say why
    held = {}
    if beyond > 0:
        held["kv_and_run_bytes"] = beyond
    else:
        held["mmapped"] = True
    assert "kv_and_run_bytes" not in held and held["mmapped"] is True


def test_a_short_run_keeps_the_difficulty_and_not_only_the_variety():
    """Every kind still asked about is half of it. The other half is that the questions are
    as hard: a short run made only of one-answer questions would score higher for a reason
    that has nothing to do with the model."""

    whole = [q for q in QUESTIONS if q["expect"]]
    short = [q for q in sample(QUESTIONS, SHORT) if q["expect"]]

    def mean(qs):
        return sum(len(q["expect"]) for q in qs) / len(qs)

    assert abs(mean(short) - mean(whole)) < 0.35, "the short run must be about as hard"
    assert any(len(q["expect"]) == 1 for q in short), "questions with one right answer"
    assert any(len(q["expect"]) > 2 for q in short), "and questions with several"
    assert len(short) < len(whole)


def test_how_many_prefers_an_explicit_count():


    assert _how_many(Namespace(sample=0, short=True)) == SHORT
    assert _how_many(Namespace(sample=12, short=True)) == 12, "--sample is the explicit one"
    assert _how_many(Namespace(sample=0, short=False)) == 0, "and neither means all of them"


def test_runs_can_be_written_out_so_they_are_not_on_one_disk(tmp_path, store):
    """The store lives under ~/.poolhouse and nothing backs it up. A day of measuring sits on
    one machine, and a comparison a week from now has nothing to compare against."""


    row = a_row("who?", expected=["person:iris", "person:otto"], shown=["person:iris"])
    row.draft_tokens, row.draft_taken = 54, 41
    save(store, [row], server={"context": 32768, "slots": 4, "model": "thing.gguf",
                             "resident_bytes": 12 * 2**30,
                             "graph": invented_digest(),
                             "sampling": {"temperature": 0.0}})

    where = export(runs(store), tmp_path / "out.json")
    got = json.loads(pathlib.Path(where).read_text())
    assert len(got) == 1
    one = got[0]
    assert one["label"] == "tried" and one["questions"] == 1
    assert one["recall"] == 0.5 and one["precision"] == 1.0
    assert one["f1"] == pytest.approx(2 / 3, abs=1e-3)
    assert one["draft_offered"] == 54 and one["draft_kept"] == 41
    assert one["context"] == 32768 and one["slots"] == 4
    assert one["sampling"] == {"temperature": 0.0}
    # the point is that it opens without this package, so nothing exotic may be in it
    assert json.dumps(got)


def test_an_export_skips_runs_with_nothing_to_score(tmp_path, store):

    save(store, [Row(label="chatter", question="hi", expected=[], shown=[])])
    assert json.loads(pathlib.Path(export(runs(store), tmp_path / "o.json")).read_text()) == []


def test_only_runs_over_the_invented_community_are_exported(tmp_path, capsys, store):
    """`run --graph` takes any graph, so a run may have been asked of a real community, and
    this file is meant for a public repository. Omitting the questions and entry ids is what
    the current field list happens to do; refusing a run that was not over the invented
    community is what stops the next field added from leaking."""

    row = iris("who?")
    save(store, [row], server={"graph": invented_digest(), "model": "thing.gguf"})
    save(store, [row], server={"graph": "some-other-graph", "model": "thing.gguf"})
    save(store, [row], server={"model": "thing.gguf"})          # from before the marker

    got = json.loads(pathlib.Path(export(runs(store), tmp_path / "o.json")).read_text())
    assert len(got) == 1, "only the one whose graph is known to be the invented one"
    said = capsys.readouterr().err
    assert "2 run(s) left out" in said
    assert "not into a repository" in said

    everything = json.loads(
        pathlib.Path(export(runs(store), tmp_path / "all.json", anyway=True)).read_text())
    assert len(everything) == 3, "--anyway is for a store that never left the machine"


def test_an_export_carries_no_question_and_no_entry(tmp_path, store):
    """Whatever else changes, the words a community said must not be in here."""

    row = a_row("who surveys land in Calderwick?", expected=["person:iris"],
                shown=["person:iris", "org:brayfield"])
    save(store, [row], server={"graph": invented_digest()})

    text = pathlib.Path(export(runs(store), tmp_path / "o.json")).read_text()
    assert "Calderwick" not in text and "surveys" not in text
    assert "person:iris" not in text and "org:brayfield" not in text
    assert "recall" in text, "the totals are the point, and they are there"


def test_a_mmapped_model_still_measures():
    """An mmapped model has no kv_and_run_bytes -- the weights are not all resident, so the
    subtraction says nothing. Reading it anyway raised at the *end* of a run, after every
    question had been answered, and threw away fourteen minutes of GPU for a summary line."""

    got = bench.beyond_weights({"resident_bytes": 4 * 2**30, "weights_bytes": 60 * 2**30,
                                "context": 65536, "slots": 2})
    assert got["mmapped"] is True
    assert "bytes_per_1k_context" not in got
    assert got["resident_bytes"] == 4 * 2**30, "what it holds is still reported"

    fully = bench.beyond_weights({"resident_bytes": 70 * 2**30, "weights_bytes": 60 * 2**30,
                                  "context": 32768, "slots": 2})
    assert fully["kv_and_run_bytes"] == 10 * 2**30
    assert fully["bytes_per_1k_context"] > 0 and "mmapped" not in fully


# -- never lose a run -----------------------------------------------------------------------

def test_plain_makes_a_record_the_store_can_keep_without_dropping_anything():


    @dataclass
    class Held:
        slots: int
        where: pathlib.Path

    record = {"server": {"per_turn": {(0, 1): 2.0, 3: "x"}, "held": Held(2, pathlib.Path("/m"))},
              "rows": ({"shown": {"b", "a"}},), "n": None, "ok": True}
    plain = _plain(record)
    assert plain == {"server": {"per_turn": {"(0, 1)": 2.0, "3": "x"},
                                "held": {"slots": 2, "where": "/m"}},
                     "rows": [{"shown": ["a", "b"]}], "n": None, "ok": True}
    assert json.loads(json.dumps(plain)) == plain     # no default= needed any more


def test_a_run_with_a_field_the_store_could_not_take_is_kept_whole(store):
    """The twelve runs that were kept as nothing. Whatever is in the record, it is made
    plain before the store sees it, and read back before `save` returns."""
    row = iris("who welds?")
    key = save(store, [row], server={"context": 32768, "slots": 2,
                                   "concurrency": {"per_turn": {(0, 1): 2.0}},
                                   "where": pathlib.Path("/models/thing.gguf")})
    back = runs(store)
    assert [r["key"] for r in back] == [key]
    assert back[0]["server"]["concurrency"] == {"per_turn": {"(0, 1)": 2.0}}
    assert back[0]["server"]["where"] == "/models/thing.gguf"
    assert back[0]["rows"][0]["question"] == "who welds?"


def test_save_refuses_to_return_a_run_that_did_not_come_back(monkeypatch, store):
    """The store took twelve runs and gave back nothing for each. What `save` returns is a
    key that `runs` reads, or it is an error."""

    row = iris("who welds?")

    monkeypatch.setattr(bench, "runs", lambda where, label="": [])
    with pytest.raises(bench.RunNotKept, match="did not come back"):
        bench.save(store, [row])

    honest = runs

    def changed(where, label=""):
        return [{**r, "rows": []} for r in honest(where, label)]

    monkeypatch.setattr(bench, "runs", changed)
    with pytest.raises(bench.RunNotKept, match="changed: rows differ"):
        bench.save(store, [row])


@pytest.mark.slow


def test_a_served_sweep_with_a_store_keeps_every_way_and_reads_each_back(
        tmp_path, monkeypatch, capsys, bench_files, store):
    """The shape that was lost: `sweep --serve` with `--also terse --also card`, a store
    for the finder, a smoke run. Every run comes back from the store whole, and the
    summary the smoke prints is read from the store, not from memory."""


    monkeypatch.setattr(bench, "footprint", lambda url: {"base_url": url, "context": 32768,
                                                          "slots": 1, "model": "tiny.gguf"})
    offline_serving(monkeypatch, fake_serve)
    preflight_ok(monkeypatch)
    graph = bench_files.graph()
    asked = bench_files.questions("who works on compilers?", "who else?", "and?")
    kept = store

    assert bench.main(["sweep", "--serve", "tiny.gguf", "--plain-only", "--also", "terse",
                       "--also", "card", "--smoke", "--kept", str(kept), "--graph", str(graph),
                       "--questions", str(asked), "--store", str(tiny_store(tmp_path)),
                       "--serve-port", "1"]) == 0
    said = capsys.readouterr().out
    back = {r["label"]: r for r in runs(kept)}
    assert sorted(back) == ["tiny-plain", "tiny-plain-card", "tiny-plain-terse"]
    for one in back.values():
        assert len(one["rows"]) == 2, "a smoke run, read back with both its questions"
        assert one["server"]["finder"] == "words"
        assert one["server"]["sampling"]
    summary = [ln for ln in said.split("\n---", 1)[1].splitlines() if ln.startswith("tiny-plain")]
    assert len(summary) == 3, said


def test_a_smoke_run_whose_run_does_not_come_back_raises(monkeypatch, bench_files, store):

    bench_files.client()
    graph = bench_files.graph()
    asked = bench_files.questions("who?")
    honest, calls = runs, []

    def then_nothing(where, label=""):
        calls.append(1)
        return honest(where, label) if len(calls) == 1 else []     # save's read-back, then none

    monkeypatch.setattr(bench, "runs", then_nothing)
    with pytest.raises(bench.RunNotKept, match="did not come back"):
        bench.main(["run", "tried", "--smoke", "--kept", str(store),
                    "--graph", str(graph), "--questions", str(asked), "--client", "fake:client",
                    "--store", ""])


def test_empty_runs_are_skipped_named_and_forgotten(capsys, store):

    save(store, [iris("who?")])
    with GraphStore(store) as held:
        held.put_doc("bench:hollow:20260901T174747", {})
        held.put_doc("bench:hollow:20260901T180039", {})

    assert [r["label"] for r in runs(store)] == ["tried"], "an empty doc is not a run"
    assert empties(store) == ["bench:hollow:20260901T174747", "bench:hollow:20260901T180039"]


    assert bench._main(["show", "--kept", str(store)]) == 0
    assert "2 empty run(s) skipped -- python -m poolhouse.bench forget --empty removes them" \
        in capsys.readouterr().out

    assert bench._main(["forget", "--empty", "--kept", str(store)]) == 0
    assert "2 empty run(s) removed" in capsys.readouterr().out
    assert empties(store) == [] and len(runs(store)) == 1
    assert forget(store, empty=True) == []


def test_forgetting_a_label_deletes_its_runs_at_once(capsys, store):

    save(store, [iris("who?")])
    save(store, [Row(label="other", question="hi")])

    assert bench._main(["forget", "tried", "--kept", str(store)]) == 0
    assert "1 run(s) labelled 'tried' removed" in capsys.readouterr().out
    assert [r["label"] for r in runs(store)] == ["other"]

    assert bench._main(["forget", "--kept", str(store)]) == 2, "say what to forget"
