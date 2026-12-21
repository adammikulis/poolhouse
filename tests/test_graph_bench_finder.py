"""Which look_up a run measured, and the names an answer made up.

Every fixture here is invented. Nothing reads a real store, a real graph, or a real server.
"""
from __future__ import annotations

import json
import pathlib

import pytest

import poolhouse.bench as bench
from poolhouse.asking import Asking
from poolhouse.bench import (
    SHORT,
    _parser,
    asking,
    choices,
    export,
    finding,
    invented_digest,
    missed,
    ranking,
    runs,
    save,
    table,
    unread_named,
)
from poolhouse.bench.askings import asking_from
from poolhouse.bench.measure import found
from poolhouse.graph.store import GraphStore
from tests.kit.bench import (
    TINY,
    Scripted,
    iris,
    tiny_store,
)

pytestmark = pytest.mark.usefixtures("bench_context_named")


def test_finding_names_what_a_run_measured(tmp_path):

    assert finding(None) == "chars"
    assert finding("") == "chars"
    assert finding("some.ladybug") == "words"
    assert finding(tmp_path / "not-there.ladybug", "http://127.0.0.1:8081") == "words", \
        "an embedder and no store to search with it is the word index"


def test_finding_says_meaning_only_when_the_store_holds_vectors(tmp_path):
    """An embedder named on the command line is not a vector search: the store has to hold
    vectors for that model, or `hybrid` reads the word index and the label is a lie."""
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
    """The bench measured character matching for months while the application shipped
    the hybrid -- characters, the word index and vectors fused -- so every ranking it wrote
    ranked a look_up nobody ran. Given a store, the model's look_up is the shipped one."""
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
    """`tools_for(terse=True)` is built here rather than inside converse, so the finder has
    to be handed to it as well or the terse run measures a different look_up again."""
    pytest.importorskip("ladybug", reason="the store needs poolhouse[store]")

    terse = Scripted()
    asking(TINY, store=tiny_store(tmp_path), how=Asking(terse=True))("who?", terse)
    assert "topic:compiler" in terse.told()


def test_a_run_asks_the_way_the_flags_said_and_writes_it_down(
        monkeypatch, capsys, bench_files, store):
    """`--reach` and `--rounds` are on `run` as well as `sweep`, so they have to reach
    `converse` there and stand beside the row that was measured under them."""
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
    assert bench._main(["run", "measured-that-way", "--kept", str(kept),
                        "--graph", str(graph), "--questions", str(asked),
                        "--client", "fake:client", "--no-smoke",
                        "--reach", "8000", "--rounds", "20"]) == 0
    capsys.readouterr()
    assert askings == [Asking(reach=8000, rounds=20)]
    back = {r["label"]: r for r in runs(kept)}
    assert back["measured-that-way"]["asking"]["reach"] == 8000
    assert back["measured-that-way"]["asking"]["rounds"] == 20


def test_a_run_writes_down_which_finder_it_measured(tmp_path, capsys, bench_files, store):
    """Like `ctx`: a run with one finder against a run with another is two measurements,
    and the only way to know later is to write it down now."""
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
    bench._main(["run", "tried", "--kept", str(store),
                 "--graph", str(graph), "--questions", str(asked), "--client", "fake:client",
                 "--store", str(tiny_store(tmp_path)), "--no-smoke"])
    first = capsys.readouterr().out.splitlines()[0]
    assert first.startswith("tried: 1 questions over") and "look_up by words" in first


def test_the_store_prepare_built_is_the_default_once_it_exists(tmp_path, bench_files):
    """A machine that has run `prepare` measures the shipped finder without another flag;
    one that has not is not pointed at a file that is not there."""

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
    # "tried  32k x2  1  -  ..." -- the context field carries a space and `shape` follows
    # `n`, so find is the twelfth word
    assert lines[0].split()[12] == "meaning"
    assert lines[1].split()[11] == "none", "no head drafted on this run"

    missed(runs(store), everything=True)
    said = capsys.readouterr().out
    assert "find meaning" in said and "find -" in said


def test_an_export_and_the_ranking_carry_the_finder(tmp_path, store):

    rows = [iris(f"q{n}?")
            for n in range(SHORT)]
    save(store, rows, server={"graph": invented_digest(), "model": "thing.gguf",
                            "finder": "words"})
    got = json.loads(pathlib.Path(export(runs(store), tmp_path / "o.json")).read_text())
    assert got[0]["finder"] == "words"
    said = ranking(runs(store))
    assert "| find |" in said and "| words |" in said


# -- what F1 cannot see: a name the answer made up ---------------------------------------

NAMED = {
    "nodes": [
        {"id": "person:iris", "kind": "person", "label": "Iris Tamsin", "attrs": {}},
        {"id": "person:otto", "kind": "person", "label": "Otto Brayfield", "attrs": {}},
        {"id": "org:pellard", "kind": "org", "label": "Pellard", "attrs": {}},
        {"id": "person:al", "kind": "person", "label": "Al", "attrs": {}},
    ],
    "edges": [],
}


def test_an_answer_naming_an_entry_that_was_never_read_counts_one():
    """F1 scores what was lit. An answer can light the right people and still name one the
    model never found, read or showed -- a plausible name it made up -- and F1 is none
    the wiser."""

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
                              "ids": ["person:iris"], "read": ["person:iris"], "found": [],
                              "path": [], "why": ""})()

    rows = bench.measure(ask, [{"q": "who?", "expect": ["person:iris"]}], label="t",
                         client=Model(), graph=NAMED)
    assert rows[0].unread == ["Otto Brayfield"] and rows[0].unread_named == 1
    without = bench.measure(ask, [{"q": "who?", "expect": ["person:iris"]}], label="t",
                            client=Model())
    assert without[0].unread_named == 0, "no graph, nothing counted -- not an error"


def test_the_table_the_detail_and_the_ranking_carry_what_was_made_up(tmp_path, capsys, store):

    rows = [iris(f"q{n}?")
            for n in range(SHORT)]
    rows[0].unread, rows[0].unread_named = ["Otto Brayfield"], 1
    rows[1].unread, rows[1].unread_named = ["Pellard", "Otto Brayfield"], 2
    rows[2].unread, rows[2].unread_named = ["Tam Quillon"], 1
    save(store, rows, server={"graph": invented_digest(), "model": "thing.gguf",
                            "finder": "words"})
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
    """Two runs of one model, the same size and the same F1: the one whose answers named
    fewer entries they never read is the more faithful, and its accuracy is the one ranked
    -- however old. A run from before the count was kept has no say in the tie."""

    def run(label, at, made, *, counted=True):
        rows = [{"expected": ["a"], "shown": ["a"] if n < 12 else [], "seconds": 5.0,
                 **({"unread_named": 1 if n < made else 0} if counted else {})}
                for n in range(20)]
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
