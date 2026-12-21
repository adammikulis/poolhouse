"""A sweep that serves: one load per model, the preflight, the smoke and the heads.

Every fixture here is invented. Nothing reads a real store, a real graph, or a real server.
"""
from __future__ import annotations

import json
import pathlib
from argparse import Namespace
from dataclasses import replace

import pytest
from conftest import a_row

import poolhouse.bench as bench
import poolhouse.bench.run as run_mod
import poolhouse.client
import poolhouse.hub
import poolhouse.hub as hub
import poolhouse.serve
from poolhouse.bench import (
    SHORT,
    _asked,
    export,
    halves,
    invented_digest,
    keep,
    kv_short,
    missed,
    ranking,
    references_in,
    runs,
    save,
    serve as serving,
    show,
    table,
)
from poolhouse.bench.ops import serving_fields
from poolhouse.bench.serve import NotLoaded, up
from poolhouse.lock import only_one
from poolhouse.serve import Config, Serving
from poolhouse.serve.backend import ServerFailed
from poolhouse.serve.profile import record
from poolhouse.testing import FakeClient
from poolhouse.testing.fakes import FakeServe, fake_serve
from tests.kit.bench import (
    Scripted,
    iris,
    offline_serving,
    preflight_ok,
)

pytestmark = pytest.mark.usefixtures("bench_context_named")


# -- sweep --serve, which had no test through _main -----------------------------------------


def test_a_sweep_that_serves_summarises_one_row_per_variant(
        monkeypatch, capsys, bench_files, store):
    """This path had no test. The `--serve` loop's variable was `named`, the same name as
    the (name, url) list `--on` builds, so after serving, the summary unpacked the last
    model's name a character at a time and every `sweep --serve` crashed after answering
    everything. A smoke run caught it; this is the test that should have."""


    monkeypatch.setattr(bench, "footprint", lambda url: {"base_url": url})
    offline_serving(monkeypatch, fake_serve)
    preflight_ok(monkeypatch)
    graph = bench_files.graph()
    asked = bench_files.questions()
    kept = store

    assert bench._main(["sweep", "--serve", "tiny.gguf", "--plain-only", "--also", "terse",
                        "--also", "card", "--kept", str(kept), "--graph", str(graph),
                        "--questions", str(asked), "--store", "", "--serve-port", "1",
                        "--no-smoke"]) == 0
    said = capsys.readouterr().out
    labels = [r["label"] for r in runs(kept)]
    assert sorted(labels) == sorted(["tiny-plain", "tiny-plain-terse", "tiny-plain-card"])
    after_rule = said.split("\n---", 1)[1].splitlines()[1:]
    summary = [ln for ln in after_rule if ln.startswith("tiny-plain")]
    assert len(summary) == 3, said
    assert any("t1 k64" in ln for ln in summary), "the card way was asked with the card"


# -- a load is paid for once, checked first, and written down ------------------------------


def test_every_hf_reference_is_fetched_before_the_lock_and_no_prefetch_skips_it(
        tmp_path, monkeypatch, capsys, served):
    """A download inside the timed window is a timing of the network. The fetch is also
    before the *lock*: minutes of Hub and no GPU are not a reason to make the next run wait."""

    seen = served()
    fetched = []

    def fake_fetch(reference, *, trust=None):
        # the measuring lock must not be held while the Hub is being waited on
        with only_one(tmp_path / "home" / "measuring.lock", wait=False):
            pass
        fetched.append(reference)
        where = tmp_path / reference.rsplit("/", 1)[-1]
        where.write_bytes(b"x" * 2048)
        return where

    monkeypatch.setattr(hub, "fetch", fake_fetch)
    argv = ["sweep", "--serve", "hf:someone/tiny-GGUF/tiny.gguf", "--serve", "local.gguf",
            "--serve-draft", "hf:someone/tiny-GGUF/mtp-tiny.gguf", "--plain-only",
            *seen["common"]]
    assert bench.main(argv) == 0
    said = capsys.readouterr().out
    assert fetched == ["hf:someone/tiny-GGUF/tiny.gguf", "hf:someone/tiny-GGUF/mtp-tiny.gguf"], \
        "each hf: reference once, a local path never"
    # the estimate is said before the fetch -- a refusal after a download is a download
    # for nothing -- and the fetch lines are the first thing after it
    first_lines = [ln for ln in said.splitlines() if not ln.startswith("estimate:")][:2]
    assert first_lines[0].startswith("fetched hf:someone/tiny-GGUF/tiny.gguf: 0.00G at ")
    assert first_lines[1].startswith("fetched hf:someone/tiny-GGUF/mtp-tiny.gguf: 0.00G at ")

    fetched.clear()
    assert bench.main([*argv, "--no-prefetch"]) == 0
    assert fetched == [] and "fetched" not in capsys.readouterr().out


def test_references_are_read_from_every_measuring_subcommand():


    assert references_in(Namespace(serve=["hf:a/b/c.gguf", "d.gguf"], serve_draft=["auto", ""])) \
        == ["hf:a/b/c.gguf"]
    assert references_in(Namespace(model="hf:a/b/c.gguf", draft=["hf:a/b/mtp.gguf", "",
                                                                  "hf:a/b/c.gguf"])) \
        == ["hf:a/b/c.gguf", "hf:a/b/mtp.gguf"], "the model, then each head, each once"
    assert references_in(Namespace(label="x")) == [], "run has nothing to fetch"


def test_a_fetch_that_fails_is_said_and_the_rest_still_come_down(capsys):

    def flaky(reference, *, trust=None):
        if "gone" in reference:
            raise OSError("no such repository")
        return pathlib.Path("/dev/null")

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(poolhouse.hub, "fetch", flaky)
        got = bench.prefetch(["hf:a/gone/x.gguf", "hf:a/b/c.gguf"])
    assert [ref for ref, _ in got] == ["hf:a/b/c.gguf"]
    assert "could not fetch hf:a/gone/x.gguf: no such repository" in capsys.readouterr().err


def test_the_preflight_is_printed_under_the_up_line_and_kept_beside_the_measured_cache(
        capsys, served):
    """The estimate and the measurement on adjacent lines is the point: a KV estimate that
    reads 3G against a `kv+run` that measures 9G is a model whose runtime is not the cache."""

    seen = served()
    assert bench._main(["sweep", "--serve", "tiny.gguf", "--plain-only", *seen["common"]]) == 0
    said = capsys.readouterr().out.splitlines()
    up = next(i for i, ln in enumerate(said) if ln.strip().startswith("up in "))
    assert "load 12.5s" in said[up] and "warm-up 1.2s" in said[up]
    assert said[up + 1].strip() == "ok    shards: complete"
    assert said[up + 3].strip().startswith("ok    fit: 8.0G estimated fits under 110.0G")
    assert len(seen["preflights"]) == 1
    spec = seen["preflights"][0]
    assert spec.model == "tiny.gguf" and spec.context == 32768 and spec.port == 1

    back = runs(seen["kept"])[0]["server"]
    assert back["preflight"] == {"kv_estimate_bytes": 3 * 2**30, "weights_bytes": 5 * 2**30,
                                 "ok": True}


def test_a_refused_preflight_skips_the_model_and_the_sweep_goes_on(monkeypatch, capsys, served):
    """A sweep of five must not end on the one that does not fit. Two refusals, both
    caught per model: this preflight's own, and the backend's raised out of the lease."""

    seen = served(fail_for=("wrongbuild",))
    preflight_ok(monkeypatch, refuse=("toobig",))
    assert bench._main(["sweep", "--serve", "toobig.gguf", "--serve", "wrongbuild.gguf",
                        "--serve", "tiny.gguf", "--plain-only", *seen["common"]]) == 0
    said = capsys.readouterr().out
    assert "preflight refused toobig; not loaded:" in said
    assert "FAIL  shards: missing or empty: toobig.gguf" in said
    assert "preflight refused wrongbuild; not loaded:" in said
    assert "not on this machine yet: wrongbuild.gguf" in said
    assert seen["models"] == ["wrongbuild.gguf", "tiny.gguf"], \
        "the one this refused was never leased; the one the lease refused did not stop the rest"
    assert [r["label"] for r in runs(seen["kept"])] == ["tiny-plain"]


def test_a_sweep_refused_everywhere_prints_its_table_and_fails(monkeypatch, capsys, served):

    seen = served()
    preflight_ok(monkeypatch, refuse=("tiny",))
    assert bench._main(["sweep", "--serve", "tiny.gguf", "--plain-only", *seen["common"]]) == 1
    said = capsys.readouterr()
    assert "nothing kept yet" in said.out
    assert "error: nothing measured: tiny: preflight refused: FAIL  shards" in said.err
    assert not seen["kept"].exists()


def test_the_load_is_the_leases_own_clock_and_shows_everywhere_a_run_does(tmp_path, capsys, served):
    """Not a stopwatch around `serve()`: that also holds an adopted server's nothing and a
    warm-up's something. Blank for a run kept before the lease recorded it, and `n` stays
    the fourth word of every row, old or new."""

    seen = served(load_s=41.6, warmup_s=None)
    assert bench._main(["sweep", "--serve", "tiny.gguf", "--plain-only", *seen["common"]]) == 0
    capsys.readouterr()
    back = runs(seen["kept"])[0]["server"]
    assert back["load_s"] == 41.6 and back["warmup_s"] is None

    # an older run beside it, kept before the lease said how long it took
    save(seen["kept"], [iris("who?")],
         server={"context": 32768, "slots": 1})
    table(runs(seen["kept"]))
    said = capsys.readouterr().out
    head = said.splitlines()[0].split()
    assert head.index("load") == head.index("wall") + 1, "next to wall"
    new = next(ln for ln in said.splitlines() if ln.startswith("tiny-plain"))
    old = next(ln for ln in said.splitlines() if ln.startswith("tried"))
    assert new.split()[3] == "1" and old.split()[3] == "1", "n is the fourth word of both"
    # then `shape`, then the wall clock, then the load
    assert new.split()[6] == "42s", "the load, rounded, after the wall clock"
    assert old.split()[6] != "42s" and not old.split()[6].endswith("s"), "blank, not 0s"

    missed(runs(seen["kept"], "tiny-plain"), everything=True)
    assert "load 42s" in capsys.readouterr().out.splitlines()[1]

    rows = [iris(f"q{n}?")
            for n in range(SHORT)]
    save(seen["kept"], rows, server={"graph": invented_digest(), "model": "thing.gguf",
                                   "load_s": 41.6})
    got = json.loads(pathlib.Path(export(runs(seen["kept"]), tmp_path / "o.json")).read_text())
    assert {r["load_s"] for r in got} == {41.6}
    ranked = ranking(runs(seen["kept"]))
    assert "| load |" in ranked and "| 42s |" in ranked


def test_drafts_serves_each_head_once_per_n_max_and_the_baseline_once(
        capsys, bench_files, served, store):
    """With `--server-per-depth` the depth is bound at start like the head, so N lengths is
    N servers -- labelled so the table shows acceptance and wall per (head, n-max)."""

    seen = served()
    kept = store
    asked = bench_files.questions()
    assert bench._main(["drafts", "tiny.gguf", "--draft", "", "--draft", "mtp-tiny.gguf",
                        "--n-max", "4", "--n-max", "8", "--smoke", "--server-per-depth",
                        "--kept", str(kept),
                        "--questions", str(asked), "--port", "1"]) == 0
    said = capsys.readouterr().out
    assert sorted(r["label"] for r in runs(kept)) == sorted(
        ["draft:none", "draft:mtp-tiny@n4", "draft:mtp-tiny@n8"])
    assert seen["models"] == ["tiny.gguf"] * 3
    assert [kw.get("spec_draft_max") for kw in seen["kwargs"]] == [None, 4, 8]
    assert [kw.get("draft") for kw in seen["kwargs"]] == [None, "mtp-tiny.gguf", "mtp-tiny.gguf"]
    by_label = {r["label"]: r["server"] for r in runs(kept)}
    assert by_label["draft:mtp-tiny@n8"]["spec_draft_max"] == 8
    assert "spec_draft_max" not in by_label["draft:none"]
    assert "--- draft: mtp-tiny@n4" in said and "--- draft: mtp-tiny@n8" in said
    # the drafts summary comes first -- one row per (head, n-max), the baseline named --
    # and then the table of every run kept
    worth, then = said.split("\n" + "draft" + " " * 24, 1)[1].split("\nrun ", 1)
    heads = [ln for ln in worth.splitlines() if ln.startswith("draft:")]
    assert [ln.split()[0] for ln in heads] == ["draft:mtp-tiny@n4", "draft:mtp-tiny@n8"] \
        or [ln.split()[0] for ln in heads] == ["draft:mtp-tiny@n8", "draft:mtp-tiny@n4"]
    assert all(ln.rstrip().endswith("draft:none") for ln in heads), "against the baseline"
    summary = [ln for ln in then.splitlines() if ln.startswith("draft:")]
    assert len(summary) == 3, "one row per (head, n-max), and the baseline"

    # without --n-max: once, at the build's own default, and the label says nothing of it
    seen["models"].clear()
    seen["kwargs"].clear()
    assert bench._main(["drafts", "tiny.gguf", "--draft", "mtp-tiny.gguf", "--smoke",
                        "--kept", str(kept), "--questions", str(asked), "--port", "1"]) == 0
    capsys.readouterr()
    assert seen["models"] == ["tiny.gguf"] and "spec_draft_max" not in seen["kwargs"][0]
    assert len(runs(kept, "draft:mtp-tiny")) == 1


def test_drafts_asks_one_load_for_every_depth_when_the_server_takes_one_per_request(
        monkeypatch, capsys, bench_files, served, store):
    """A build carrying the per-request speculative fields is served once per head at the
    deepest draft asked for, and each depth is a way put to that one load."""

    seen = served()
    monkeypatch.setattr(serving, "draft_depth_support", lambda client, **_: "obeyed")
    kept = store
    asked = bench_files.questions()
    assert bench._main(["drafts", "tiny.gguf", "--draft", "", "--draft", "mtp-tiny.gguf",
                        "--n-max", "4", "--n-max", "8", "--no-smoke", "--kept", str(kept),
                        "--questions", str(asked), "--port", "1"]) == 0

    assert seen["models"] == ["tiny.gguf"] * 2, "the baseline, and one load for both depths"
    assert [kw.get("spec_draft_max") for kw in seen["kwargs"]] == [None, 8], \
        "served at the deepest asked for, since a request may only draft less"
    assert sorted(r["label"] for r in runs(kept)) == sorted(
        ["draft:none", "draft:mtp-tiny@n4", "draft:mtp-tiny@n8"]), \
        "the same labels the server-per-depth path writes, so the two compare"
    by_label = {r["label"]: r["server"] for r in runs(kept)}
    assert by_label["draft:mtp-tiny@n4"]["spec_draft_max_asked"] == 4
    assert by_label["draft:mtp-tiny@n8"]["spec_draft_max_asked"] == 8, \
        "the depth asked for, not the one the server started at"


def test_drafts_falls_back_to_a_server_per_depth_when_the_field_is_dropped(
        monkeypatch, capsys, bench_files, served, store):
    """A server that ignores the field would measure the same depth three times and call it
    a sweep, so the reading is taken on the load and the restart path used instead."""

    seen = served()
    monkeypatch.setattr(serving, "draft_depth_support", lambda client, **_: "ignored")
    kept = store
    asked = bench_files.questions()
    assert bench._main(["drafts", "tiny.gguf", "--draft", "mtp-tiny.gguf",
                        "--n-max", "4", "--n-max", "8", "--no-smoke", "--kept", str(kept),
                        "--questions", str(asked), "--port", "1"]) == 0

    said = capsys.readouterr().out
    assert "ignored the per-request depth" in said
    assert [kw.get("spec_draft_max") for kw in seen["kwargs"]] == [8, 4, 8], \
        "the refused load, then one server per depth"
    assert sorted(r["label"] for r in runs(kept)) == \
        sorted(["draft:mtp-tiny@n4", "draft:mtp-tiny@n8"])


def test_a_quantised_cache_is_on_the_spec_the_label_and_the_ctx_column(capsys, served):
    """A run with a q8 cache against one at f16 is two configurations. The label carries it
    where the variant lives, at the end, and `ctx` shows it beside the context it sizes."""

    seen = served()
    assert bench._main(["sweep", "--serve", "tiny.gguf", "--plain-only", "--also", "terse",
                        "--serve-kv", "f16", *seen["common"]]) == 0
    capsys.readouterr()
    assert seen["kwargs"][0]["cache_type_k"] == "f16"
    assert seen["kwargs"][0]["cache_type_v"] == "f16"
    assert seen["preflights"][0].cache_type_k == "f16", "and the preflight sized that cache"
    assert sorted(r["label"] for r in runs(seen["kept"])) == \
        ["tiny-plain-kv-f16", "tiny-plain-terse-kv-f16"]
    assert all(r["server"]["cache_type"] == "f16" for r in runs(seen["kept"]))

    save(seen["kept"], [iris("who?")],
         server={"context": 32768, "slots": 1})
    table(runs(seen["kept"]))
    said = capsys.readouterr().out
    quantised = next(ln for ln in said.splitlines() if ln.startswith("tiny-plain-kv"))
    plain = next(ln for ln in said.splitlines() if ln.startswith("tried"))
    assert quantised.split()[1:4] == ["32k", "x1/f16", "1"], "ctx says so, n still fourth"
    assert plain.split()[1:4] == ["32k", "x1", "1"]

    assert kv_short("q8_0") == "q8" and kv_short("q4_0") == "q4"
    assert kv_short("q5_1") == "q5_1", "q5_0 also exists; two types as one is the bug"
    assert kv_short("f16") == "f16" and kv_short("") == ""


def test_shortlist_for_gives_both_halves_to_the_models_named_in_one_load(capsys, served):
    """One load per model, whatever it is asked: the shortlist half used to cost a second
    load that measured nothing about the asking. `--shortlist-for` narrows who gets it."""

    seen = served()
    assert bench._main(["sweep", "--serve", "gemma-E2B.gguf", "--serve", "other.gguf",
                        "--shortlist-for", "e2b,e4b", "--shortlist", "5",
                        *seen["common"]]) == 0
    said = capsys.readouterr().out
    assert seen["models"] == ["gemma-E2B.gguf", "other.gguf"], "each once, both halves inside"
    assert sorted(r["label"] for r in runs(seen["kept"])) == \
        ["gemma-E2B-plain", "gemma-E2B-shortlist", "other-plain"]
    assert "gemma-E2B: plain, shortlist" in said and "other: plain" in said

    # without --shortlist-for every model gets both halves, still in one load each
    seen["models"].clear()
    assert bench._main(["sweep", "--serve", "other.gguf", *seen["common"]]) == 0
    capsys.readouterr()
    assert seen["models"] == ["other.gguf"]
    assert len(runs(seen["kept"], "other-shortlist")) == 1

    # and --plain-only still means none, named or not
    seen["models"].clear()
    assert bench._main(["sweep", "--serve", "gemma-E2B.gguf", "--shortlist-for", "e2b",
                        "--plain-only", *seen["common"]]) == 0
    capsys.readouterr()
    assert len(runs(seen["kept"], "gemma-E2B-shortlist")) == 1, "no second shortlist run"
    assert len(runs(seen["kept"], "gemma-E2B-plain")) == 2


def test_drafts_hands_the_store_and_the_embedder_through(tmp_path, monkeypatch, bench_files, store):
    """A head is measured against the look_up the ranking measures: `drafts` takes
    `--store`, `--embed-url` and `--embed-model` and gives all three to `drafts()`."""

    seen = {}

    def fake_drafts(run, heads, questions, graph, loading):
        seen.update(store=loading.store, embed_url=loading.embed_url,
                    embed_model=loading.embed_model, heads=list(heads.heads),
                    model=run.serving.model)
        return []

    monkeypatch.setattr(run_mod, "drafts", fake_drafts)
    monkeypatch.setattr(hub, "located", lambda *a, **k: None)
    kept = str(store)
    store = str(tmp_path / "graph.ladybug")
    bench._main(["drafts", "tiny.gguf", "--draft", "", "--kept", kept, "--store", store,
                 "--embed-url", "http://127.0.0.1:1", "--embed-model", "embedder"])
    assert seen["model"] == "tiny.gguf" and seen["heads"] == [""]
    assert (seen["store"], seen["embed_url"], seen["embed_model"]) == \
        (store, "http://127.0.0.1:1", "embedder")

    seen.clear()
    bench._main(["drafts", "tiny.gguf", "--draft", "", "--kept", kept])
    assert seen["store"] is None, "nothing prepared here, so no store"
    assert (seen["embed_url"], seen["embed_model"]) == ("", "")


def test_a_resumed_sweep_with_shortlist_for_measures_only_the_half_not_kept(capsys, served):
    """The plain half kept today and the shortlist half not: one load, the plain half
    skipped by name, the shortlist half measured."""

    seen = served()
    row = a_row("who works on compilers?", expected=["topic:compiler"], shown=["topic:compiler"],
                label="gemma-E2B-plain")
    save(seen["kept"], [row], server={"context": 32768, "slots": 1})

    assert bench._main(["sweep", "--serve", "gemma-E2B.gguf", "--shortlist-for", "e2b",
                        "--shortlist", "5", "--resume", *seen["common"]]) == 0
    said = capsys.readouterr().out
    assert "skipping gemma-E2B-plain: kept at" in said
    assert seen["models"] == ["gemma-E2B.gguf"], "one load, for the half still to measure"
    assert len(runs(seen["kept"], "gemma-E2B-shortlist")) == 1
    assert len(runs(seen["kept"], "gemma-E2B-plain")) == 1, "the kept half was not measured again"

    # both halves kept: the model is never loaded
    seen["models"].clear()
    assert bench._main(["sweep", "--serve", "gemma-E2B.gguf", "--shortlist-for", "e2b",
                        "--shortlist", "5", "--resume", *seen["common"]]) == 0
    said = capsys.readouterr().out
    assert "skipping gemma-E2B-shortlist: kept at" in said
    assert seen["models"] == []


def test_halves_and_the_ways_they_cross():


    args = Namespace(plain_only=False, shortlist_for="e2b,E4B", shortlist=8, also=["terse"],
                     terse=False)
    assert halves(args, "gemma-4-E2B-it") == [("plain", 0), ("shortlist", 8)]
    assert halves(args, "/models/gemma-4-e4b-it.gguf") == [("plain", 0), ("shortlist", 8)]
    assert halves(args, "gpt-oss-120b") == [("plain", 0)]
    assert halves(Namespace(plain_only=False, shortlist_for="", shortlist=8), "anything") \
        == [("plain", 0), ("shortlist", 8)]
    assert halves(Namespace(plain_only=True, shortlist_for="e2b", shortlist=8), "e2b") \
        == [("plain", 0)]
    askings = _asked(args, halves(args, "e2b"))
    assert [(w["label"], w["shortlist"], w["terse"]) for w in askings] == [
        ("plain", 0, False), ("plain-terse", 0, True),
        ("shortlist", 8, False), ("shortlist-terse", 8, True)]


def test_per_question_reaches_the_client_and_the_measuring(monkeypatch, capsys, served):

    seen = served()
    built = []

    class Recording(Scripted):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            built.append(self)

    monkeypatch.setattr(poolhouse.client, "Client", Recording)
    assert bench._main(["sweep", "--serve", "tiny.gguf", "--plain-only", "--per-question", "42",
                        *seen["common"]]) == 0
    capsys.readouterr()
    back = runs(seen["kept"])[0]
    assert built and all(c.transport.timeout == 42.0 for c in built), \
        "the served client was built with it"
    assert all(r["timed_out"] is False for r in back["rows"])
    assert "binary" in back["server"], "which llama-server served it is on the record"


# -- a reasoning budget on every served model ------------------------------------------------

def test_a_reasoning_budget_is_on_the_spec_the_label_and_the_ctx_column(capsys, served):
    """A ceiling cuts the answer; a budget stops the thinking. Bound at start like the cache
    type, so it is on the label and beside the context it was served with."""

    seen = served()
    assert bench._main(["sweep", "--serve", "tiny.gguf", "--plain-only", "--also", "terse",
                        "--reasoning-budget", "2048", *seen["common"]]) == 0
    capsys.readouterr()
    assert seen["kwargs"][0]["reasoning_budget"] == 2048
    assert seen["preflights"][0].reasoning_budget == 2048, "and the preflight saw the flag"
    assert sorted(r["label"] for r in runs(seen["kept"])) == \
        ["tiny-plain-rb2048", "tiny-plain-terse-rb2048"]
    assert all(r["server"]["reasoning_budget"] == 2048 for r in runs(seen["kept"]))

    save(seen["kept"], [iris("who?")],
         server={"context": 32768, "slots": 1})
    table(runs(seen["kept"]))
    said = capsys.readouterr().out
    budgeted = next(ln for ln in said.splitlines() if ln.startswith("tiny-plain-rb"))
    plain = next(ln for ln in said.splitlines() if ln.startswith("tried"))
    assert budgeted.split()[1:4] == ["32k", "x1/q8/rb", "1"], "ctx says so, n still fourth"
    assert plain.split()[1:4] == ["32k", "x1", "1"]

    # without the flag nothing is bound and no label says so
    seen["kwargs"].clear()
    assert bench._main(["sweep", "--serve", "other.gguf", "--plain-only", *seen["common"]]) == 0
    capsys.readouterr()
    assert "reasoning_budget" not in seen["kwargs"][0]
    assert runs(seen["kept"], "other-plain")[0]["server"].get("reasoning_budget") is None


def test_a_model_that_will_not_load_ends_that_model_and_not_the_sweep(
        monkeypatch, tmp_path, capsys, store):
    """Measured 2026-09-01: Flash-Next's head failed to load on mainline and the crash took
    gpt-oss-120b's measurement down with it, twice. Mutation: drop the except."""

    calls = []
    kept_runs = []

    def fake_served(run, *a, **k):
        model = run.model
        calls.append(model)
        if "bad" in model:
            raise ServerFailed("llama-server did not become healthy (exited 1)")
        kept_runs.append({"key": f"bench:{model}", "label": model})
        return []

    monkeypatch.setattr(bench, "served", fake_served)
    monkeypatch.setattr(bench, "_kept", lambda kept: list(kept_runs))
    monkeypatch.setattr(bench, "runs", lambda *a, **k: [])
    monkeypatch.setattr(bench, "busy", lambda url: 0)
    monkeypatch.setattr(bench, "prepared", lambda: "")
    graph = tmp_path / "g.json"
    graph.write_text('{"nodes": [], "edges": []}')
    code = bench._main(["sweep", "--serve", "bad.gguf", "--serve", "good.gguf", "--plain-only",
                        "--graph", str(graph), "--kept", str(store),
                        "--no-prefetch", "--no-smoke"])
    said = capsys.readouterr().out
    assert calls == ["bad.gguf", "good.gguf"], said
    assert "did not load; moving on" in said
    assert code == 0, "one model that would not load is not the whole sweep failing"


# -- the smoke is the first step of a real run ----------------------------------------------

def _watching(monkeypatch):
    """Every client `served` builds, in the order it built them, so what each was asked
    can be read off afterwards."""

    built = []

    class Watched(Scripted):
        def __init__(self, *a, **k):
            super().__init__(*a, **k)
            built.append(self)

    monkeypatch.setattr(poolhouse.client, "Client", Watched)
    return built


def _asked_of(client) -> int:
    """How many different questions a scripted client was asked: the first user turn of
    each conversation it was shown, distinct."""
    return len({next(m["content"] for m in turn if m.get("role") == "user")
                for turn in client.seen})


def test_a_served_sweep_smokes_every_way_first_on_the_one_load(
        monkeypatch, capsys, bench_files, served):
    """Unless it is itself --smoke or told --no-smoke, a sweep asks two questions of every
    way as soon as the model is up -- kept, read back -- and only then its own questions,
    on the same server, so the load is paid once. The smoke used to be a step in a plan,
    and the day it was left out of one a bad way cost an 87G load."""

    seen = served()
    built = _watching(monkeypatch)
    asked = bench_files.questions("who works on compilers?", "who else?", "and?")
    common = [a for a in seen["common"] if a != "--no-smoke"]
    common[common.index("--questions") + 1] = str(asked)
    assert bench._main(["sweep", "--serve", "tiny.gguf", "--plain-only", "--also", "terse",
                        *common]) == 0
    said = capsys.readouterr().out
    assert seen["models"] == ["tiny.gguf"], "one load for the smoke and the sweep"
    assert [_asked_of(c) for c in built] == [2, 2, 3, 3], \
        "two questions of every way first, then the three of every way"
    by_label: dict = {}
    for r in runs(seen["kept"]):
        by_label.setdefault(r["label"], []).append(len(r["rows"]))
    assert by_label == {"tiny-plain": [2, 3], "tiny-plain-terse": [2, 3]}, "the smoke kept too"
    assert (said.index("smoke: 2 question(s) through every way first")
            < said.index("--- tiny-plain (smoke)") < said.index("--- tiny-plain-terse (smoke)")
            < said.index("smoke: ok") < said.index("\n  --- tiny-plain\n"))

    # --no-smoke: the questions alone
    built.clear()
    seen["models"].clear()
    assert bench._main(["sweep", "--serve", "tiny.gguf", "--plain-only", "--also", "terse",
                        *common, "--no-smoke"]) == 0
    capsys.readouterr()
    assert [_asked_of(c) for c in built] == [3, 3] and seen["models"] == ["tiny.gguf"]


def test_a_smoke_that_fails_ends_the_run_with_exit_1_and_nothing_else_starts(
        monkeypatch, capsys, served):
    """The real server answers nothing: every smoke question fails, the run stops there with
    the reason, and the questions that cost the GPU are never asked."""

    seen = served()
    built = _watching(monkeypatch)
    watched = poolhouse.client.Client

    class Silent(watched):
        def chat(self, messages, tools=None, **_):
            raise RuntimeError("no answer from the server")

    monkeypatch.setattr(poolhouse.client, "Client", Silent)
    common = [a for a in seen["common"] if a != "--no-smoke"]
    assert bench.main(["sweep", "--serve", "tiny.gguf", "--plain-only", "--also", "terse",
                       *common]) == 1
    said = capsys.readouterr()
    assert "selfcheck" not in said.out, "no scripted run goes before the real smoke"
    assert ("error: smoke failed, so the run did not start: tiny smoke: every question "
            "failed -- RuntimeError: no answer from the server") in said.err
    assert seen["models"] == ["tiny.gguf"] and len(built) == 2, "the smoke's clients, no more"
    assert sorted((r["label"], len(r["rows"])) for r in runs(seen["kept"])) == [
        ("tiny-plain", 1), ("tiny-plain-terse", 1)], "the smoke was kept; nothing else ran"
    assert all(r["error"] for one in runs(seen["kept"]) for r in one["rows"])


def test_a_run_on_a_standing_server_smokes_first_and_stops_on_a_failing_smoke(
        monkeypatch, capsys, bench_files, store):

    built = []

    class Watched(Scripted):
        def __init__(self):
            super().__init__()
            built.append(self)

    bench_files.client(Watched)
    graph = bench_files.graph()
    asked = bench_files.questions("who works on compilers?", "who else?", "and?")
    kept = store
    common = ["--kept", str(kept), "--graph", str(graph), "--questions", str(asked),
              "--client", "fake:client", "--store", ""]
    assert bench._main(["run", "tried", *common]) == 0
    said = capsys.readouterr().out
    assert said.splitlines()[0].startswith("smoke: the same run on 2 question(s) first")
    assert [_asked_of(c) for c in built] == [2, 3]
    assert [len(r["rows"]) for r in runs(kept, "tried")] == [2, 3]
    assert said.index("smoke: ok") < said.index("tried: 3 questions over")

    class Silent(Watched):
        def chat(self, messages, tools=None, **_):
            raise RuntimeError("nothing")

    monkeypatch.setattr(bench, "ask_from", lambda spec: Silent)
    with pytest.raises(bench.SmokeFailed, match="run smoke: every question failed"):
        bench._main(["run", "again", *common])
    assert [len(r["rows"]) for r in runs(kept, "again")] == [2], "the smoke, and no more"


# -- the split: one package, one namespace -------------------------------------------------------

def test_patching_the_package_reaches_every_module(monkeypatch):
    """The package is the one namespace: `bench.runs` patched here is what `read_back` in
    `keep` and `compare` in `show` see, or a test's fake store would be read by nobody."""

    monkeypatch.setattr(bench, "runs",
                        lambda store, label="": [{"key": "k", "label": label, "rows": []}])
    assert keep.read_back("nowhere", ["k"]) == [{"key": "k", "label": "", "rows": []}]
    assert "wall clock" in show.compare("nowhere", "a", "b")


def test_serve_draft_auto_asks_the_one_resolver_and_says_why(monkeypatch, capsys, served):
    """`hub.choose_head` is the resolver every caller shares -- told which binary will
    serve, so a head that borrows is withheld from mainline. The bench had its own, which
    chose a BF16 MTP head for mainline twice (2026-09-01), 87G each time."""

    asked = []

    def fake_choose(model, *, binary=None, **k):
        asked.append((model, binary))
        return hub.Chosen("hf:someone/tiny-GGUF/mtp-tiny.gguf", "",
                                   "shipped beside the weights", False,
                                   "the README says it needs a fork")

    monkeypatch.setattr(hub, "choose_head", fake_choose)
    seen = served()
    assert bench._main(["sweep", "--serve", "tiny.gguf", "--serve-draft", "auto",
                        "--plain-only", *seen["common"]]) == 0
    said = capsys.readouterr().out
    assert asked == [("tiny.gguf", None)], "no --binary means the build find_binary picks"
    assert seen["kwargs"][0]["draft"] == "hf:someone/tiny-GGUF/mtp-tiny.gguf"
    assert "draft head: hf:someone/tiny-GGUF/mtp-tiny.gguf -- shipped beside the weights" in said
    assert "the README says it needs a fork" in said

    # a head withheld: nothing served as the draft, and the reason printed
    asked.clear()
    seen["kwargs"].clear()
    monkeypatch.setattr(hub, "choose_head",
                        lambda model, **k: hub.Chosen("", "", "withheld: mainline", False))
    assert bench._main(["sweep", "--serve", "tiny.gguf", "--serve-draft", "auto",
                        "--plain-only", *seen["common"]]) == 0
    assert "draft head: none -- withheld: mainline" in capsys.readouterr().out
    assert "draft" not in seen["kwargs"][0]


def test_an_embedded_head_serves_with_the_speculative_type_and_no_file(monkeypatch):
    """Qwen3.8-27B ships its nextn layers inside the main GGUF: `--draft embedded` means
    --spec-type draft-mtp and no -md, with the draft length if asked (Adam, 2026-09-02:
    "we need to test the mtp of the newest 27b"). Mutation: drop the EMBEDDED branch."""

    fake = FakeServe()
    monkeypatch.setattr(poolhouse.serve, "serve", fake)
    monkeypatch.setattr(poolhouse.client, "Client", FakeClient.scripted([]))
    monkeypatch.setattr(bench, "measure", lambda ask, questions, **k: [])
    monkeypatch.setattr(bench, "asking", lambda *a, **k: (lambda *x, **y: None))
    monkeypatch.setattr(hub, "located", lambda *a, **k: None)
    monkeypatch.setattr(bench, "footprint", lambda url: {"base_url": url})
    preflight_ok(monkeypatch)
    bare = Config(serving=Serving(model="tiny.gguf"))
    bench.served(bench.drafted_by(bare, bench.EMBEDDED).over(draft_n_max=2),
                 [{"q": "who?", "expect": []}], {"nodes": [], "edges": []})
    spec = fake.leased[-1]
    assert spec.spec_type == "draft-mtp" and not spec.draft and spec.spec_draft_max == 2

    seen = []
    monkeypatch.setattr(bench, "served",
                        lambda config, questions, graph, loading, ways: seen.append(
                            (ways.label, config.serving.draft, config.serving.spec_type,
                             config.serving.draft_n_max, ways.askings)) or [])
    bench.drafts(bare, bench.Heads(["", bench.EMBEDDED], n_max=[2, 8], per_request=True),
                 [{"q": "who?", "expect": []}], {"nodes": [], "edges": []})
    assert [row[:4] for row in seen] == [("draft:none", "", "", None),
                                         ("draft:embedded-mtp", "", "draft-mtp", 8)]
    assert seen[-1][4] == [{"label": "@n2", "spec_draft_max": 2},
                           {"label": "@n8", "spec_draft_max": 8}]

    seen.clear()
    bench.drafts(bare, bench.Heads(["", bench.EMBEDDED], n_max=[2, 8], per_request=False),
                 [{"q": "who?", "expect": []}], {"nodes": [], "edges": []})
    assert [row[:4] for row in seen] == [("draft:none", "", "", None),
                                         ("draft:embedded-mtp@n2", "", "draft-mtp", 2),
                                         ("draft:embedded-mtp@n8", "", "draft-mtp", 8)]


def test_drafts_measures_every_arm_under_the_same_reasoning_budget(bench_files, served, store):
    """A head and no thinking is the serving shape worth measuring together; the budget
    binds at start on every arm, baseline included, and every label says so."""

    seen = served()
    kept = store
    asked = bench_files.questions()
    assert bench._main(["drafts", "tiny.gguf", "--draft", "", "--draft", "mtp-tiny.gguf",
                        "--n-max", "2", "--reasoning-budget", "0", "--smoke",
                        "--kept", str(kept), "--questions", str(asked), "--port", "1"]) == 0
    assert [kw.get("reasoning_budget") for kw in seen["kwargs"]] == [0, 0]
    assert sorted(r["label"] for r in runs(kept)) == ["draft:mtp-tiny@n2-rb0", "draft:none-rb0"]
    assert all(r["server"].get("reasoning_budget") == 0 for r in runs(kept))


def test_sweep_n_max_reaches_the_served_head(bench_files, served, store):

    seen = served()
    kept = store
    asked = bench_files.questions()
    assert bench._main(["sweep", "--serve", "tiny.gguf", "--serve-draft", "mtp-tiny.gguf",
                        "--n-max", "4", "--plain-only", "--smoke", "--kept", str(kept),
                        "--questions", str(asked), "--serve-port", "1"]) == 0
    assert [kw.get("spec_draft_max") for kw in seen["kwargs"]] == [4]


def test_sweep_serve_flags_reach_the_spec_by_field_name(bench_files, served, store):
    """--serve-arg, --serve-mlock, --serve-no-flash-attn, --serve-mmproj: the serving knobs a
    run varies to find out what each is worth, reaching the ServerSpec as its own fields."""

    seen = served()
    kept = store
    asked = bench_files.questions()
    assert bench._main(["sweep", "--serve", "tiny.gguf", "--plain-only", "--smoke",
                        "--serve-arg=--spec-draft-p-min", "--serve-arg=0.5", "--serve-mlock",
                        "--serve-no-flash-attn", "--serve-mmproj", "auto",
                        "--kept", str(kept), "--questions", str(asked), "--serve-port", "1"]) == 0
    kw = seen["kwargs"][0]
    assert kw.get("extra_args") == ("--spec-draft-p-min", "0.5")
    assert bench._main(["sweep", "--serve", "tiny.gguf", "--plain-only", "--smoke",
                        "--label-suffix=-pmin", "--kept", str(kept), "--questions", str(asked),
                        "--serve-port", "1"]) == 0
    assert any(r["label"].endswith("-pmin-plain") or "-pmin" in r["label"] for r in runs(kept))
    assert kw.get("mlock") is True and kw.get("flash_attn") is False
    # 'auto' is resolved to a file beside the weights, or dropped when there is none --
    # the word itself never reaches the server
    assert kw.get("mmproj") != "auto"
    assert serving_fields(type("A", (), {})()) == {}


def test_sweep_serves_a_model_with_the_settings_that_scored_best_and_reports_them(
        monkeypatch, capsys, bench_files, served, store):
    """Adam: 'if a model has a drafting head that speeds it up at some config, always use it
    at that config (be sure to report it).' The profile fills every flag the sweep left
    unset; an explicit flag wins; --no-profile serves bare."""

    measured = record("tiny.gguf", slot_context=4096, cache_type="q8_0",
                      draft="/models/mtp-tiny.gguf", spec_type="draft-mtp", spec_draft_max=4,
                      reasoning_budget=0, extra_args=("-ub", "2048"), batch=True)
    monkeypatch.setattr("poolhouse.serve.profile.profile_for",
                        lambda m, **_: replace(measured, served=str(m)))
    seen = served()
    kept = store
    asked = bench_files.questions()
    assert bench._main(["sweep", "--serve", "tiny.gguf", "--plain-only", "--smoke",
                        "--kept", str(kept), "--questions", str(asked), "--serve-port", "1"]) == 0
    kw = seen["kwargs"][0]
    assert kw.get("draft") == "/models/mtp-tiny.gguf" and kw.get("spec_draft_max") == 4
    assert kw.get("cache_type_k") == "q8_0" and kw.get("reasoning_budget") == 0
    assert kw.get("extra_args") == ("-ub", "2048")
    assert "scored best with" in capsys.readouterr().out
    # explicit flags win, and --no-profile serves bare
    assert bench._main(["sweep", "--serve", "tiny.gguf", "--plain-only", "--smoke", "--n-max", "2",
                        "--serve-kv", "f16", "--kept", str(kept), "--questions", str(asked),
                        "--serve-port", "1"]) == 0
    assert seen["kwargs"][-1].get("spec_draft_max") == 2 and seen["kwargs"][-1].get("cache_type_k") == "f16"
    assert bench._main(["sweep", "--serve", "tiny.gguf", "--plain-only", "--smoke", "--no-profile",
                        "--kept", str(kept), "--questions", str(asked), "--serve-port", "1"]) == 0
    assert not seen["kwargs"][-1].get("draft") and not seen["kwargs"][-1].get("extra_args")


def test_a_profile_naming_a_build_that_is_not_here_is_not_served(tmp_path, monkeypatch):

    monkeypatch.setenv("POOLHOUSE_HOME", str(tmp_path))
    monkeypatch.setattr(poolhouse.serve, "serve", lambda *a, **k: pytest.fail("served"))
    preflight_ok(monkeypatch)
    with pytest.raises(NotLoaded, match="'gone'"), up(
            Config(serving=Serving(model="tiny.gguf", build="gone"))):
        pytest.fail("a record naming build 'gone' was about to run on another binary")
