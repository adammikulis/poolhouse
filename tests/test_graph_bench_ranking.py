"""What kept runs add up to: the ranking, the draft speedup, the hosts and the bands.

Every fixture here is invented. Nothing reads a real store, a real graph, or a real server.
"""
from __future__ import annotations

import json
import pathlib
import socket
from dataclasses import asdict

import pytest
from conftest import scored_rows

import poolhouse.bench as bench
from poolhouse.bench import (
    SHORT,
    asked_as,
    band,
    bands,
    baseline,
    by_serving,
    choices,
    composed,
    derived,
    drafted,
    export,
    half_band,
    held_up,
    invented_digest,
    keep,
    missed,
    pareto,
    plot,
    ranking,
    rates,
    runs,
    save,
    separated,
    served_as,
    serving_of,
    speedup,
    table,
)
from poolhouse.bench.ops import Refused, _shipped, _stripped, newest
from poolhouse.home import machine_id
from tests.kit.bench import (
    iris,
)

pytestmark = pytest.mark.usefixtures("bench_context_named")


# -- the ranking composes accuracy and cost --------------------------------------------------
#
# Adam, 2026-09-01: "how can we properly rank flash-next if we haven't figured out the draft
# head?" A head cannot change an answer, only the clock, so a model's accuracy is its largest
# run and its cost is the fastest run that held that accuracy -- a short drafted run, on a
# fork, included -- rather than both from one run.

def _kept_run(store, label, *, questions, hits, seconds, **server):
    """A run of ``questions`` over the invented community, ``hits`` of them answered in
    full, taking ``seconds`` altogether, with ``server`` as its server record."""

    rows = scored_rows(label, questions=questions, hits=hits, seconds=seconds)
    return save(store, rows, server={"graph": invented_digest(), "binary": "", **server})


def test_a_models_cost_comes_from_its_fastest_run_that_held_its_accuracy(store):
    """A 34-question undrafted run on mainline says how well flash answers; a 20-question
    drafted run on a fork, F1 held, says what it costs -- per question, so the two compare."""

    _kept_run(store, "flash-plain", model="flash.gguf", questions=34, hits=20, seconds=500.0,
              binary="/builds/current/llama-server", resident_bytes=8 * 2**30,
              kv_and_run_bytes=3 * 2**30, load_s=30.0)
    _kept_run(store, "draft:mtp-tiny@n4", model="flash.gguf", questions=20, hits=12,
              seconds=200.0, binary="/builds/brayfork/llama-server", build="brayfork",
              resident_bytes=9 * 2**30,
              kv_and_run_bytes=4 * 2**30, load_s=40.0)
    said = ranking(runs(store))
    row = next(ln for ln in said.splitlines() if ln.startswith("| `flash.gguf`"))
    assert "| 59% |" in row, "accuracy is the 34-question run's (20 of 34), not the drafted 60%"
    assert "| 34 |" in row and "| 10.0 |" in row, "cost is the drafted run's, per question"
    assert "| 40s | 9.0G | 4.0G |" in row, "load, resident and kv+run from the same run"
    assert row.endswith("| `draft:mtp-tiny@n4` on brayfork (20 q) |")
    assert "rejected" not in said
    assert "| s/question |" in said and "| cost from |" in said
    assert said.startswith("# Which model answers best\n")
    assert "Accuracy is each model's largest run" in said and "Cost is the model's" in said


def test_a_drafted_run_whose_f1_fell_is_rejected_and_named(store):
    """A fall these questions really did measure -- 59% against 10%, the two 95% intervals
    nowhere near each other -- and the cost stays with the accuracy run."""

    _kept_run(store, "flash-plain", model="flash.gguf", questions=34, hits=20, seconds=500.0)
    _kept_run(store, "draft:mtp-tiny@n8", model="flash.gguf", questions=20, hits=2,
              seconds=120.0)
    said = ranking(runs(store))
    row = next(ln for ln in said.splitlines() if ln.startswith("| `flash.gguf`"))
    assert "| 14.7 |" in row and row.endswith("| its own run |"), \
        "the fast run did not hold the accuracy, so the cost is the accuracy run's own"
    assert "- `flash.gguf` rejected: `draft:mtp-tiny@n8` F1 -49 pts (20 q, 6.0 s/question)" \
        in said
    # widening --noise does not rescue it: the questions separated the two, and a fixed
    # number of points cannot un-measure that. --noise decides only where there is no
    # interval to read -- a run of one question.
    wider = ranking(runs(store), noise=0.40)
    assert "rejected" in wider and "| 14.7 |" in wider


def test_a_model_with_one_run_uses_it_and_says_so(store):

    _kept_run(store, "only", model="one.gguf", questions=20, hits=10, seconds=100.0,
              binary="/builds/current/llama-server", build="thornfell")
    said = ranking(runs(store))
    row = next(ln for ln in said.splitlines() if ln.startswith("| `one.gguf`"))
    assert "| 50% |" in row and "| 5.0 |" in row
    assert row.endswith("| its own run on thornfell |"), \
        "the build name `poolhouse-serve up --build` takes, not the binary's path"


def test_a_smoke_run_never_supplies_cost_and_the_footnote_counts_it(store):

    _kept_run(store, "flash-plain", model="flash.gguf", questions=34, hits=20, seconds=500.0)
    _kept_run(store, "draft:mtp-tiny@n4", model="flash.gguf", questions=2, hits=2, seconds=2.0)
    said = ranking(runs(store))
    row = next(ln for ln in said.splitlines() if ln.startswith("| `flash.gguf`"))
    assert "| 14.7 |" in row and "its own run" in row, "two questions at a second each is not a cost"
    assert f"*1 run(s) not ranked: fewer than {SHORT} questions" in said
    assert "supplies neither accuracy nor cost" in said


def test_accuracy_is_the_largest_run_then_the_best_then_the_newest():

    def run(label, at, hits, seconds):
        rows = [{"expected": ["a"], "shown": ["a"] if n < hits else [], "seconds": seconds / 20}
                for n in range(20)]
        return {"label": label, "at": at, "rows": rows,
                "server": {"model": "m.gguf", "graph": invented_digest()}}

    older, newer = run("older", "2026-08-01T00:00:00", 12, 100.0), \
        run("newer", "2026-09-01T00:00:00", 12, 150.0)
    chosen, too_few = choices([older, newer])
    assert too_few == 0 and len(chosen) == 1
    assert chosen[0].accuracy is newer, "the same size: the newest"
    assert chosen[0].cost is older, "and the older one, at the same F1, was faster"
    assert not chosen[0].own and chosen[0].rejected == []

    # the askings are configurations a person chooses between: the best F1 among the
    # largest runs wins, however old -- the newest was a card run once (2026-09-01)
    better = run("plain", "2026-07-01T00:00:00", 15, 120.0)
    chosen, _ = choices([older, newer, better])
    assert chosen[0].accuracy is better, "the best F1 among the same size, not the newest"


def test_the_composed_frontier_holds_the_composed_point(tmp_path, capsys, store):

    _kept_run(store, "flash-plain", model="flash.gguf", questions=34, hits=20, seconds=500.0)
    _kept_run(store, "draft:mtp-tiny@n4", model="flash.gguf", questions=20, hits=11,
              seconds=200.0)
    kept = runs(store)
    points = composed(kept)
    assert len(points) == 1 and points[0]["composed"] and points[0]["from"] == "draft:mtp-tiny@n4"
    got = points[0]["derived"]
    assert got["questions"] == 34 and got["seconds"] == pytest.approx(340.0), \
        "the drafted run's 10 s/question over the accuracy run's 34 questions"
    assert got["right"] == pytest.approx(20 / 34)
    # 59% at 340 s: the undrafted run is as accurate and slower, so it falls off; the
    # drafted run at 55% is cheaper and worse, so both it and the composed point stay
    on = pareto(kept + points, cost="seconds")
    assert any(o.get("composed") for o in on)
    assert not any(o.get("label") == "flash-plain" for o in on), "dominated by its own model"

    rates(kept)
    said = capsys.readouterr().out
    assert any(ln.startswith("flash.gguf") and "*=" in ln for ln in said.splitlines()), \
        "the composed point, marked as composed and on the frontier"
    assert "= a model composed" in said

    drawn = pathlib.Path(plot(kept, tmp_path / "f.html")).read_text()
    assert 'class="composed' in drawn and "cost from draft:mtp-tiny@n4" in drawn


def test_an_export_carries_the_binary_and_the_timeouts(tmp_path, store):

    _kept_run(store, "only", model="one.gguf", questions=20, hits=10, seconds=100.0,
              binary="/builds/fork/llama-server")
    got = json.loads(pathlib.Path(export(runs(store), tmp_path / "o.json")).read_text())
    assert got[0]["binary"] == "/builds/fork/llama-server" and got[0]["timed_out"] == 0


# -- what a draft head was worth, as a number ----------------------------------------------

def _measured(label, *, scored=(20, 12, 200.0), drafted=(0, 0), at="2026-09-01T12:00:00",
              **server):
    """A kept run as `runs` hands it back, built by hand so ``at`` is chosen and not the
    clock's: ``scored`` is (questions, hits answered in full, seconds altogether) and
    ``drafted`` (guessed, taken)."""

    questions, hits, seconds = scored
    rows = [asdict(r) for r in scored_rows(label, questions=questions, hits=hits,
                                           seconds=seconds, draft=drafted)]
    server = {"model": "flash.gguf", "build": "current", "context": 32768, "slots": 1,
              **server}
    return {"key": f"bench:{label}:{at}", "at": at, "label": label, "server": server,
            "rows": rows}


def test_speedup_is_the_newest_same_model_same_build_same_size_undrafted_run_over_this_one():
    """A drafted run at 7.04 s/question against its baseline's 10.0 is 1.42x -- against
    the *newest* undrafted run of the same model, build and size, and none other."""

    older = _measured("draft:none", scored=(20, 12, 300.0), at="2026-09-01T10:00:00")
    newest = _measured("draft:none", at="2026-09-01T11:00:00")
    fork = _measured("draft:none", scored=(20, 12, 100.0), build="brayfork")
    larger = _measured("flash-plain", scored=(34, 20, 170.0))
    other = _measured("draft:none", scored=(20, 12, 50.0), model="tiny.gguf")
    drafted = _measured("draft:mtp-flash@n4", scored=(20, 12, 140.8), drafted=(100, 76),
                        draft_model="mtp-flash.gguf")
    kept = [older, fork, larger, other, drafted, newest]
    assert baseline(drafted, kept) is newest
    assert speedup(drafted, kept) == pytest.approx(200.0 / 140.8)
    assert f"{speedup(drafted, kept):.2f}x" == "1.42x"
    # an undrafted run is its own baseline, which is no baseline at all
    assert speedup(newest, kept) is None and baseline(newest, kept) is None
    # a fork's baseline says nothing about mainline's head, nor a larger run about a smaller
    assert speedup(drafted, [fork, larger, other, drafted]) is None
    # the same model on no named build pairs with a baseline on no named build
    bare = _measured("draft:mtp-flash@n4", scored=(20, 12, 100.0), build="",
                     draft_model="mtp-flash.gguf")
    assert speedup(bare, [newest, bare]) is None
    assert speedup(bare, [_measured("draft:none", build=""), bare]) == pytest.approx(2.0)
    # ...and a run at another cache, budget or asking is another measurement, whatever the
    # label's suffixes said: a speedup read across one is the head's and the change's
    quantised = _measured("draft:mtp-flash@n4", scored=(20, 12, 100.0), cache_type="q8_0",
                          draft_model="mtp-flash.gguf")
    assert speedup(quantised, [newest, quantised]) is None
    asked = {**_measured("draft:mtp-flash@n4", scored=(20, 12, 100.0),
                         draft_model="mtp-flash.gguf"),
             "asking": {"tight": True, "batch": True}}
    assert speedup(asked, [newest, asked]) is None
    # a run that took no time has nothing to divide by
    still = _measured("draft:mtp-flash@n4", scored=(20, 12, 0.0), draft_model="mtp-flash.gguf")
    assert speedup(still, [newest, still]) is None


def test_the_table_prints_speed_after_draft_and_leaves_it_blank_without_a_baseline(capsys, store):

    _kept_run(store, "draft:none", model="flash.gguf", questions=20, hits=12, seconds=200.0,
              build="current")
    _kept_run(store, "draft:mtp-flash@n4", model="flash.gguf", questions=20, hits=12,
              seconds=140.8, build="current", draft_model="mtp-flash.gguf")
    _kept_run(store, "draft:mtp-flash@n8", model="flash.gguf", questions=20, hits=12,
              seconds=100.0, build="brayfork", draft_model="mtp-flash.gguf")
    table(runs(store))
    said = capsys.readouterr().out
    head = said.splitlines()[0].split()
    assert head.index("speed") == head.index("draft") + 1
    lines = {ln.split()[0]: ln for ln in said.splitlines() if ln.startswith("draft:")}
    assert "1.42x" in lines["draft:mtp-flash@n4"]
    assert not any(w.endswith("x") for w in lines["draft:none"].split()), "no head, no speed"
    assert not any(w.endswith("x") for w in lines["draft:mtp-flash@n8"].split()), \
        "the fork's run has no baseline on the fork"
    assert invented_digest()  # the runs above are over the invented community


def test_the_detail_says_the_speedup_on_the_run_line(capsys, store):

    _kept_run(store, "draft:none", model="flash.gguf", questions=20, hits=12, seconds=200.0)
    _kept_run(store, "draft:mtp-flash@n4", model="flash.gguf", questions=20, hits=12,
              seconds=140.8, draft_model="mtp-flash.gguf")
    assert bench._main(["show", "--detail", "draft:mtp-flash@n4", "--kept", str(store)]) == 0
    said = capsys.readouterr().out
    line = next(ln for ln in said.splitlines() if ln.startswith("draft:mtp-flash@n4"))
    assert line.endswith("speedup 1.42x over draft:none (draft:none)")
    assert "draft:none  (" not in said, "only the label asked for is detailed"
    # and --detail with no label details every run, the baseline saying nothing of speed
    assert bench._main(["show", "--detail", "--kept", str(store)]) == 0
    said = capsys.readouterr().out
    base = next(ln for ln in said.splitlines() if ln.startswith("draft:none"))
    assert "speedup" not in base and "speedup 1.42x" in said


def test_the_drafts_summary_is_sorted_by_speedup_and_recommends_the_fastest_that_held():
    """Three heads: the fastest lost fifty points of F1 -- a fall these twenty questions
    really did separate -- so it is on the table and not in the recommendation; the next
    fastest was not separated from its baseline and is what to serve.

    Every F1 carries the interval its own questions leave it: 55% ±22 against a baseline's
    60% ±22 is not a five-point regression, it is twenty questions.
    """

    base = _measured("draft:none", at="2026-09-01T11:00:00")
    slow = _measured("draft:mtp-a@n4", scored=(20, 12, 140.0), drafted=(100, 70),
                     draft_model="mtp-a.gguf")
    fell = _measured("draft:mtp-a@n8", scored=(20, 2, 100.0), drafted=(100, 90),
                     draft_model="mtp-a.gguf")
    held = _measured("draft:mtp-b@n4", scored=(20, 11, 125.0), drafted=(100, 80),
                     draft_model="mtp-b.gguf")
    said = drafted([base, slow, fell, held])
    lines = said.splitlines()
    assert lines[0].split() == ["draft", "accept", "s/q", "speed", "F1", "dF1", "against"]
    rows = [ln for ln in lines if ln.startswith("draft:")]
    assert [ln.split()[0] for ln in rows] == ["draft:mtp-a@n8", "draft:mtp-b@n4",
                                              "draft:mtp-a@n4"], "fastest first"
    assert rows[0].split()[1:] == ["90%", "5.0", "2.00x", "10%", "±12", "-50", "draft:none"]
    assert rows[1].split()[1:] == ["80%", "6.2", "1.60x", "55%", "±22", "-5", "draft:none"]
    assert rows[2].split()[1:] == ["70%", "7.0", "1.43x", "60%", "±22", "+0", "draft:none"]
    assert lines[-1] == ("serve draft:mtp-b@n4: fastest whose F1 held -- not separated "
                         "from its baseline's, 1.60x"), \
        "said so, rather than called a regression -- and still starting `whose F1 held`, "\
        "which is what report.recommended_head reads this line back with"
    # the baseline may be an older run already kept, found among everything
    assert drafted([held], among=[base, held]).splitlines()[-1].startswith("serve draft:mtp-b@n4")
    # no baseline: every row says so, and there is nothing to recommend against
    alone = drafted([slow, held])
    assert all(ln.endswith("no baseline") for ln in alone.splitlines() if ln.startswith("draft:"))
    assert alone.splitlines()[-1].startswith("no baseline to recommend against")
    # every head fell: serve none, and the reason is separation and not a fixed line
    ended = drafted([base, fell]).splitlines()[-1]
    assert ended.startswith("serve no head") and "fell clear of its baseline's" in ended
    assert drafted([base]) == "no drafted run to summarise"


def test_the_ranking_and_the_export_carry_the_speedup(tmp_path, store):
    """The cost row names the drafted run, its size, and what the head was worth."""

    _kept_run(store, "flash-plain", model="flash.gguf", questions=34, hits=20, seconds=500.0,
              binary="/builds/current/llama-server")
    _kept_run(store, "draft:none", model="flash.gguf", questions=20, hits=12, seconds=300.0,
              binary="/builds/unsloth/llama-server", build="unsloth")
    _kept_run(store, "draft:mtp-flash@n4", model="flash.gguf", questions=20, hits=12,
              seconds=200.0, binary="/builds/unsloth/llama-server", build="unsloth",
              draft_model="mtp-flash.gguf")
    said = ranking(runs(store))
    row = next(ln for ln in said.splitlines() if ln.startswith("| `flash.gguf`"))
    assert row.endswith("| `draft:mtp-flash@n4` on unsloth (20 q, 1.50x) |")
    got = {r["label"]: r for r in
           json.loads(pathlib.Path(export(runs(store), tmp_path / "o.json")).read_text())}
    assert got["draft:mtp-flash@n4"]["speedup"] == 1.5
    assert got["draft:none"]["speedup"] is None and got["flash-plain"]["speedup"] is None


# -- every run says which machine and which code measured it -------------------------------------

def test_every_run_carries_the_host_and_the_commit(monkeypatch, store):
    """Stamped by `save`, kept as given when a record arrives with them -- a run gathered
    from a member names the member, not the machine that gathered it."""


    monkeypatch.setattr(keep, "_commit", lambda root=None: "0f1e2d3 (dirty)")
    save(store, [iris("who?")],
         server={"context": 32768})
    save(store, [iris("who?", shown=False)],
         server={"host": "lantern", "commit": "abc1234"})
    mine, theirs = runs(store)
    assert mine["server"]["host"] == socket.gethostname()
    assert mine["server"]["machine"] == machine_id()
    assert mine["server"]["commit"] == "0f1e2d3 (dirty)" and mine["server"]["context"] == 32768
    assert theirs["server"] == {"host": "lantern", "commit": "abc1234"}


def test_a_cost_run_from_another_machine_of_the_same_name_is_never_taken(store):

    _kept_run(store, "flash-plain", model="flash.gguf", questions=34, hits=20, seconds=500.0,
              host="Mac", machine="aaaa1111")
    _kept_run(store, "draft:mtp-tiny@n4", model="flash.gguf", questions=20, hits=12,
              seconds=200.0, host="Mac", machine="bbbb2222")
    chosen, _ = choices(runs(store))
    assert chosen[0].own
    assert [r["label"] for r in chosen[0].elsewhere] == ["draft:mtp-tiny@n4"]

    _kept_run(store, "draft:mtp-tiny@n8", model="flash.gguf", questions=20, hits=12,
              seconds=200.0, host="Mac", machine="aaaa1111")
    chosen, _ = choices(runs(store))
    assert chosen[0].cost["label"] == "draft:mtp-tiny@n8"


def test_the_table_names_the_host_only_when_more_than_one_measured(capsys, store):
    _kept_run(store, "flash-plain", model="flash.gguf", questions=20, hits=10, seconds=100.0,
              host="quill-box")
    _kept_run(store, "flash-terse", model="flash.gguf", questions=20, hits=10, seconds=90.0,
              host="quill-box")
    table(runs(store))
    said = capsys.readouterr().out
    assert "host" not in said.splitlines()[0], "one machine: no column"
    _kept_run(store, "flash-plain", model="flash.gguf", questions=20, hits=10, seconds=80.0,
              host="lantern")
    table(runs(store))
    lines = capsys.readouterr().out.splitlines()
    assert lines[0].split()[:2] == ["run", "host"]
    # `runs` is by key, so the second flash-plain sits between the two quill-box runs
    assert [ln.split()[1] for ln in lines[2:]] == ["quill-box", "lantern", "quill-box"]


def test_a_cost_run_from_another_host_is_never_taken_and_is_named(tmp_path, capsys, store):
    """A different machine is a different clock: however well its F1 held, a run from
    another host supplies no cost, and the ranking says so rather than skipping it."""

    _kept_run(store, "flash-plain", model="flash.gguf", questions=34, hits=20, seconds=500.0,
              host="quill-box")
    _kept_run(store, "draft:mtp-tiny@n4", model="flash.gguf", questions=20, hits=12,
              seconds=200.0, host="lantern")
    kept = runs(store)
    chosen, _ = choices(kept)
    assert chosen[0].own and chosen[0].rejected == []
    assert [r["label"] for r in chosen[0].elsewhere] == ["draft:mtp-tiny@n4"]
    said = ranking(kept)
    row = next(ln for ln in said.splitlines() if ln.startswith("| `flash.gguf`"))
    assert "| 14.7 |" in row and "| quill-box |" in row and row.endswith("| its own run |")
    assert "| host |" in said
    assert ("- `flash.gguf` rejected: other host -- `draft:mtp-tiny@n4` on lantern "
            "(20 q, 10.0 s/question)") in said
    assert composed(kept)[0]["server"] == {"host": "quill-box"}

    rates(kept)
    out = capsys.readouterr().out
    # `_shown` keeps the end of a label, which is where the host now is
    assert any(ln.startswith("…h-plain@quill-box") for ln in out.splitlines()), out
    assert any(ln.startswith("…p-tiny@n4@lantern") for ln in out.splitlines())
    assert any(ln.startswith("…sh.gguf@quill-box =") for ln in out.splitlines()), \
        "the composed point carries its accuracy run's host"
    drawn = pathlib.Path(plot(kept, tmp_path / "f.html")).read_text()
    assert "host: lantern" in drawn and "@quill-box" in drawn

    # the same run on the same host is taken as before
    _kept_run(store, "draft:mtp-tiny@n8", model="flash.gguf", questions=20, hits=12,
              seconds=200.0, host="quill-box")
    again = ranking(runs(store))
    row = next(ln for ln in again.splitlines() if ln.startswith("| `flash.gguf`"))
    assert "| 10.0 |" in row and "`draft:mtp-tiny@n8`" in row

    # one host: no host column at all
    alone = ranking([kept[0]])
    assert "| host |" not in alone


# -- sweep --fleet ----------------------------------------------------------------------------------

def test_a_fleet_job_line_is_the_sweep_without_what_stays_on_this_machine(tmp_path):

    graph = tmp_path / "g.json"
    graph.write_text('{"nodes": [], "edges": []}')
    argv = ["sweep", "--fleet", "--members", "quill,lantern", "--serve", "a.gguf", "--serve",
            "b.gguf", "--serve-draft", "ha.gguf", "--also", "terse", "--kept", "/k",
            "--no-queue", "--sample", "5", "--graph", str(graph), "--questions="]
    assert _stripped(argv) == (["sweep", "--also", "terse", "--sample", "5"], ["ha.gguf"]), \
        "--kept never rides to a member, and --graph travels as the file's text"
    assert _stripped(["sweep", "--members=quill", "--serve=x.gguf"]) == (["sweep"], [])
    assert _shipped(argv) == {"--graph": '{"nodes": [], "edges": []}'}, \
        "an empty --questions is the default, and ships nothing"
    with pytest.raises(Refused, match="--questions"):
        _shipped(["sweep", "--questions", str(tmp_path / "absent.jsonl")])


def test_a_head_that_held_its_f1_but_runs_slower_than_none_is_not_recommended():
    """gpt-oss's eagle3 head: 65% accepted, F1 unchanged, 0.82x -- the summary recommended
    it (2026-09-02). Serving a head is only worth it when it is faster than no head."""

    base = _measured("draft:none", scored=(20, 12, 120.0), at="2026-09-01T11:00:00")
    slower = _measured("draft:eagle3@n2", scored=(20, 12, 146.0), drafted=(100, 65),
                       draft_model="eagle3.gguf")
    slowest = _measured("draft:eagle3@n4", scored=(20, 12, 160.0), drafted=(100, 46),
                        draft_model="eagle3.gguf")
    last = drafted([base, slower, slowest]).splitlines()[-1]
    assert last.startswith("serve no head: the best that held its F1, draft:eagle3@n2, "
                           "is slower than none at 0.82x"), last
    # one that is faster is still recommended over the slower ones
    quick = _measured("draft:eagle3@n1", scored=(20, 12, 100.0), drafted=(100, 80),
                      draft_model="eagle3.gguf")
    assert drafted([base, slower, quick]).splitlines()[-1].startswith("serve draft:eagle3@n1")


def test_newest_narrows_to_since_and_then_to_the_last_n():

    kept = [{"at": "2026-09-02T10:00:00", "label": "a"}, {"at": "2026-09-02T12:00:00", "label": "b"},
            {"at": "2026-09-02T14:00:00", "label": "c"}]
    assert [r["label"] for r in newest(kept, since="2026-09-02T11")] == ["b", "c"]
    assert [r["label"] for r in newest(kept, last=1)] == ["c"]
    assert [r["label"] for r in newest(kept, since="2026-09-02T11", last=1)] == ["c"]
    assert newest(kept) == kept


# -- what a run was, and what its questions could tell apart -----------------------------------
#
# Two problems from one afternoon of measuring (2026-09-02). The shapes lived in the end of
# a label -- `Qwen3.8-Flash--v2-plain-batch-kv-q8_0-rb0` -- so the micro-batch, the
# speculative p-min, the projector and the asking were invisible in the table. And nothing
# said what was noise: ten questions moved 15% in wall clock and five points of F1 between
# identical runs, and the ranking called that a regression.

def _shaped_run(store, label, *, scored=(20, 14, 200.0), asking=None, **server):
    """A run kept with a full server record and, given one, an asking record; ``scored``
    is (questions, hits answered in full, seconds altogether)."""

    questions, hits, seconds = scored
    rows = scored_rows(label, questions=questions, hits=hits, seconds=seconds,
                       miss=["person:wren"])
    return save(store, rows,
                server={"graph": invented_digest(), "model": "flash.gguf", "context": 32768,
                      "slots": 1, **server},
                asking=asking)


def test_the_shape_says_what_the_label_only_hinted_at():
    """Everything that decided a run and had nowhere to live, on one field."""

    one = {"server": {"cache_type": "q8_0", "reasoning_budget": 0,
                      "extra_args": ["-ub", "2048", "--draft-p-min", "0.5"],
                      "draft_model": "mtp-flash.gguf", "spec_draft_max": 4},
           "asking": {"tight": True, "batch": True, "kinds": True}}
    assert serving_of(one) == "q8/rb0/ub2048/pmin.5/mtp@4"
    assert asked_as(one) == "+batch+kinds"
    assert served_as(one) == "q8/rb0/ub2048/pmin.5/mtp@4+batch+kinds", "one word, so columns hold"

    # the flag may be written either way, and a field of its own beats extra_args
    assert "ub512" in serving_of({"server": {"extra_args": ["--ubatch=512"]}})
    assert "ub4096" in serving_of({"server": {"n_ubatch": 4096, "extra_args": ["-ub", "512"]}})
    assert serving_of({"server": {"mmproj": "mmproj-flash.gguf", "mlock": True}}) == "mmproj/mlock"


def test_a_run_that_recorded_none_of_it_still_reads():
    """Missing records show `-`, and `-` is not the same as "asked plainly"."""

    assert serving_of({}) == "-" and asked_as({}) == "-" and served_as({}) == "-"
    assert served_as({"server": {"cache_type": "q8_0"}}) == "q8", "the serving, asking unknown"
    plain = {"server": {"cache_type": "q8_0"}, "asking": {"tight": True, "terse": False}}
    assert asked_as(plain) == "tight" and served_as(plain) == "q8+tight", \
        "a plain asking that was recorded is not a missing record"
    assert asked_as({"asking": {"tight": False, "reach": 8000}}) == "+loose+reach8k"


def test_the_asking_is_kept_beside_the_rows_and_reads_back(store):
    """The way a run asked survives the store, with the sampling joined to it."""
    _shaped_run(store, "flash-batch", asking={"tight": True, "batch": True},
                sampling={"temperature": 0.0})
    _shaped_run(store, "flash-old")            # kept the way runs were before the record
    kept = {r["label"]: r for r in runs(store)}
    assert kept["flash-batch"]["asking"] == {"tight": True, "batch": True,
                                             "sampling": {"temperature": 0.0}}
    assert "asking" not in kept["flash-old"], \
        "no record rather than an empty one: an empty record in every run says nothing"


def test_the_table_carries_the_shape_and_the_old_runs_still_read(capsys, store):
    """The table leaves out what `ctx` already says, so the field prints whole."""

    _shaped_run(store, "flash-batch", cache_type="q8_0", reasoning_budget=0,
                extra_args=["-ub", "2048"], asking={"tight": True, "batch": True})
    _shaped_run(store, "flash-old")
    table(runs(store))
    said = capsys.readouterr().out
    assert "serving" in said.splitlines()[0]
    new = next(ln for ln in said.splitlines() if ln.startswith("flash-batch"))
    old = next(ln for ln in said.splitlines() if ln.startswith("flash-old"))
    assert new.split()[4] == "ub2048+batch", "the shape is the fifth word, after n"
    assert "q8/rb" in new.split()[2], "the cache and the budget stay in ctx, said once"
    assert serving_of(runs(store)[0]) == "q8/rb0/ub2048", "and the serving itself carries them"
    assert old.split()[4] == "-", "a run that recorded none of it is a dash, not a guess"


def test_runs_of_the_same_shape_are_one_line(capsys, store):
    """Four lines that are the same thing measured four times is a table of noise."""

    shape = {"cache_type": "q8_0", "reasoning_budget": 0}
    for hits in (14, 12):
        _shaped_run(store, "flash-batch", scored=(20, hits, 200.0), asking={"batch": True}, **shape)
    _shaped_run(store, "flash-plain", scored=(20, 13, 300.0), asking={"tight": True}, **shape)
    _shaped_run(store, "flash-before")         # no record at all: its own group
    by_serving(runs(store))
    lines = [ln for ln in capsys.readouterr().out.splitlines() if ln.startswith("flash.gguf")]
    assert len(lines) == 3, "two runs of one shape are one line; the other two are their own"
    together = next(ln for ln in lines if "+batch" in ln)
    assert together.split()[2:5] == ["-", "2", "40"], "two runs, forty questions pooled"
    assert together.split()[5] == "65%", "the mean over both, not either one"
    assert together.split()[7] == "10", "and how far the two runs' own means lie apart"
    assert any(ln.split()[1] == "-" for ln in lines), "the run that recorded nothing"


def test_the_band_shrinks_as_the_questions_are_added():
    """What makes a difference readable is questions, and the band says how many it took.

    The same mix of right and wrong answers over five questions and over eighty: the mean
    is the same and the interval around it is not, because five questions cannot tell a
    seventy from a fifty and eighty can.
    """

    def run(n):
        rows = [{"expected": ["a"], "shown": ["a"] if i % 5 < 3 else ["b"], "seconds": 10.0}
                for i in range(n)]
        return {"label": f"n{n}", "rows": rows, "server": {"model": "m.gguf"}}

    few, many = run(5), run(80)
    assert derived(few)["right"] == pytest.approx(derived(many)["right"]), "the same mean"
    assert half_band(few) > half_band(many) * 2, "sixteen times the questions, a much tighter band"
    lo, hi = band(many)
    assert lo < derived(many)["right"] < hi, "and the mean sits inside its own interval"
    assert band({"rows": [{"expected": ["a"], "shown": ["a"], "seconds": 1.0}]}) is None, \
        "one question has no spread to measure, and a zero-width band would claim one"
    assert band(run(5), "seconds_per_question") == (10.0, 10.0), "a clock that never varied"


def test_the_band_is_the_same_band_twice():
    """Seeded: a band that moves when nothing was measured is a band nobody can quote."""

    rows = [{"expected": ["a"], "shown": ["a"] if i % 3 else ["b"], "seconds": i / 10}
            for i in range(30)]
    assert bands(rows) == bands(list(rows))
    assert bands(rows, seed=1) != bands(rows, seed=2), "a different draw is a different band"


def test_a_difference_inside_the_band_is_not_called(store):
    """Two twenty-question runs five points apart are not two measurements of anything.

    This is the comparison that was being made every afternoon: 60% against 55% read as a
    head that cost five points of accuracy, when the interval on each is twenty points
    wide. `separated` says so, and the ranking stops rejecting on it.
    """

    _shaped_run(store, "flash-plain", scored=(20, 12, 300.0))
    _shaped_run(store, "flash-drafted", scored=(20, 11, 200.0))
    by_label = {r["label"]: r for r in runs(store)}
    plain, drafted_ = by_label["flash-plain"], by_label["flash-drafted"]
    assert separated(drafted_, plain) is False, "twenty questions cannot tell 60 from 55"
    assert held_up(drafted_, plain), "so it held, and its cost is worth taking"
    said = ranking(runs(store))
    assert "rejected" not in said, "a five-point difference these questions did not measure"
    assert "| 10.0 |" in said, "the faster run supplies the cost"
    assert "not separated from that" in said, "and the document says what the rule is"

    # separated is a claim about the interval, not about the means being equal
    _shaped_run(store, "flash-broken", scored=(20, 2, 100.0))
    apart = next(r for r in runs(store) if r["label"] == "flash-broken")
    assert separated(apart, plain) is True and not held_up(apart, plain)
    assert "rejected" in ranking(runs(store))
    # a run of one question carries no interval, and the fixed noise answers instead
    assert separated({"rows": [{"expected": ["a"], "shown": ["a"], "seconds": 1.0}]},
                     plain) is None


def test_the_score_carries_its_interval_wherever_it_is_printed(tmp_path, capsys, store):

    _shaped_run(store, "flash-plain")
    kept = runs(store)
    table(kept)
    assert "70% ±" in capsys.readouterr().out, "the table's F1 says how far it may move"
    missed(kept, everything=True)
    said = capsys.readouterr().out
    assert "F1 70% ±" in said and "10.0 s/q ±" in said
    assert "95% over its own 20 questions" in said
    assert "| 70% ±" in ranking(kept), "and the conclusion is quoted with it"
    got = json.loads(pathlib.Path(export(kept, tmp_path / "o.json")).read_text())
    lo, hi = got[0]["f1_band"]
    assert lo < 0.70 < hi and got[0]["seconds_per_question_band"][0] == pytest.approx(10.0)
