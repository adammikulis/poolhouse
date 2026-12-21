"""What a run is estimated to take, before anything is paid for.

Every fixture here is invented. Nothing reads a real store, a real graph, or a real server.
"""
from __future__ import annotations

import json
from dataclasses import asdict

import pytest
from conftest import scored_rows

import poolhouse.bench as bench
import poolhouse.hub as hub
from poolhouse import jobs
from poolhouse.bench import estimate, history

pytestmark = pytest.mark.usefixtures("bench_context_named")


# -- the estimate, before anything is paid for -----------------------------------------------

def _stamped_run(label, *, model, per_question, at, **server):
    """A kept run as `runs` hands it back, 20 rows of ``per_question`` seconds."""

    rows = [asdict(r) for r in scored_rows(label, questions=20, hits=20,
                                           seconds=per_question * 20)]
    server = {"model": model, "context": 32768, "slots": 1, **server}
    return {"key": f"bench:{label}:{at}", "at": at, "label": label, "server": server,
            "rows": rows}


def _twelve(tmp_path):
    asked = tmp_path / "twelve.jsonl"
    asked.write_text("\n".join(json.dumps({"q": f"q{n}?", "expect": ["person:ada"]})
                               for n in range(12)) + "\n")
    return str(asked)


def test_the_estimate_is_seconds_per_question_from_the_kept_run_at_the_same_context(
        tmp_path, monkeypatch):
    """The newest run of that model at this context, over a newer one at another: a model
    at 8k answers faster than the same model at 32k, and the `ctx` column exists because
    the two are not the same measurement. Times the questions, the askings and a load."""

    monkeypatch.setattr(hub, "located", lambda *a, **k: None)
    kept = [_stamped_run("quill-plain", model="quill.gguf", per_question=65.0, load_s=41.6,
                         at="2026-09-01T12:00:00"),
            _stamped_run("quill-plain", model="quill.gguf", per_question=2.0, context=8192,
                         at="2026-09-01T15:00:00"),
            _stamped_run("lantern-plain", model="lantern.gguf", per_question=9.0,
                         at="2026-09-01T16:00:00")]
    args = bench._parser().parse_args(["sweep", "--serve", "models/quill.gguf", "--also",
                                       "terse", "--questions", _twelve(tmp_path),
                                       "--no-smoke", "--kept", str(tmp_path / "none"),
                                       "--context", "32768"])
    got = estimate(args, kept)
    assert len(got.models) == 1
    one = got.models[0]
    assert (one.questions, one.askings, one.per_question, one.load_s) == (12, 4, 65.0, 41.6)
    assert not one.guessed
    assert one.line() == ("estimate: 53 min (quill 12 q x 4 askings x 65 s/q + load 42 s; "
                          "from quill-plain kept 2026-09-01T12:00:00 at 32k)")
    assert got.seconds == pytest.approx(12 * 4 * 65 + 41.6)
    assert got.over and got.ceiling_min == 30
    assert got.lines()[-1] == "estimate: 53 min in all for 1 model (over the ceiling)"
    assert history.parse_duration(got.lines()[-1].split(":", 1)[1]) == 53 * 60, \
        "what history reads back is the total and nothing added to it"
    assert "over the 30 min ceiling" in got.refusal() and "--yes" not in got.refusal()
    assert "--sample N" in got.refusal() and "POOLHOUSE_BENCH_CEILING" in got.refusal()

    # a real run smokes first: two more questions of every way; a server already up
    # (--on) has no load to pay and is matched by the name its labels start with
    args = bench._parser().parse_args(["sweep", "--serve", "models/quill.gguf", "--on",
                                       "lantern=http://127.0.0.1:1", "--plain-only",
                                       "--questions", _twelve(tmp_path), "--context", "32768"])
    got = estimate(args, kept)
    assert [(m.name, m.questions, m.askings, m.load_s) for m in got.models] == [
        ("quill", 14, 1, 41.6), ("lantern", 14, 1, 0.0)]
    assert got.models[1].per_question == 9.0 and not got.models[1].guessed
    assert got.lines()[-1] == "estimate: 18 min in all for 2 models"


def test_a_model_with_no_run_kept_is_guessed_from_its_weights_and_the_line_says_so(
        tmp_path, monkeypatch):

    monkeypatch.setattr(hub, "located", lambda *a, **k: None)
    sized = tmp_path / "sized.gguf"
    with sized.open("wb") as fh:
        fh.truncate(3_000_000_000)                       # sparse: 3G on paper, no disk
    args = bench._parser().parse_args(["sweep", "--serve", str(sized), "--serve",
                                       "models/absent.gguf", "--plain-only", "--no-smoke",
                                       "--questions", _twelve(tmp_path), "--sample", "4"])
    got = estimate(args, [])
    by_size, unknown = got.models
    assert by_size.guessed and by_size.per_question == pytest.approx(2.1)
    assert by_size.load_s == 30.0 and "a guess from 2.8G of weights" in by_size.line()
    assert unknown.guessed and unknown.per_question == 15.0
    assert unknown.line() == ("estimate: 2 min (absent 4 q x 1 asking x 15 s/q + load 30 s; a "
                              "guess, no run of it kept and no weights on disk to size it by)")
    assert unknown.seconds == 90.0, "and 90 s reads as 2 min, the shape history reads"
    assert got.lines()[-1] == "estimate: 2 min in all for 2 models, 2 guessed with no run kept"
    assert not got.over


def test_every_measuring_subcommand_estimates_its_own_shape(tmp_path, monkeypatch):
    """`drafts` is a load per (head, n-max) and one for the baseline; `concurrent` asks
    conversations times turns; `extract` reads messages, twice with --twice; `run` is one
    way of one server. A --smoke is two questions and is never over the ceiling."""

    monkeypatch.setattr(hub, "located", lambda *a, **k: None)
    parse = bench._parser().parse_args
    heads = estimate(parse(["drafts", "tiny.gguf", "--draft", "mtp-a.gguf", "--draft", "",
                            "--n-max", "4", "--n-max", "8", "--sample", "5"]), [])
    assert [(m.name, m.questions, m.load_s) for m in heads.models] == [
        ("tiny draft:mtp-a@n4", 7, 30.0), ("tiny draft:mtp-a@n8", 7, 30.0),
        ("tiny draft:none", 7, 30.0)]
    talk = estimate(parse(["concurrent", "four-by-three", "--conversations", "4", "--turns",
                           "3", "--no-smoke", "--ceiling", "1"]), [])
    assert [(m.name, m.questions, m.askings, m.load_s) for m in talk.models] == [
        ("four-by-three", 12, 1, 0.0)]
    assert talk.over and talk.ceiling_min == 1.0
    reading = estimate(parse(["extract", "read", "--world", str(tmp_path), "--serve",
                              "tiny.gguf", "--sample", "10", "--twice"]), [])
    assert [(m.name, m.questions, m.askings, m.load_s) for m in reading.models] == [
        ("tiny", 10, 2, 30.0)]
    alone = estimate(parse(["run", "plain", "--client", "fake:client", "--no-smoke",
                            "--questions", _twelve(tmp_path)]), [])
    assert [(m.name, m.questions, m.askings, m.load_s) for m in alone.models] == [
        ("plain", 12, 1, 0.0)]
    smoke = estimate(parse(["sweep", "--serve", "huge.gguf", "--also", "terse", "--also",
                            "rich", "--smoke", "--ceiling", "0.01"]), [])
    assert smoke.models[0].questions == 2 and not smoke.over
    assert smoke.lines()[-1].endswith("(a smoke run, never refused)")
    monkeypatch.setenv("POOLHOUSE_BENCH_CEILING", "0.5")
    assert bench._parser().parse_args(["run", "x"]).ceiling == 0.5


def test_main_refuses_over_the_ceiling_with_exit_5_and_serves_nothing_unless_raised(
        tmp_path, monkeypatch, capsys, served):
    """Adam, 2026-09-02: no more eight-hour tests. The rule is in the tool: over the
    ceiling, said and refused before a download, a lock or a load; a higher --ceiling runs it; a
    --smoke is never refused."""

    seen = served()
    argv = ["sweep", "--serve", "tiny.gguf", "--plain-only", *seen["common"],
            "--ceiling", "0.5"]
    assert bench.main(argv) == 5
    said = capsys.readouterr()
    assert said.out.splitlines()[0].startswith("estimate: 45 s (tiny 1 q x 1 asking x 15 s/q "
                                               "+ load 30 s; a guess")
    assert said.out.splitlines()[1] == ("estimate: 45 s in all for 1 model, 1 guessed with "
                                        "no run kept (over the ceiling)")
    assert said.err.strip() == ("error: estimated 45 s, over the 0.5 min ceiling -- no more "
                                "eight-hour tests. Ask fewer questions (--sample N, --short), "
                                "or raise the ceiling (--ceiling MINUTES, or "
                                "POOLHOUSE_BENCH_CEILING).")
    assert seen["models"] == [], "nothing was loaded"
    assert not (tmp_path / "home" / "measuring.lock").exists(), "the lock was never taken"

    # the environment sets the ceiling when the flag does not
    monkeypatch.setenv("POOLHOUSE_BENCH_CEILING", "0.25")
    assert bench.main([a for a in argv if a not in ("--ceiling", "0.5")]) == 5
    assert "over the 0.25 min ceiling" in capsys.readouterr().err
    assert seen["models"] == []
    monkeypatch.delenv("POOLHOUSE_BENCH_CEILING")
    assert bench.main([a for a in argv if a != "--no-smoke"] + ["--smoke", "--ceiling",
                       "0.01"]) == 0, "a smoke run is never refused"
    assert seen["models"] == ["tiny.gguf"]
    assert "(a smoke run, never refused)" in capsys.readouterr().out

    assert bench.main([*argv[:-1], "100"]) == 0
    assert seen["models"] == ["tiny.gguf", "tiny.gguf"]
    said = capsys.readouterr().out
    # the smoke kept a run of this model, so this estimate was measured, not guessed
    assert "s/q + load 12 s; from tiny-plain kept " in said.splitlines()[0]
    assert "guessed" not in said.splitlines()[1]


def test_a_detached_run_is_estimated_in_the_terminal_and_a_refusal_never_detaches(
        tmp_path, capsys, bench_files):
    """A refusal at the top of a log nobody is watching is not a refusal."""

    argv = ["sweep", "--serve", "models/tiny.gguf", "--plain-only", "--detach", "--no-smoke", "--no-prefetch",
            "--questions", _twelve(tmp_path), "--ceiling", "1"]
    assert bench.main(argv) == 5
    said = capsys.readouterr()
    assert jobs.of_kind("bench") == [] and not (tmp_path / "home" / "measuring.json").exists()
    assert said.out.startswith("estimate: 4 min (tiny 12 q x 1 asking x 15 s/q + load 30 s;")
    assert "over the 1 min ceiling" in said.err

    assert bench.main([*argv[:-1], "60"]) == 0
    said = capsys.readouterr().out
    (job,) = jobs.of_kind("bench")
    assert job.argv[-1] == "60"
    assert said.startswith("estimate: 4 min (tiny") and "measuring in the background" in said
    assert jobs.wait_kind("bench", every=0.05) == 0, "the run it started has no weights to serve: it ends, failed"
    assert jobs.standing(job) == "failed"
