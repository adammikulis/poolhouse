"""The askings a sweep measures, and detached runs with their status."""

import inspect
import json
import os
import pathlib
import signal
import subprocess
import sys
import time
from argparse import Namespace

import pytest
from conftest import a_row

import poolhouse.bench as bench
import poolhouse.client
import poolhouse.hub as hub
import poolhouse.serve
from poolhouse import jobs
from poolhouse.asking import Asking
from poolhouse.bench import (
    Row,
    _askings,
    _named_in,
    _parser,
    _shown,
    asked_as,
    asking,
    history,
    progress as running,
    runs,
    save,
    underway as recording,
)
from poolhouse.bench.askings import REACH, _askings as askings
from poolhouse.bench.keep import _commit
from poolhouse.bench.progress import _status_line
from poolhouse.bench.run import _stop_on_sigterm
from poolhouse.bench.underway import measuring
from poolhouse.client import Request, Transport
from poolhouse.graph.prompts import TERSE, TIGHT_SHOW_TERSE
from poolhouse.lock import only_one
from poolhouse.serve import Config, Serving
from poolhouse.testing.fakes import FakeServe, fake_serve
from tests.kit.bench import TINY, Scripted, iris, offline_serving, preflight_ok, watch_asking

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
    """Tight is the default, so `--also loose` is the control and `--also tight` is refused."""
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
    """`--also loose` is a second way on one load asked with `tight=False`; the first stays tight"""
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
    """Both askings are handed to `converse`, and the terse set arrives already told."""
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
    """Asking flags are popped before `Client` is built, which does not take them."""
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
    """Two shapes, because they answer two questions."""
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
    """`--also reach` is a second way with a token budget; the first way has none."""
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
    """`reach` is handed to `converse` and to the terse set built here."""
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
    """None of the three changes what the server is told, so they cost one load."""
    askings = _askings(Namespace(also=["batch", "kinds", "summary"], terse=False,
                           temperature=0.0, reach=0))
    assert [w.get("label") for w in askings] == [None, "batch", "kinds", "summary"]
    assert askings[0] == {"terse": False, "temperature": 0.0}, \
        "the first way is what was asked for, unchanged"
    assert askings[1] == {"label": "batch", "terse": False, "batch": True, "temperature": 0.0}
    assert askings[2] == {"label": "kinds", "terse": False, "kinds": True, "temperature": 0.0}
    assert askings[3] == {"label": "summary", "terse": False, "summary": True, "temperature": 0.0}
    for name in ("batch", "kinds", "summary"):
        assert _parser().parse_args(["sweep", "--serve", "x", "--also", name]).also == [name]


@pytest.mark.parametrize("case", [(("batch", "kinds", "summary"), ["--also", "batch", "--also",
    "kinds", "--also", "summary"], [{}, {"batch": True}, {"kinds": True}, {"summary": True}], [
    "tiny-plain", "tiny-plain-batch", "tiny-plain-kinds", "tiny-plain-summary"]), (("single", "few",
    "rounds"), ["--also", "single", "--also", "few", "--rounds", "20"], [{"rounds": 20}, {
    "single": True, "rounds": 20}, {"few": True, "rounds": 20}], ["tiny-plain", "tiny-plain-few",
    "tiny-plain-single"])], ids=["batch-kinds-summary", "single-few-rounds"])
def test_each_asking_reaches_the_serving_seam_and_never_the_client(
        monkeypatch, capsys, served, case):
    """Each asking is its own way on one load, popped before the `Client` is built."""
    fields, flags, expected, labels = case
    seen = served()
    asked = []
    real_asking = bench.asking
    takes = set(inspect.signature(real_asking).parameters)

    def watched(graph, **kw):
        way = kw["how"]
        asked.append({k: getattr(way, k) for k in fields if getattr(way, k)})
        return real_asking(graph, **{k: v for k, v in kw.items() if k in takes})

    monkeypatch.setattr(bench, "asking", watched)
    assert bench._main(["sweep", "--serve", "tiny.gguf", "--plain-only", *flags, *seen["common"]]) == 0
    capsys.readouterr()
    assert asked == expected
    assert sorted(r["label"] for r in runs(seen["kept"])) == labels
    assert seen["models"] == ["tiny.gguf"], "one load: none of them is about the serving"


    # and the client never saw them: `Scripted` binds against the real `Client`'s signature


def test_batch_kinds_and_summary_reach_converse_on_the_asking(reached):
    """`Asking.summary` (a tool) is never confused with `converse`'s rolling `summary` text."""
    asking(TINY)("who?", Scripted())
    way = reached["asking"]
    assert not (way.batch or way.kinds or way.summary), "asked for none of them, sent none of them"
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


# -- one entry at a time, three tools, and how many turns

def test_single_and_few_are_ways_and_rounds_rides_on_every_one_of_them():
    askings = _askings(Namespace(also=["batch", "single", "few"], terse=False,
                           temperature=0.0, reach=0, rounds=0))
    assert [w.get("label") for w in askings] == [None, "batch", "single", "few"]
    assert askings[2] == {"label": "single", "terse": False, "single": True, "temperature": 0.0}
    assert askings[3] == {"label": "few", "terse": False, "few": True, "temperature": 0.0}
    for name in ("single", "few"):
        assert _parser().parse_args(["sweep", "--serve", "x", "--also", name]).also == [name]
    # `--rounds N` is not a way of its own: every way's questions may spend it
    every = _askings(Namespace(also=["single", "few"], terse=False, temperature=0.0,
                            reach=0, rounds=20))
    assert all(w.get("rounds") == 20 for w in every)
    assert all("rounds" not in w for w in askings), "and absent when nobody asked"
    assert _parser().parse_args(["sweep", "--serve", "x", "--rounds", "20"]).rounds == 20
    assert _parser().parse_args(["run", "a-label", "--rounds", "6"]).rounds == 6


def test_single_few_and_rounds_reach_converse_and_are_absent_without_one(reached):
    """The asking record is what a profile is written from, so what was asked has to be in it."""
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
    every = asking(graph, shortlist=12, how=Asking(terse=True, tight=False, rich=True, batch=True,
        kinds=True, summary=True, reach=8000))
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


# -- the measuring subcommands detach themselves -------------------------------------------

def test_detach_runs_the_command_as_a_job_of_kind_bench_in_its_own_group_with_a_log_of_its_own(
        tmp_path, capsys, bench_files):
    """A detached run is a recorded job with its own group and log, so a resume cannot kill it."""
    argv = ["run", "tried", "--detach", "--no-prefetch", "--smoke"]
    assert bench.main(argv) == 0
    (job,) = jobs.of_kind("bench")
    command = list(job.argv)
    at = command.index("-m")        # the interpreter, whatever isolation flags jobs.py gives it
    assert command[0] == sys.executable and command[at:at + 2] == ["-m", "poolhouse.bench"]
    assert command[at + 2:] == [a for a in argv if a != "--detach"]
    assert "-u" in command[:at], "unbuffered, so the log is current while the run goes"
    run = jobs.latest(job)
    assert run is not None and run.process_group == run.pid, "a group of its own: a stop reaches it and what it started, nothing beside it"
    log = pathlib.Path(run.log)
    assert log.parent == tmp_path / "home" / "logs"
    assert log.name.startswith("run-tried-") and log.suffix == ".log"
    assert len(log.stem.split("-")[-1]) == 15                       # YYYYmmddTHHMMSS
    held = json.loads((tmp_path / "home" / "measuring.json").read_text())
    assert held["pid"] == run.pid and held["log"] == str(log)
    assert held["argv"] == [a for a in argv if a != "--detach"]
    assert held["started"]
    said = capsys.readouterr().out
    assert str(log) in said
    assert "python -m poolhouse.bench status" in said and "python -m poolhouse.bench tail -f" in said
    assert "python -m poolhouse.bench stop" in said
    assert jobs.wait_kind("bench", every=0.05) == 0
    assert jobs.standing(job) == "done", "the run it started really measured"
    assert "kept as bench:tried" in log.read_text()


def test_the_log_is_named_after_the_label_or_the_first_model():
    assert _named_in(["run", "with-shortlist", "--smoke"]) == "with-shortlist"
    assert _named_in(["concurrent", "e2b-4x3"]) == "e2b-4x3"
    assert _named_in(["sweep", "--serve", "/m/gemma-tiny.gguf", "--serve", "other"]) == "gemma-tiny"
    assert _named_in(["sweep", "--on", "e4b=http://127.0.0.1:8083"]) == "e4b"
    assert _named_in(["drafts", "hf:someone/tiny/tiny.gguf"]) == "tiny"
    assert _named_in(["sweep"]) == "bench", "nothing to name it after is still a name"


def _measuring(tmp_path, pid, *, log_lines=("first", "second", "third")):
    home = tmp_path / "home"
    (home / "logs").mkdir(parents=True, exist_ok=True)
    log = home / "logs" / "sweep-tiny-20260901T180000.log"
    log.write_text("\n".join(log_lines) + "\n")
    (home / "measuring.json").write_text(json.dumps({"pid": pid, "argv": ["sweep", "--serve",
        "tiny"], "log": str(log), "started": "2026-09-01T18:00:00"}))
    return log


def test_status_says_what_is_measuring_or_that_nothing_is(tmp_path, capsys, bench_files):
    assert bench.main(["status"]) == 0
    assert capsys.readouterr().out.strip() == "nothing is measuring\nserving: nothing"
    _measuring(tmp_path, os.getpid())                     # alive: this very process
    assert bench.main(["status"]) == 0
    said = capsys.readouterr().out
    assert f"since 2026-09-01T18:00:00 (pid {os.getpid()})" in said
    assert "python -m poolhouse.bench sweep --serve tiny" in said
    assert "sweep-tiny-20260901T180000.log" in said
    assert "last: third" in said
    _measuring(tmp_path, 2 ** 22 + 12345)                # a pid nobody has
    assert bench.main(["status"]) == 0, "exit 0 either way"
    said = capsys.readouterr().out
    assert said.startswith("nothing is measuring; the last one")
    assert "has ended" in said and "last: third" in said


def test_tail_prints_the_end_of_the_log_and_follows_until_the_pid_is_gone(
        tmp_path, capsys, bench_files):
    assert bench.main(["tail"]) == 1
    assert "nothing has been detached" in capsys.readouterr().err
    _measuring(tmp_path, 2 ** 22 + 12345, log_lines=("one", "two", "three", "four"))
    assert bench.main(["tail", "-n", "2"]) == 0
    assert capsys.readouterr().out == "three\nfour\n"
    # -f on a measurement that has ended drains what is there and returns
    assert bench.main(["tail", "-n", "1", "-f"]) == 0
    assert capsys.readouterr().out == "four\n"
    # with no measuring.json at all, the latest log under logs/ is the one
    (tmp_path / "home" / "measuring.json").unlink()
    assert bench.main(["tail", "-n", "1"]) == 0
    assert capsys.readouterr().out == "four\n"


def test_stop_signals_the_measuring_pid_and_never_a_name(tmp_path, capsys, bench_files):
    assert bench.main(["stop"]) == 0
    assert capsys.readouterr().out.strip() == "nothing is measuring"
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        _measuring(tmp_path, child.pid)
        assert bench.main(["stop"]) == 0
        said = capsys.readouterr().out
        assert said.startswith(f"stopped pid {child.pid}")
        assert child.wait(timeout=10) != 0, "it was signalled, not left to finish"
    finally:
        if child.poll() is None:
            child.kill()
    assert bench.main(["status"]) == 0
    assert capsys.readouterr().out.startswith("nothing is measuring")


def test_a_measuring_command_takes_sigterm_as_an_exit_so_its_server_comes_down(
        tmp_path, monkeypatch, bench_files, store):
    """`stop` sends SIGTERM."""
    serving = FakeServe()
    def fake_measure(ask, questions, **kw):
        os.kill(os.getpid(), signal.SIGTERM)            # what `stop` does, from inside
        raise AssertionError("SIGTERM should have raised before this")
    monkeypatch.setattr(bench, "measure", fake_measure)
    offline_serving(monkeypatch, serving)
    preflight_ok(monkeypatch)
    graph = bench_files.graph()
    asked = bench_files.questions("who?")
    before = signal.getsignal(signal.SIGTERM)
    with pytest.raises(SystemExit) as left:
        bench.main(["sweep", "--serve", "tiny.gguf", "--plain-only", "--kept", str(store),
            "--graph", str(graph), "--questions", str(asked), "--store", "", "--serve-port", "1"])
    assert left.value.code == 128 + signal.SIGTERM
    assert [str(spec.model) for spec in serving.leased] == ["tiny.gguf"]
    assert len(serving.released) == 1, "the server was taken down on the way out"
    assert signal.getsignal(signal.SIGTERM) is before, "and the handler was put back"
    with only_one(tmp_path / "home" / "measuring.lock", wait=False):
        pass                                             # and the lock was let go


# -- a sweep resumes -------------------------------------------------------------------------

def test_a_resumed_sweep_measures_only_the_way_it_has_not_kept(
        monkeypatch, capsys, bench_files, store):
    """A sweep killed on its third model, re-run with --resume, costs the third model."""
    serving = FakeServe()
    monkeypatch.setattr(bench, "footprint", lambda url: {"base_url": url})
    offline_serving(monkeypatch, serving)
    preflight_ok(monkeypatch)
    graph = bench_files.graph()
    asked = bench_files.questions()
    kept = store
    # two of three askings kept today at this context and slot count, one question each
    row = a_row("who works on compilers?", expected=["topic:compiler"], shown=["topic:compiler"])
    for label in ("tiny-plain", "tiny-plain-terse"):
        row.label = label
        save(kept, [row], server={"context": 32768, "slots": 1})
    # and a stale one for the third: a different question count, so it does not count
    row.label = "tiny-plain-card"
    save(kept, [row, a_row("and?", expected=[], shown=[])], server={"context": 32768, "slots": 1})
    # and a whole model kept, every way of it, which is then never loaded
    for label in ("other-plain", "other-plain-terse", "other-plain-card"):
        row.label = label
        save(kept, [row], server={"context": 32768, "slots": 1})
    argv = ["sweep", "--serve", "tiny.gguf", "--serve", "other.gguf", "--plain-only",
            "--also", "terse", "--also", "card", "--kept", str(kept), "--graph", str(graph),
            "--questions", str(asked), "--store", "", "--serve-port", "1", "--no-smoke"]
    assert bench._main([*argv, "--resume"]) == 0
    said = capsys.readouterr().out
    assert "skipping tiny-plain: kept at" in said
    assert "skipping tiny-plain-terse: kept at" in said
    assert "skipping other-plain: kept at" in said
    assert [str(spec.model) for spec in serving.leased] == ["tiny.gguf"], \
        "the model with a way still to measure, once"
    assert len(runs(kept, "tiny-plain-card")) == 2, "the third way was the only one measured"
    assert len(runs(kept, "tiny-plain")) == 1 and len(runs(kept, "other-plain")) == 1
    # --since after everything kept: nothing counts, and both models are served again
    serving.leased.clear()
    later = time.strftime("%FT%T", time.localtime(time.time() + 3600))
    assert bench._main([*argv, "--resume", "--since", later]) == 0
    assert [str(spec.model) for spec in serving.leased] == ["tiny.gguf", "other.gguf"]
    assert "skipping" not in capsys.readouterr().out
    # and a kept run at another context is another measurement, not this one
    monkeypatch.setattr(bench, "footprint", lambda url: {"base_url": url, "context": 8192,
                                                          "slots": 1})
    already = bench.resumable(kept, questions=1, context=32768, parallel=1)
    assert already("tiny-plain") is not None
    assert bench.resumable(kept, questions=1, context=8192, parallel=1)("tiny-plain") is None
    assert bench.resumable(kept, questions=1, context=65536, parallel=2)("tiny-plain") is None
    assert already("never-run") is None


def test_a_long_label_keeps_its_end_in_the_table():
    """The end of a label names the variant, so it is what survives cutting."""
    assert _shown("gemma-4-E2B-it-plain-terse", 20).endswith("plain-terse")
    assert _shown("short") == "short"


def test_detach_writes_argv_started_and_commit_at_the_top_of_the_log(
        tmp_path, monkeypatch, capsys, bench_files):
    """`history` reads the log's first lines once `measuring.json` has moved on."""
    monkeypatch.setattr(recording, "_commit", lambda root=None: "0f1e2d3 (dirty)")
    argv = ["run", "tried", "--detach", "--no-prefetch", "--smoke", "--also", "terse"]
    assert bench.main(argv) == 0
    capsys.readouterr()
    assert jobs.wait_kind("bench", every=0.05) == 0
    held = json.loads((tmp_path / "home" / "measuring.json").read_text())
    lines = pathlib.Path(held["log"]).read_text().splitlines()    # the run's own record took the lock after this: its commit is the real one
    assert lines[0].startswith("argv: ") and lines[0].endswith("-m poolhouse.bench run tried --no-prefetch --smoke --also terse")
    assert lines[1] == f"started: {held['started']}"
    assert lines[2] == "commit: 0f1e2d3 (dirty)"
    (tmp_path / "home" / "measuring.json").unlink()
    entry = history.history(tmp_path / "home", alive=lambda pid: False)[0]
    assert entry.commit == "0f1e2d3 (dirty)"
    assert entry.argv == [a for a in argv if a != "--detach"]
    assert entry.started == held["started"]
    # no repository to ask: the header has no commit line and the record an empty one
    monkeypatch.setattr(recording, "_commit", lambda root=None: "")
    assert bench.main(["run", "tried", "--detach", "--no-prefetch", "--smoke"]) == 0
    capsys.readouterr()
    assert jobs.wait_kind("bench", every=0.05) == 0
    held = json.loads((tmp_path / "home" / "measuring.json").read_text())
    lines = pathlib.Path(held["log"]).read_text().splitlines()
    assert lines[1] == f"started: {held['started']}" and not lines[2].startswith("commit:")


def test_detach_records_the_job_for_wait_and_status(capsys, bench_files):
    """`wait` blocks on bench jobs without refusing a second `--detach`."""
    argv = ["run", "tried", "--detach", "--no-prefetch", "--smoke"]
    assert bench.main(argv) == 0
    assert bench.main(argv) == 0, "a second detach is not refused: bench queues it behind the measuring lock itself"
    capsys.readouterr()
    first, second = jobs.of_kind("bench")
    assert first.id != second.id and first.argv == second.argv
    assert jobs.latest(first).pid != jobs.latest(second).pid
    assert bench.main(["wait", "--every", "0.05"]) == 0
    assert "has ended" in capsys.readouterr().out
    assert [jobs.standing(first), jobs.standing(second)] == ["done", "done"]


def test_wait_blocks_on_the_running_job_and_says_when_it_has_ended(capsys, bench_files):
    assert bench.main(["wait"]) == 0
    assert "no bench job is running" in capsys.readouterr().out
    job = jobs.save(jobs.Job(kind="bench", argv=(sys.executable, "-c", "import time; time.sleep(0.3)")))
    run = jobs.run_detached(job)
    assert bench.main(["wait", "--every", "0.05"]) == 0
    assert f"the bench job (pid {run.pid}) has ended" in capsys.readouterr().out
    assert jobs.standing(job) == "done"


def test_commit_reads_the_short_sha_and_marks_a_dirty_tree(tmp_path):
    """The sha, `(dirty)` with an uncommitted file, and "" outside a repository."""
    repo = tmp_path / "repo"
    repo.mkdir()
    def git(*words):
        return subprocess.run(["git", "-C", str(repo), "-c", "user.name=quill",
                               "-c", "user.email=quill@invented.example", *words],
                              check=True, capture_output=True, text=True).stdout.strip()
    git("init", "-q")
    git("commit", "-q", "--allow-empty", "-m", "first")
    sha = git("rev-parse", "--short", "HEAD")
    assert _commit(repo) == sha
    (repo / "note.txt").write_text("left over", encoding="utf-8")
    assert _commit(repo) == f"{sha} (dirty)"
    assert _commit(tmp_path / "nowhere") == ""


def test_a_sigterm_says_killed_before_it_raises(capsys):
    """`history` tells a stopped run from a crashed one by that word in its log."""
    with pytest.raises(SystemExit) as left:
        _stop_on_sigterm(signal.SIGTERM, None)
    assert left.value.code == 128 + signal.SIGTERM
    assert capsys.readouterr().out.startswith(history._KILLED)


def test_status_says_what_is_serving_and_what_the_job_kept(tmp_path, monkeypatch, capsys, store):
    """One command answers whether anything benches, what serves and what it kept."""
    row = iris("who welds?")
    bench.save(store, [row])
    # kept since a start before the save: the row is in the table; after it: nothing
    monkeypatch.undo()
    monkeypatch.setattr(running, "serving_lines", lambda: [])
    assert "tried" in running.results_since("2026-01-01T00:00:00", kept=store)
    assert running.results_since("2999-01-01T00:00:00", kept=store) == ""
    assert running.results_since("", kept=store) == ""
    monkeypatch.setattr(running, "measuring", lambda: None)
    monkeypatch.setattr(running, "measuring_file", lambda: tmp_path / "none.json")
    monkeypatch.setattr(running, "results_since",
                        lambda started, kept=None: "run  ctx  n\nwho-welds-row" if started else "")
    monkeypatch.setattr(running, "serving_lines",
                        lambda: ["  :8080  tiny.gguf  32k x2", "  :8082  small.gguf  128k x4"])
    said = running.status()
    assert said.startswith("nothing is measuring")
    assert ":8080  tiny.gguf  32k x2" in said and ":8082  small.gguf" in said
    assert "kept by it:" not in said, "no last job on record, so nothing was kept by one"
    (tmp_path / "none.json").write_text(json.dumps({"started": "2026-01-01T00:00:00", "log": "x"}))
    assert "kept by it:\nrun  ctx  n\nwho-welds-row" in running.status()
    monkeypatch.setattr(running, "serving_lines", lambda: [])
    assert "serving: nothing" in running.status()


def test_show_last_lists_only_the_newest_runs(capsys, store):
    for label in ("first", "second", "third"):
        bench.save(store, [Row(label=label, question="who welds?", expected=["person:iris"],
                               shown=["person:iris"], calls=3, answer_chars=200)])
    assert bench._main(["show", "--kept", str(store), "--last", "1"]) == 0
    said = capsys.readouterr().out
    assert "third" in said and "first" not in said and "second" not in said


def test_a_held_measuring_lock_with_no_record_still_reads_as_measuring(tmp_path, monkeypatch):
    """A machine whose GPU is busy must never read as idle."""
    monkeypatch.setenv("POOLHOUSE_BENCH_HOME", str(tmp_path))
    assert measuring() is None, "no lock, nothing measuring"
    (tmp_path / "measuring.lock").write_text(f"pid {os.getpid()}")
    held = measuring()
    assert held is not None and held["pid"] == os.getpid() and held["lock_only"]
    assert "measuring" in _status_line()
    assert "nothing is measuring" not in _status_line()
    (tmp_path / "measuring.lock").write_text("pid 2147483")   # nobody
    assert measuring() is None, "a lock whose holder has gone is not a measurement"


def test_a_record_beats_the_lock_it_was_written_beside(tmp_path, monkeypatch):
    """The record says what is being asked; the lock only says who."""
    monkeypatch.setenv("POOLHOUSE_BENCH_HOME", str(tmp_path))
    (tmp_path / "measuring.lock").write_text(f"pid {os.getpid()}")
    (tmp_path / "measuring.json").write_text(json.dumps(
        {"pid": os.getpid(), "argv": ["sweep"], "log": "", "started": "", "how": {}}))
    assert measuring()["argv"] == ["sweep"]
    (tmp_path / "measuring.json").write_text(json.dumps(
        {"pid": os.getpid(), "argv": ["sweep"], "ended": True}))
    assert measuring() is None, "its own lock is not another measurement"


@pytest.mark.parametrize("module", ["run", "extract", "estimate"])
def test_a_bench_module_imports_first_in_a_fresh_interpreter(module):
    src = pathlib.Path(__file__).resolve().parent.parent / "src"
    done = subprocess.run([sys.executable, "-c", f"import poolhouse.bench.{module}"],
                          env={**os.environ, "PYTHONPATH": str(src)}, capture_output=True,
                          text=True, timeout=120, check=False)
    assert done.returncode == 0, done.stderr
