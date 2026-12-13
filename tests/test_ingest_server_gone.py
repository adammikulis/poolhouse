"""When the model server goes away mid-sources, the run stops -- it does not write two hundred
failures in a minute, and none of them count against the units."""

import threading
from pathlib import Path

import pytest

from poolhouse import hub, ingest, jobs
from tests.test_ingest import a_reading, running_ingest


def test_an_unreachable_server_is_not_the_units_attempt(tmp_path):
    progress = ingest.Progress(ingest.Progress.beside(tmp_path / "sources"))
    progress.source("velthorne", title="Velthorne", path="v.pdf", sections=1)
    fields = {"source": "velthorne", "chapter": "1", "section": "1.1", "title": "Vault Currents"}
    gone = ingest.Read(unit="velthorne:1:1.1#0", seconds=0.0,
                       error="ServerUnreachable: cannot reach http://127.0.0.1:1", **fields)
    progress.note("velthorne", gone)
    progress.note("velthorne", gone)
    progress.note("velthorne", gone)
    entry = progress.state["sources"]["velthorne"]["done"][gone.unit]
    assert entry["attempts"] == 0 and entry["error"].startswith("ServerUnreachable")
    assert not progress.done("velthorne", gone.unit), "read again on the next --resume"
    assert progress.totals()["given_up"] == 0


def test_the_run_stops_when_its_server_is_gone(tmp_path, server, monkeypatch, capsys):
    source, instance, _ = a_reading(tmp_path, server)
    store = tmp_path / "sources.ladybug"
    seen = []

    def gone(client, unit, shape, **kw):
        seen.append(unit.id)
        return ingest.Read(unit=unit.id, source=unit.source, chapter=unit.chapter,
                           section=unit.section, title=unit.section_title,
                           error="ServerUnreachable: cannot reach it (Connection refused)")

    monkeypatch.setattr(ingest, "extract_unit", gone)
    monkeypatch.setattr(ingest, "_alive", lambda client: False)
    code = ingest.main([source, "--out", str(store), "--base-url", instance.base_url])
    out = capsys.readouterr().out
    assert len(seen) == 1, "one failed unit, then the run stopped"
    assert "went away" in out and "--resume reads on" in out
    assert code == 0
    progress = ingest.Progress(ingest.Progress.beside(store))
    entries = next(iter(progress.state["sources"].values()))["done"]
    assert len(entries) == 1 and next(iter(entries.values()))["attempts"] == 0


def test_detach_records_the_run_as_a_job_of_kind_ingest(tmp_path, monkeypatch, capsys):
    """`detach` stores the job with its argv and starts its run, the log in the ingest home; `stop`, `wait` and `poolhouse job status`
    read it. The run is real: there is no such document, so it ends `failed` at once."""
    monkeypatch.setenv("POOLHOUSE_INGEST_HOME", str(tmp_path / "home"))
    argv = ["source.pdf", "--out", str(tmp_path / "s"), "--detach"]
    assert ingest.main(argv) == 0
    (job,) = jobs.of_kind("ingest")
    command = list(job.argv)
    at = command.index("-m")
    assert command[at:at + 2] == ["-m", "poolhouse.ingest"], "the module, not a shell"
    assert command[at + 2:] == [a for a in argv if a != "--detach"], "the child does not detach again"
    run = jobs.latest(job)
    assert run is not None
    log = Path(run.log)
    assert log.parent == tmp_path / "home" / "logs" and log.is_file()
    assert "detached; the log is" in capsys.readouterr().out
    assert ingest.wait(say=lambda _: None) == 0
    assert jobs.standing(job) == "failed"


def test_a_second_detach_is_refused_while_the_running_job_is_still_ending(tmp_path, monkeypatch, capsys):
    """A run beside one still folding its way out adopted its server and lost it."""
    monkeypatch.setenv("POOLHOUSE_INGEST_HOME", str(tmp_path))
    job, run = running_ingest()
    try:
        assert ingest.main(["source.pdf", "--out", str(tmp_path / "s"), "--detach"]) == 2
        assert "still running or still folding" in capsys.readouterr().err
        assert jobs.of_kind("ingest") == [job]
    finally:
        jobs.stop_run(run, grace_s=5)


def test_wait_blocks_until_the_running_job_has_ended(capsys):
    assert ingest.wait() == 0
    assert "no detached ingest is running" in capsys.readouterr().out
    job, _run = running_ingest(code="import time; time.sleep(2)")
    done = []
    thread = threading.Thread(target=lambda: done.append(ingest.wait(every=1.0)))
    thread.start()
    thread.join(timeout=30)
    assert done == [0] and "has ended" in capsys.readouterr().out
    assert jobs.standing(job) == "done"


def test_a_judged_tidy_refuses_beside_a_live_run(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("POOLHOUSE_INGEST_HOME", str(tmp_path))
    _job, run = running_ingest()
    try:
        assert ingest.main(["tidy", "--out", str(tmp_path / "s"), "--model", "x"]) == 2
        assert "wait` first" in capsys.readouterr().err
    finally:
        jobs.stop_run(run, grace_s=5)


def _leased(monkeypatch):
    """A fake `serve` that records whether its lease was released, on a bare `--model`."""
    import contextlib

    released = []

    class Up:
        base_url = "http://127.0.0.1:8099"

    @contextlib.contextmanager
    def fake_serve(model, manager=None, **lease):
        try:
            yield Up()
        finally:
            released.append(True)

    monkeypatch.setattr("poolhouse.serve.manager.serve", fake_serve)
    monkeypatch.setattr("poolhouse.serve.profile.profile_for", lambda m, **_: None)
    monkeypatch.setattr(hub, "located", lambda *a, **k: Path("x.gguf"))
    return released


def _terminated(*a, **k):
    """What a SIGTERM does mid-call: the handler in place is invoked, not the signal
    delivered, so a handler that is still the default fails the test rather than pytest."""
    import signal

    handler = signal.getsignal(signal.SIGTERM)
    assert callable(handler), "SIGTERM is not turned into Stopped here"
    handler(signal.SIGTERM, None)


def _gold(tmp_path):
    gold = tmp_path / "g.json"
    gold.write_text('{"passages": [{"passage_id": "p", "text": "Vault currents flow.", '
                    '"triples": []}]}')
    return ["--gold", str(gold), "--model", "x"]


def _ask(tmp_path, monkeypatch):
    (tmp_path / "s").mkdir()
    monkeypatch.setattr("poolhouse.ingest.cli.graph_of",
                        lambda out, cite=False: {"nodes": [{"id": "concept:glimmer-node"}],
                                                 "edges": []})
    return ["ask", "--out", str(tmp_path / "s"), "--model", "x", "what flows?"]


def _tidy(tmp_path, monkeypatch):
    monkeypatch.setenv("POOLHOUSE_INGEST_HOME", str(tmp_path))
    monkeypatch.setattr(ingest, "_judge", lambda *a, **k: None)
    return ["tidy", "--out", str(tmp_path / "s"), "--model", "x"]


@pytest.mark.parametrize("path", ["gold", "ask", "tidy"])
def test_a_sigterm_mid_run_releases_the_lease_on_every_path(tmp_path, monkeypatch, capsys,
                                                             path):
    """`tidy --model`, `ask` and `--gold` each hold a lease the way a read does; a stop
    reaching any of them takes the server down with it rather than leaving it up under
    nobody."""
    released = _leased(monkeypatch)
    if path == "gold":
        argv = _gold(tmp_path)
        monkeypatch.setattr("poolhouse.ingest.cli.gold_score", _terminated)
    elif path == "ask":
        argv = _ask(tmp_path, monkeypatch)
        monkeypatch.setattr(ingest, "ask", _terminated)
    else:
        argv = _tidy(tmp_path, monkeypatch)
        monkeypatch.setattr("poolhouse.ingest.cli.hygiene", _terminated)
    assert ingest.main(argv) == 1
    assert released == [True], "the lease was not released"
    assert "stopped" in capsys.readouterr().out
