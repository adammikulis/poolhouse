"""Ranking kept runs, and the finder a run looks up with."""

from __future__ import annotations

import json
import pathlib
import socket
from dataclasses import asdict

import pytest
from conftest import scored_rows

import poolhouse.bench as bench
from poolhouse.asking import Asking
from poolhouse.bench import (
    SHORT,
    _parser,
    asked_as,
    asking,
    band,
    bands,
    baseline,
    by_serving,
    choices,
    composed,
    derived,
    drafted,
    export,
    finding,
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
    unread_named,
)
from poolhouse.bench.askings import asking_from
from poolhouse.bench.measure import found
from poolhouse.bench.ops import Refused, _shipped, _stripped, newest
from poolhouse.graph.store import GraphStore
from poolhouse.home import machine_id
from tests.kit.bench import TINY, Scripted, iris, tiny_store

pytestmark = pytest.mark.usefixtures("bench_context_named")


# -- the ranking composes accuracy (largest run) with cost (fastest run that held it)

def _kept_run(store, label, *, questions, hits, seconds, **server):
    """A run over the invented community: ``hits`` of ``questions`` right in ``seconds``."""
    rows = scored_rows(label, questions=questions, hits=hits, seconds=seconds)
    return save(store, rows, server={"graph": invented_digest(), "binary": "", **server})


def test_a_models_cost_comes_from_its_fastest_run_that_held_its_accuracy(store):
    """A short drafted run that held F1 supplies per-question cost for the larger accuracy run."""
    _kept_run(store, "flash-plain", model="flash.gguf", questions=34, hits=20, seconds=500.0,
              binary="/builds/current/llama-server", resident_bytes=8 * 2**30,
              kv_and_run_bytes=3 * 2**30, load_s=30.0)
    _kept_run(store, "draft:mtp-tiny@n4", model="flash.gguf", questions=20, hits=12, seconds=200.0,
        binary="/builds/brayfork/llama-server", build="brayfork", resident_bytes=9 * 2**30,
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
    """A measured fall (59% to 10%) keeps the cost with the accuracy run."""
    _kept_run(store, "flash-plain", model="flash.gguf", questions=34, hits=20, seconds=500.0)
    _kept_run(store, "draft:mtp-tiny@n8", model="flash.gguf", questions=20, hits=2, seconds=120.0)
    said = ranking(runs(store))
    row = next(ln for ln in said.splitlines() if ln.startswith("| `flash.gguf`"))
    assert "| 14.7 |" in row and row.endswith("| its own run |"), \
        "the fast run did not hold the accuracy, so the cost is the accuracy run's own"
    assert "- `flash.gguf` rejected: `draft:mtp-tiny@n8` F1 -49 pts (20 q, 6.0 s/question)" in said
    # --noise decides only where there is no interval to read, a run of one question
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
    # askings are chosen between: best F1 among the largest runs wins, however old
    better = run("plain", "2026-07-01T00:00:00", 15, 120.0)
    chosen, _ = choices([older, newer, better])
    assert chosen[0].accuracy is better, "the best F1 among the same size, not the newest"


def test_the_composed_frontier_holds_the_composed_point(tmp_path, capsys, store):
    _kept_run(store, "flash-plain", model="flash.gguf", questions=34, hits=20, seconds=500.0)
    _kept_run(store, "draft:mtp-tiny@n4", model="flash.gguf", questions=20, hits=11, seconds=200.0)
    kept = runs(store)
    points = composed(kept)
    assert len(points) == 1 and points[0]["composed"] and points[0]["from"] == "draft:mtp-tiny@n4"
    got = points[0]["derived"]
    assert got["questions"] == 34 and got["seconds"] == pytest.approx(340.0), \
        "the drafted run's 10 s/question over the accuracy run's 34 questions"
    assert got["right"] == pytest.approx(20 / 34)
    # the slower, equal undrafted run falls off; cheaper-and-worse drafted stays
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

def _measured(label, *, scored=(20, 12, 200.0), drafted=(0, 0), at="2026-09-01T12:00:00", **server):
    """A kept run built by hand: (questions, hits, seconds) scored, (guessed, taken) drafted."""
    questions, hits, seconds = scored
    rows = [asdict(r) for r in scored_rows(label, questions=questions, hits=hits,
                                           seconds=seconds, draft=drafted)]
    server = {"model": "flash.gguf", "build": "current", "context": 32768, "slots": 1, **server}
    return {"key": f"bench:{label}:{at}", "at": at, "label": label, "server": server, "rows": rows}


def test_speedup_is_the_newest_same_model_same_build_same_size_undrafted_run_over_this_one():
    """The baseline is the newest undrafted run of the same model, build and size."""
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
    # a run at another cache, budget or asking is another measurement
    quantised = _measured("draft:mtp-flash@n4", scored=(20, 12, 100.0), cache_type="q8_0",
                          draft_model="mtp-flash.gguf")
    assert speedup(quantised, [newest, quantised]) is None
    asked = {**_measured("draft:mtp-flash@n4", scored=(20, 12, 100.0),
        draft_model="mtp-flash.gguf"), "asking": {"tight": True, "batch": True}}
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
    """The recommendation is the fastest head whose F1 fall the questions could not separate."""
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
    _kept_run(store, "draft:mtp-flash@n4", model="flash.gguf", questions=20, hits=12, seconds=200.0,
        binary="/builds/unsloth/llama-server", build="unsloth", draft_model="mtp-flash.gguf")
    said = ranking(runs(store))
    row = next(ln for ln in said.splitlines() if ln.startswith("| `flash.gguf`"))
    assert row.endswith("| `draft:mtp-flash@n4` on unsloth (20 q, 1.50x) |")
    got = {r["label"]: r for r in
           json.loads(pathlib.Path(export(runs(store), tmp_path / "o.json")).read_text())}
    assert got["draft:mtp-flash@n4"]["speedup"] == 1.5
    assert got["draft:none"]["speedup"] is None and got["flash-plain"]["speedup"] is None


# -- every run says which machine and which code measured it -------------------------------------

def test_every_run_carries_the_host_and_the_commit(monkeypatch, store):
    """`save` stamps host and commit and keeps ones a record arrives with."""
    monkeypatch.setattr(keep, "_commit", lambda root=None: "0f1e2d3 (dirty)")
    save(store, [iris("who?")], server={"context": 32768})
    save(store, [iris("who?", shown=False)], server={"host": "lantern", "commit": "abc1234"})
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
    """Another machine is another clock: its run supplies no cost and the ranking says so."""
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
    """A head is only worth serving when it is faster than none."""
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


# -- what a run was, and what its questions could tell apart

def _shaped_run(store, label, *, scored=(20, 14, 200.0), asking=None, **server):
    """A run kept with a full server record and optionally an asking record."""
    questions, hits, seconds = scored
    rows = scored_rows(label, questions=questions, hits=hits, seconds=seconds, miss=["person:wren"])
    return save(store, rows, server={"graph": invented_digest(), "model": "flash.gguf",
        "context": 32768, "slots": 1, **server}, asking=asking)


def test_the_shape_says_what_the_label_only_hinted_at():
    """Everything that decided a run and had nowhere to live, on one field."""
    one = {"server": {"cache_type": "q8_0", "reasoning_budget": 0, "extra_args": ["-ub", "2048",
        "--draft-p-min", "0.5"], "draft_model": "mtp-flash.gguf", "spec_draft_max": 4}, "asking": {
        "tight": True, "batch": True, "kinds": True}}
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
    """What makes a difference readable is questions, and the band says how many it took."""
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
    """Two twenty-question runs five points apart are not two measurements of anything."""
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
    assert separated({"rows": [{"expected": ["a"], "shown": ["a"], "seconds": 1.0}]}, plain) is None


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


def test_finding_names_what_a_run_measured(tmp_path):
    assert finding(None) == "chars"
    assert finding("") == "chars"
    assert finding("some.ladybug") == "words"
    assert finding(tmp_path / "not-there.ladybug", "http://127.0.0.1:8081") == "words", \
        "an embedder and no store to search with it is the word index"


def test_finding_says_meaning_only_when_the_store_holds_vectors(tmp_path):
    """With no vectors for the embedder, `hybrid` reads the word index and must not say meaning."""
    pytest.importorskip("ladybug", reason="the store needs poolhouse[store]")
    where = tiny_store(tmp_path)
    url = "http://127.0.0.1:8081"
    assert finding(where, url, "embedder") == "words"
    assert found(where, url, "embedder") == ("words", "no vectors for embedder in the store")
    assert found(where, url) == ("words", "no vectors in the store")
    assert found(where) == ("words", "") and found(None) == ("chars", "")
    with GraphStore(where) as store:
        store.set_embedding("person:iris", [0.1, 0.2, 0.3], model="embedder")
    assert found(where, url, "embedder") == ("meaning", "")
    assert finding(where, url, "embedder") == "meaning"
    assert found(where, url, "other") == ("words", "no vectors for other in the store")
    assert finding(where, url) == "meaning", "any model's vectors, when none is named"


def test_a_run_given_an_embedder_and_no_vectors_measures_words_and_says_why(
        tmp_path, capsys, served):
    pytest.importorskip("ladybug", reason="the store needs poolhouse[store]")
    seen = served()
    # `_serving`'s common flags name no store; the last --store given wins
    assert bench._main(["sweep", "--serve", "tiny.gguf", "--plain-only", *seen["common"],
                        "--store", str(tiny_store(tmp_path)),
                        "--embed-url", "http://127.0.0.1:1", "--embed-model", "embedder"]) == 0
    said = capsys.readouterr().out
    assert "look_up by words (no vectors for embedder in the store)" in said, said
    assert runs(seen["kept"], "tiny-plain")[0]["server"]["finder"] == "words"


def test_a_run_given_a_store_looks_up_as_the_application_does(tmp_path):
    """Given a store, the model's look_up is the shipped hybrid, not character matching."""
    pytest.importorskip("ladybug", reason="the store needs poolhouse[store]")
    where = tiny_store(tmp_path)
    with_store = Scripted()
    ask = asking(TINY, store=where)
    assert ask.finder == "words"
    ask("who works on compilers?", with_store)
    assert "topic:compiler" in with_store.told(), "the word index stems; characters do not"
    without = Scripted()
    plain = asking(TINY)
    assert plain.finder == "chars"
    plain("who works on compilers?", without)
    assert "topic:compiler" not in without.told()
    assert "Nothing in the graph matches" in without.told()


def test_the_terse_tools_look_up_through_the_store_too(tmp_path):
    """`tools_for(terse=True)` is built outside converse, so it has to be handed the finder too."""
    pytest.importorskip("ladybug", reason="the store needs poolhouse[store]")
    terse = Scripted()
    asking(TINY, store=tiny_store(tmp_path), how=Asking(terse=True))("who?", terse)
    assert "topic:compiler" in terse.told()


def test_a_run_asks_the_way_the_flags_said_and_writes_it_down(
        monkeypatch, capsys, bench_files, store):
    """`--reach` and `--rounds` on `run` reach `converse` and are recorded beside the row."""
    pytest.importorskip("ladybug", reason="the store needs poolhouse[store]")
    assert asking_from(_parser().parse_args(
        ["run", "x", "--reach", "8000", "--rounds", "20"])) == Asking(reach=8000, rounds=20)
    assert asking_from(_parser().parse_args(["run", "x"])) == Asking()
    bench_files.client()
    graph = bench_files.graph()
    asked = bench_files.questions()
    kept = store
    askings = []
    real_asking = bench.asking
    def watched(graph, **kw):
        askings.append(kw["how"])
        return real_asking(graph, **kw)
    monkeypatch.setattr(bench, "asking", watched)
    assert bench._main(["run", "measured-that-way", "--kept", str(kept), "--graph", str(graph),
        "--questions", str(asked), "--client", "fake:client", "--no-smoke", "--reach", "8000",
        "--rounds", "20"]) == 0
    capsys.readouterr()
    assert askings == [Asking(reach=8000, rounds=20)]
    back = {r["label"]: r for r in runs(kept)}
    assert back["measured-that-way"]["asking"]["reach"] == 8000
    assert back["measured-that-way"]["asking"]["rounds"] == 20


def test_a_run_writes_down_which_finder_it_measured(tmp_path, capsys, bench_files, store):
    """Runs with different finders are different measurements, so the finder is recorded."""
    pytest.importorskip("ladybug", reason="the store needs poolhouse[store]")
    bench_files.client()
    graph = bench_files.graph()
    asked = bench_files.questions()
    kept = store
    store = tiny_store(tmp_path)
    common = ["--kept", str(kept), "--graph", str(graph), "--questions", str(asked),
              "--client", "fake:client", "--no-smoke"]
    assert bench._main(["run", "with-words", "--store", str(store), *common]) == 0
    assert "with-words: 1 questions" in capsys.readouterr().out.splitlines()[0]
    assert bench._main(["run", "by-chars", "--store", "", *common]) == 0
    assert "look_up by chars" in capsys.readouterr().out.splitlines()[0]
    back = {r["label"]: r for r in runs(kept)}
    assert back["with-words"]["server"]["finder"] == "words"
    assert back["by-chars"]["server"]["finder"] == "chars"


def test_the_first_line_a_run_prints_says_which_finder(tmp_path, capsys, bench_files, store):
    pytest.importorskip("ladybug", reason="the store needs poolhouse[store]")
    bench_files.client()
    graph = bench_files.graph()
    asked = bench_files.questions("who?")
    bench._main(["run", "tried", "--kept", str(store), "--graph", str(graph), "--questions", str(
        asked), "--client", "fake:client", "--store", str(tiny_store(tmp_path)), "--no-smoke"])
    first = capsys.readouterr().out.splitlines()[0]
    assert first.startswith("tried: 1 questions over") and "look_up by words" in first


def test_the_store_prepare_built_is_the_default_once_it_exists(tmp_path, bench_files):
    """After `prepare` the shipped finder is the default; without it no missing file is named."""
    assert bench.prepared() == ""
    (tmp_path / "home").mkdir()
    (tmp_path / "home" / "graph.ladybug").write_bytes(b"")
    assert bench.prepared() == str(tmp_path / "home" / "graph.ladybug")


def test_the_table_says_which_finder_a_run_used_and_still_prints_an_old_one(capsys, store):
    row = iris("who?")
    save(store, [row], server={"context": 32768, "slots": 2, "finder": "meaning"})
    save(store, [row], server={"context": 32768, "slots": 2})        # from before the column
    table(runs(store))
    said = capsys.readouterr().out
    head, lines = said.splitlines()[0], [ln for ln in said.splitlines() if ln.startswith("tried")]
    assert "find" in head
    assert head.split().index("speed") == head.split().index("draft") + 1, "beside draft"
    assert head.split().index("find") == head.split().index("speed") + 1, "then find"
    # the context field has a space and `shape` follows `n`, so find is the twelfth word
    assert lines[0].split()[12] == "meaning"
    assert lines[1].split()[11] == "none", "no head drafted on this run"
    missed(runs(store), everything=True)
    said = capsys.readouterr().out
    assert "find meaning" in said and "find -" in said


def test_an_export_and_the_ranking_carry_the_finder(tmp_path, store):
    rows = [iris(f"q{n}?") for n in range(SHORT)]
    save(store, rows, server={"graph": invented_digest(), "model": "thing.gguf", "finder": "words"})
    got = json.loads(pathlib.Path(export(runs(store), tmp_path / "o.json")).read_text())
    assert got[0]["finder"] == "words"
    said = ranking(runs(store))
    assert "| find |" in said and "| words |" in said


# -- what F1 cannot see: a name the answer made up ---------------------------------------

NAMED = {"nodes": [{"id": "person:iris", "kind": "person", "label": "Iris Tamsin", "attrs": {}}, {
    "id": "person:otto", "kind": "person", "label": "Otto Brayfield", "attrs": {}}, {
    "id": "org:pellard", "kind": "org", "label": "Pellard", "attrs": {}}, {"id": "person:al",
    "kind": "person", "label": "Al", "attrs": {}}], "edges": []}


def test_an_answer_naming_an_entry_that_was_never_read_counts_one():
    """F1 scores what was lit."""
    said = "Iris Tamsin welds; ask Otto Brayfield about the rest."
    assert unread_named(said, NAMED, touched=["person:iris"]) == ["Otto Brayfield"]
    assert unread_named(said, NAMED, touched=[]) == ["Iris Tamsin", "Otto Brayfield"]


def test_an_answer_naming_only_what_it_read_counts_nothing():
    said = "Iris Tamsin welds, and Pellard hires."
    assert unread_named(said, NAMED, touched=["person:iris", "org:pellard"]) == []
    # any of found, read, path or show is a tool having produced it; ids from any count
    assert unread_named(said, NAMED, touched=["org:pellard", "person:iris"]) == []


def test_a_label_inside_a_longer_word_does_not_count():
    """Whole words, as the page's `namedIn` matches: "Pellard" is not in "Pellardsville"."""
    assert unread_named("the Pellardsville fair", NAMED) == []
    assert unread_named("the Pellard fair", NAMED) == ["Pellard"]
    assert unread_named("PELLARD, again", NAMED) == ["Pellard"], "case and punctuation aside"
    # a two-letter label is in every "already" and "also": not matched, as on the page
    assert unread_named("it is already done, also", NAMED) == []
    assert unread_named("", NAMED) == []


def test_measure_counts_what_the_answer_named_but_never_touched():
    class Model:
        def chat(self, messages, **kw):
            return type("R", (), {"content": "x", "raw": {}, "tool_calls": None})()
    def ask(question, client):
        client.chat([])
        return type("A", (), {"content": "Iris Tamsin and Otto Brayfield.", "show": ["person:iris"],
            "ids": ["person:iris"], "read": ["person:iris"], "found": [], "path": [], "why": ""})()
    rows = bench.measure(ask, [{"q": "who?", "expect": ["person:iris"]}], label="t",
                         client=Model(), graph=NAMED)
    assert rows[0].unread == ["Otto Brayfield"] and rows[0].unread_named == 1
    without = bench.measure(ask, [{"q": "who?", "expect": ["person:iris"]}], label="t",
                            client=Model())
    assert without[0].unread_named == 0, "no graph, nothing counted -- not an error"


def test_the_table_the_detail_and_the_ranking_carry_what_was_made_up(tmp_path, capsys, store):
    rows = [iris(f"q{n}?") for n in range(SHORT)]
    rows[0].unread, rows[0].unread_named = ["Otto Brayfield"], 1
    rows[1].unread, rows[1].unread_named = ["Pellard", "Otto Brayfield"], 2
    rows[2].unread, rows[2].unread_named = ["Tam Quillon"], 1
    save(store, rows, server={"graph": invented_digest(), "model": "thing.gguf", "finder": "words"})
    # a run kept before the count existed has rows without the key
    with GraphStore(store) as held:
        held.put_doc("bench:older:20260101T000000", {
            "at": "2026-01-01T00:00:00", "label": "older", "server": {},
            "rows": [{"question": "q?", "expected": ["person:iris"], "shown": ["person:iris"]}]})
    table(runs(store))
    said = capsys.readouterr().out
    head = said.splitlines()[0]
    assert "made" in head
    assert head.split().index("made") == head.split().index("prec") + 1, "beside the scores"
    by_label = {ln.split()[0]: ln for ln in said.splitlines() if ln.startswith(("tried", "older"))}
    # made, then t/o (blank: nothing timed out), then the sampling
    assert by_label["tried"].split()[-3:] == ["0.2", "-", "-"], \
        "per question, then the sampling and what served it"
    assert by_label["older"].split()[-3:] == ["-", "-", "-"], \
        "a dash for a run from before the count, not 0; then the sampling and what served it"
    missed(runs(store, "tried"), everything=True)
    said = capsys.readouterr().out
    assert "made    Pellard, Otto Brayfield" in said and "never found or read" in said
    got = json.loads(pathlib.Path(export(runs(store), tmp_path / "o.json")).read_text())
    assert {r["label"]: r["unread_named"] for r in got} == {"tried": 4}
    assert "| made |" in ranking(runs(store)) and "| words | 0.2 |" in ranking(runs(store)), \
        "per question, so a short run's count compares with a full run's"


def _column(said: str, model: str, name: str) -> str:
    """What the ranking's ``name`` column says for ``model``."""
    lines = said.splitlines()
    head = [c.strip() for c in next(ln for ln in lines if ln.startswith("| model")).split("|")]
    row = [c.strip() for c in next(ln for ln in lines if ln.startswith(f"| `{model}`")).split("|")]
    return row[head.index(name)]


def test_the_ranking_breaks_an_accuracy_tie_by_what_was_made_up():
    """At equal size and F1 the run with fewer unread names ranks; runs with no count have no say"""
    def run(label, at, made, *, counted=True):
        rows = [{"expected": ["a"], "shown": ["a"] if n < 12 else [], "seconds": 5.0, **({
            "unread_named": 1 if n < made else 0} if counted else {})} for n in range(20)]
        return {"label": label, "at": at, "rows": rows,
                "server": {"model": "m.gguf", "graph": invented_digest()}}
    faithful = run("faithful", "2026-08-01T00:00:00", 2)
    fanciful = run("fanciful", "2026-09-01T00:00:00", 9)
    chosen, _ = choices([faithful, fanciful])
    assert chosen[0].accuracy is faithful, "the same size and F1: fewer made up, not newest"
    assert _column(ranking([faithful, fanciful]), "m.gguf", "made") == "0.1", "2 over 20"
    unknown = run("unknown", "2026-09-02T00:00:00", 0, counted=False)
    chosen, _ = choices([unknown, fanciful])
    assert chosen[0].accuracy is fanciful, "a count, however high, over no count"
    assert _column(ranking([unknown]), "m.gguf", "made") == "-", "not counted is not none"
