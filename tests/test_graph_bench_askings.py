"""The askings a run can be put under, from the flag to `converse`.

Every fixture here is invented. Nothing reads a real store, a real graph, or a real server.
"""
from __future__ import annotations

import inspect
from argparse import Namespace

import pytest

import poolhouse.bench as bench
import poolhouse.client
import poolhouse.hub as hub
import poolhouse.serve
from poolhouse.asking import Asking
from poolhouse.bench import _askings, _parser, asked_as, asking, runs
from poolhouse.bench.askings import REACH, _askings as askings
from poolhouse.client import Request, Transport
from poolhouse.graph.prompts import TERSE, TIGHT_SHOW_TERSE
from poolhouse.serve import Config, Serving
from poolhouse.testing.fakes import fake_serve
from tests.kit.bench import (
    TINY,
    Scripted,
    preflight_ok,
    watch_asking,
)

pytestmark = pytest.mark.usefixtures("bench_context_named")


# -- --also rich --------------------------------------------------------------------------

def test_rich_is_asked_for_the_way_terse_is():


    askings = _askings(Namespace(also=["rich"], terse=False, temperature=0.0))
    assert askings[1]["label"] == "rich" and askings[1]["rich"] is True
    assert askings[1]["temperature"] == 0.0, "the run's sampling, as terse carries it"
    assert "rich" not in askings[0], "the first way is what was asked for, unchanged"


def test_rich_reaches_converse_on_the_asking(reached):
    """`rich` is a field of `converse`'s `Asking`; this only has to hand the record on."""

    asking(TINY, how=Asking(rich=True))("who?", Scripted())
    assert reached["asking"].rich is True
    reached.clear()
    asking(TINY)("who?", Scripted())
    assert reached["asking"] == Asking(), "asked for nothing, asked the default way"


# -- --also loose: the control, now that tight is the asking ------------------------------

def test_loose_is_asked_for_the_way_rich_is_and_tight_asks_for_nothing_new(capsys):
    """Tight is the default asking, so `--also loose` is the variant worth a second run:
    the old asking, as a control. `--also tight` measures what the first way already does,
    and says so rather than paying for the same run twice."""


    askings = _askings(Namespace(also=["loose"], terse=False, temperature=0.0))
    assert askings[1]["label"] == "loose" and askings[1]["tight"] is False
    assert askings[1]["temperature"] == 0.0, "the run's sampling, as rich carries it"
    assert "tight" not in askings[0], "the first way is what was asked for, unchanged"
    assert _parser().parse_args(["run", "x", "--also", "loose"]).also == ["loose"]

    capsys.readouterr()
    assert _askings(Namespace(also=["tight"], terse=False, temperature=0.0)) == \
        _askings(Namespace(also=[], terse=False, temperature=0.0)), "no second run to pay for"
    said = capsys.readouterr().err
    assert "tight is the default asking now" in said and "--also loose" in said
    assert _parser().parse_args(["run", "x", "--also", "tight"]).also == ["tight"]


def test_also_loose_reaches_the_serving_seam_as_tight_false(monkeypatch, capsys, served):
    """What `--also loose` is *for*: a second way through the same load, labelled `loose`,
    asked with `tight=False` where `served` builds the asking -- while the first way, asked
    for nothing, is the tight default. Mutation: pop `tight` with a False default."""

    seen = served()
    asked_tight = watch_asking(monkeypatch, lambda how: how.tight)
    assert bench._main(["sweep", "--serve", "tiny.gguf", "--plain-only", "--also", "loose",
                        *seen["common"]]) == 0
    capsys.readouterr()
    assert asked_tight == [True, False], "the default way is tight; the control is not"
    assert sorted(r["label"] for r in runs(seen["kept"])) == ["tiny-plain", "tiny-plain-loose"]

    # --also tight asks for nothing more: one way, tight, and a note saying why
    asked_tight.clear()
    assert bench._main(["sweep", "--serve", "tiny.gguf", "--plain-only", "--also", "tight",
                        *seen["common"]]) == 0
    said = capsys.readouterr()
    assert asked_tight == [True]
    assert "tight is the default asking now" in said.err


def test_tight_reaches_converse_on_the_asking(reached):
    """`tight` is a field of `converse`'s `Asking`; this only has to hand the record on --
    both askings, which is the whole of `--also loose` -- and hand the terse set in already
    told, since that set is built here rather than chosen inside."""

    asking(TINY, how=Asking(tight=True))("who?", Scripted())
    assert reached["asking"].tight is True and reached["tools"] is None
    reached.clear()
    asking(TINY, how=Asking(terse=True, tight=True))("who?", Scripted())
    assert reached["asking"].tight is True
    show = next(s for s, _ in reached["tools"] if s["function"]["name"] == "show")
    assert show["function"]["description"] == TIGHT_SHOW_TERSE
    reached.clear()
    asking(TINY)("who?", Scripted())
    assert reached["asking"].tight is True, "asked nothing, asked tight -- that is the asking"
    reached.clear()
    # the control: loose is sent, not left out, or it would arrive as the tight default
    asking(TINY, how=Asking(terse=True, tight=False))("who?", Scripted())
    assert reached["asking"].tight is False
    show = next(s for s, _ in reached["tools"] if s["function"]["name"] == "show")
    assert show["function"]["description"] == TERSE[-1]["function"]["description"]


def test_what_is_about_the_asking_never_reaches_the_client(monkeypatch):
    """`--also rich` and `--also tight` are questions about the asking; the client does not
    take them. `tight` reached Client.__init__ and took an 87G load down with it on
    2026-09-02, after a fake client with **kwargs had let it pass. Mutation: pop after
    Client is built. The strict fake is the runner's own `ScriptedModel`, bound against
    the real `Client.__init__`, so it stays strict as the client changes."""

    built = []

    class Strict(Scripted):
        def __init__(self, base_url, **settings):
            super().__init__(base_url, **settings)
            built.append(base_url)

    with pytest.raises(TypeError, match="nonsense"):
        Strict("http://127.0.0.1:1", nonsense=True)
    Strict("http://127.0.0.1:1", request=Request(n_predict=4, temperature=0.0),
           transport=Transport(timeout=1.0))
    built.clear()

    monkeypatch.setattr(poolhouse.serve, "serve", fake_serve)
    monkeypatch.setattr(poolhouse.client, "Client", Strict)
    monkeypatch.setattr(bench, "measure", lambda ask, questions, **k: [])
    monkeypatch.setattr(bench, "asking", lambda *a, **k: (lambda *x, **y: None))
    monkeypatch.setattr(hub, "located", lambda *a, **k: None)
    monkeypatch.setattr(bench, "footprint", lambda url: {"base_url": url})
    preflight_ok(monkeypatch)
    askings = [{}, {"label": "rich", "rich": True}, {"label": "tight", "tight": True},
            {"label": "reach", "reach": 8000}]
    bench.served(Config(serving=Serving(model="tiny.gguf")), [{"q": "who?", "expect": []}],
                 {"nodes": [], "edges": []}, ways=bench.Ways(askings=askings))
    assert len(built) == 4, "one strict client per way, none refused"


# -- --also reach: fat tool results, for a model that reads faster than it writes ----------

def test_reach_is_a_way_of_its_own_and_also_a_setting_on_every_way(capsys):
    """Two shapes, because they answer two questions. `--also reach` is "would this model
    rather have fewer, fatter results?", which costs a second way through one load.
    `--reach N` is "how fat", which is not a variant at all: it rides on every way asked."""


    askings = _askings(Namespace(also=["reach"], terse=False, temperature=0.0, reach=0))
    assert "reach" not in askings[0], "the first way is what was asked for, unchanged"
    assert askings[1] == {"label": "reach", "terse": False, "reach": REACH, "temperature": 0.0}

    every = _askings(Namespace(also=["loose"], terse=False, temperature=0.0, reach=2500))
    assert [w["reach"] for w in every] == [2500, 2500], "a setting, not a variant"
    both = _askings(Namespace(also=["reach"], terse=False, temperature=0.0, reach=2500))
    assert both[1]["reach"] == 2500, "asked for a size, that is the size measured"

    assert _parser().parse_args(["run", "x", "--also", "reach"]).also == ["reach"]
    assert _parser().parse_args(["run", "x", "--reach", "8000"]).reach == 8000
    assert _parser().parse_args(["run", "x"]).reach == 0, "off unless asked for"


def test_also_reach_reaches_the_serving_seam_as_a_token_budget(monkeypatch, capsys, served):
    """Where `--also reach` has to land: a second way through the same load, labelled
    `reach`, building the asking with a budget in tokens -- while the first way, asked for
    nothing, has none at all. Mutation: default the pop to `REACH` and every run measures
    fat results, including the ones the ranking was written from."""

    seen = served()
    asked_reach = watch_asking(monkeypatch, lambda how: how.reach)
    assert bench._main(["sweep", "--serve", "tiny.gguf", "--plain-only", "--also", "reach",
                        *seen["common"]]) == 0
    capsys.readouterr()
    assert asked_reach == [None, REACH], "the default way has no budget; the way named for it does"
    assert sorted(r["label"] for r in runs(seen["kept"])) == ["tiny-plain", "tiny-plain-reach"]

    asked_reach.clear()
    assert bench._main(["sweep", "--serve", "tiny.gguf", "--plain-only", "--reach", "3000",
                        *seen["common"]]) == 0
    capsys.readouterr()
    assert asked_reach == [3000], "a size on every way, without a second load to pay for"


def test_reach_reaches_converse_on_the_asking_and_is_none_without_one(reached):
    """`reach` is a field of `converse`'s `Asking`; this only has to hand the record on, and
    hand the terse set in already built with it, since that set is built here rather than
    chosen inside."""

    asking(TINY)("who?", Scripted())
    assert reached["asking"].reach is None, "asked for no budget, sent no budget"
    reached.clear()
    asking(TINY, how=Asking(reach=8000))("who?", Scripted())
    assert reached["asking"].reach == 8000
    reached.clear()
    # the terse set is handed in, so it has to be built with the budget too
    asking(TINY, how=Asking(terse=True, reach=8000))("who?", Scripted())
    assert reached["asking"].reach == 8000 and reached["tools"] is not None
    named = [s["function"]["name"] for s, _ in reached["tools"]]
    assert "look_around" in named, "the fat call is on the table wherever the budget is"


# -- batch, kinds and summary: three askings, one load -------------------------------------

def test_the_three_askings_of_2026_09_02_are_ways_and_not_loads():
    """None of the three changes anything the server is told, so measuring all three costs
    one model load and not four -- which is the whole point of `--also`."""


    askings = _askings(Namespace(also=["batch", "kinds", "summary"], terse=False,
                           temperature=0.0, reach=0))
    assert [w.get("label") for w in askings] == [None, "batch", "kinds", "summary"]
    assert askings[0] == {"terse": False, "temperature": 0.0}, \
        "the first way is what was asked for, unchanged"
    assert askings[1] == {"label": "batch", "terse": False, "batch": True, "temperature": 0.0}
    assert askings[2] == {"label": "kinds", "terse": False, "kinds": True, "temperature": 0.0}
    assert askings[3] == {"label": "summary", "terse": False, "summary": True,
                       "temperature": 0.0}
    for name in ("batch", "kinds", "summary"):
        assert _parser().parse_args(["sweep", "--serve", "x", "--also", name]).also == [name]


def test_the_three_askings_reach_the_serving_seam_and_never_the_client(monkeypatch, capsys, served):
    """Where each has to land: another way through the same load, labelled for itself,
    building the asking with its own keyword -- while the way that asked for nothing reaches
    `asking` with exactly the keywords it always had. And popped *before* the `Client` is
    built, which is what `tight` was not: a keyword the client does not take took an 87G
    load down with it.

    `asking` itself forwards these to `converse`; what is asserted here is that `served`
    hands them over and hands over nothing else.
    """


    seen = served()
    asked = []
    real_asking = bench.asking
    takes = set(inspect.signature(real_asking).parameters)

    def watched(graph, **kw):
        way = kw["how"]
        asked.append({k: True for k in ("batch", "kinds", "summary") if getattr(way, k)})
        return real_asking(graph, **{k: v for k, v in kw.items() if k in takes})

    monkeypatch.setattr(bench, "asking", watched)
    assert bench._main(["sweep", "--serve", "tiny.gguf", "--plain-only",
                        "--also", "batch", "--also", "kinds", "--also", "summary",
                        *seen["common"]]) == 0
    capsys.readouterr()
    assert asked == [{}, {"batch": True}, {"kinds": True}, {"summary": True}]
    assert sorted(r["label"] for r in runs(seen["kept"])) == [
        "tiny-plain", "tiny-plain-batch", "tiny-plain-kinds", "tiny-plain-summary"]
    # one load for all four, because none of them is about the serving
    assert seen["models"] == ["tiny.gguf"]


    # and the client never saw them: `Scripted` binds against the real `Client`'s
    # signature, so a keyword it does not take raises there rather than on the GPU


def test_batch_kinds_and_summary_reach_converse_on_the_asking(reached):
    """Three fields of `converse`'s `Asking`; this only has to hand the record on, and hand
    the terse set in already built with the two that change what tools exist.

    `Asking.summary` is the summarise tool; `converse`'s own `summary` keyword is a thread's
    rolling summary and takes text. The two must never be confused."""

    asking(TINY)("who?", Scripted())
    way = reached["asking"]
    assert not (way.batch or way.kinds or way.summary), \
        "asked for none of them, sent none of them"
    assert reached["summary"] is None, "the rolling summary is not the summary tool"

    reached.clear()
    asking(TINY, how=Asking(batch=True, kinds=True, summary=True))("who?", Scripted())
    way = reached["asking"]
    assert (way.batch, way.kinds, way.summary) == (True, True, True)
    assert reached["summary"] is None

    reached.clear()
    asking(TINY, how=Asking(terse=True, batch=True, summary=True))("who?", Scripted())
    named = [s["function"]["name"] for s, _ in reached["tools"]]
    assert "summarise" in named, "the terse set is built here, so it is built with them too"


def test_batch_kinds_and_summary_ride_on_every_way_when_asked():

    args = type("A", (), {"also": ["rich"], "terse": False, "batch": True, "kinds": True,
                          "summary": False, "reach": 0, "temperature": None, "top_p": None,
                          "top_k": None, "min_p": None})()
    got = askings(args)
    assert all(w.get("batch") is True and w.get("kinds") is True for w in got)
    assert all("summary" not in w for w in got)


# -- one entry at a time, three tools, and how many turns ------------------------------------
#
# Two more askings and a ceiling, and they are here because there is no one asking every
# model wants (Adam, 2026-09-02: "some will need more tool calling turns with fewer tools
# per turn, some the other way"). What the bench has to do is measure them against each
# other on one load and write down which won.

def test_single_and_few_are_ways_and_rounds_rides_on_every_one_of_them():


    askings = _askings(Namespace(also=["batch", "single", "few"], terse=False,
                           temperature=0.0, reach=0, rounds=0))
    assert [w.get("label") for w in askings] == [None, "batch", "single", "few"]
    assert askings[2] == {"label": "single", "terse": False, "single": True,
                       "temperature": 0.0}
    assert askings[3] == {"label": "few", "terse": False, "few": True, "temperature": 0.0}
    for name in ("single", "few"):
        assert _parser().parse_args(["sweep", "--serve", "x", "--also", name]).also == [name]

    # `--rounds N` is not a way of its own: it is what every way's questions may spend,
    # exactly as `--reach` is what every way's tool results may carry
    every = _askings(Namespace(also=["single", "few"], terse=False, temperature=0.0,
                            reach=0, rounds=20))
    assert all(w.get("rounds") == 20 for w in every)
    assert all("rounds" not in w for w in askings), "and absent when nobody asked"
    assert _parser().parse_args(["sweep", "--serve", "x", "--rounds", "20"]).rounds == 20
    assert _parser().parse_args(["run", "a-label", "--rounds", "6"]).rounds == 6


def test_single_few_and_rounds_reach_the_serving_seam_and_never_the_client(
        monkeypatch, capsys, served):
    """Where they have to land: another way through the same load, labelled for itself,
    building the asking with its own keyword -- and popped before the `Client` is built,
    which is what `tight` was not."""


    seen = served()
    asked = []
    real_asking = bench.asking
    takes = set(inspect.signature(real_asking).parameters)

    def watched(graph, **kw):
        way = kw["how"]
        asked.append({k: getattr(way, k) for k in ("single", "few", "rounds")
                      if getattr(way, k)})
        return real_asking(graph, **{k: v for k, v in kw.items() if k in takes})

    monkeypatch.setattr(bench, "asking", watched)
    assert bench._main(["sweep", "--serve", "tiny.gguf", "--plain-only",
                        "--also", "single", "--also", "few", "--rounds", "20",
                        *seen["common"]]) == 0
    capsys.readouterr()
    assert asked == [{"rounds": 20}, {"single": True, "rounds": 20},
                     {"few": True, "rounds": 20}]
    assert sorted(r["label"] for r in runs(seen["kept"])) == [
        "tiny-plain", "tiny-plain-few", "tiny-plain-single"]
    assert seen["models"] == ["tiny.gguf"], "one load: none of them is about the serving"


def test_single_few_and_rounds_reach_converse_and_are_absent_without_one(reached):
    """The asking record is what a profile is written from, so what was asked has to be in
    it. Mutation: send them as `False`/`ROUNDS` rather than leaving them out, and a run
    that asked for none is no longer byte for byte the run the ranking was written from."""

    plain = asking(TINY)
    plain("who?", Scripted())
    way = reached["asking"]
    assert not (way.single or way.few or way.rounds), "asked for none, sent none"
    assert not {"single", "few", "rounds"} & set(plain.asking)

    reached.clear()
    ask = asking(TINY, how=Asking(single=True, few=True, rounds=20))
    ask("who?", Scripted())
    way = reached["asking"]
    assert (way.single, way.few, way.rounds) == (True, True, 20)
    assert ask.asking["single"] is True and ask.asking["few"] is True
    assert ask.asking["rounds"] == 20

    reached.clear()
    asking(TINY, how=Asking(terse=True, few=True))("who?", Scripted())
    named = [s["function"]["name"] for s, _ in reached["tools"]]
    assert named == ["look_up", "look_at", "show"], \
        "the terse set is built here, so it is built few too"


def test_asking_records_what_it_handed_converse():
    """`asking` writes down the way it asked, so nothing has to read it off a label."""

    graph = {"nodes": [{"id": "person:iris", "label": "Iris Calloway", "kind": "person"}],
             "edges": []}
    plain = asking(graph)
    assert plain.asking == {"tight": True, "terse": False}
    every = asking(graph, shortlist=12,
                   how=Asking(terse=True, tight=False, rich=True, batch=True, kinds=True,
                              summary=True, reach=8000))
    assert every.asking == {"tight": False, "terse": True, "rich": True, "batch": True,
                            "kinds": True, "summary": True, "reach": 8000, "shortlist": 12}


def test_constrain_ids_rides_on_every_way_and_is_kept_on_the_asking_record(reached):


    assert _parser().parse_args(["sweep", "--serve", "x", "--constrain-ids"]).constrain_ids
    assert not _parser().parse_args(["sweep", "--serve", "x"]).constrain_ids
    args = Namespace(also=["batch"], terse=False, constrain_ids=True, reach=0,
                     temperature=None, top_p=None, top_k=None, min_p=None)
    assert all(w.get("constrain_ids") is True for w in askings(args))
    assert all("constrain_ids" not in w
               for w in _askings(Namespace(also=["batch"], terse=False, temperature=0.0)))

    ask = asking(TINY, how=Asking(constrain_ids=True))
    ask("who?", Scripted())
    assert reached["asking"].constrain_ids is True
    assert ask.asking == {"tight": True, "terse": False, "constrain_ids": True}
    reached.clear()
    plain = asking(TINY)
    plain("who?", Scripted())
    assert not reached["asking"].constrain_ids
    assert "constrain_ids" not in plain.asking
    assert asked_as({"asking": ask.asking}) == "+ids"
    assert asked_as({"asking": plain.asking}) == "tight"
