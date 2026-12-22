"""Folding a part-read source into the store, the sources view, stopping a run and what `show` and `status` say.

The model is scripted and not a model (`tests/kit/ingest.py`); every passage is invented.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time

import pytest
from test_sources_pdf import a_textbook

from poolhouse import ingest, jobs, procscan
from tests.kit.ingest import (
    LATTICE,
    a_part_read_source,
    a_read,
    a_reading,
    in_store,
    run,
    running_ingest,
    said,
)
from tests.kit.waiting import wait_until

pytest_plugins = ["extras"]
pytestmark = pytest.mark.needs("pymupdf", reason="pymupdf is the test-only PDF writer here (AGPL, opt-in): pip install pymupdf")


# -- stopping a detached run ------------------------------------------------------------


def test_stop_ends_the_running_job_and_says_so_when_there_is_none(capsys):
    assert ingest.stop() == 1
    assert "no detached ingest" in capsys.readouterr().out
    job, run = running_ingest()
    assert ingest.stop() == 0
    assert jobs.standing(job) == "stopped" and not procscan.alive(run.pid, reap=True), "stop waits for it to go"
    assert "--resume" in capsys.readouterr().out


def test_a_run_whose_pid_is_another_process_now_is_never_signalled(tmp_path):
    """A pid a run recorded is reused by an unrelated process once the run has ended: nothing is signalled on the number alone."""
    from poolhouse.ingest.cli import _recorded_alive

    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    job = jobs.save(jobs.Job(kind="ingest", argv=("source.pdf",)))
    jobs.begin(job, pid=child.pid)
    held = job.home / job.id / "runs" / "1.json"
    row = json.loads(held.read_text())
    held.write_text(json.dumps({**row, "process_started": 1.0}))     # the process the run began is long gone: this one began later
    try:
        assert _recorded_alive() == 0
        assert ingest.wait(say=lambda _: None) == 0
        assert ingest.stop(say=lambda _: None) == 1
        assert child.poll() is None, "the unrelated process was left alone"
        assert jobs.standing(job) == "unfinished", "the process the run recorded is gone, so the run is not running"
    finally:
        child.terminate()
        child.wait(timeout=10)


def test_fold_writes_a_part_read_source_into_the_store_and_says_it_is_partial(tmp_path, capsys):
    pytest.importorskip("ladybug", reason="poolhouse[store]")
    store = a_part_read_source(tmp_path)

    assert ingest.main(["fold", "--out", str(store)]) == 0
    line = capsys.readouterr().out.strip()
    assert line.count("\n") == 2 and line.endswith("reads back whole"), \
        "a line for what it did, one for what the hygiene pass kept, and the check"
    assert "Velthorne Open Texts" in line and "2 of 4 units read" in line
    assert "partial" in line
    assert "kept: merged 0 node(s)" in line, "nothing was settled, so nothing is replayed"
    assert in_store(store) >= {"source:velthorne-open-texts", "concept:vault",
                               "concept:seam-wall"}


def test_fold_twice_leaves_the_store_exactly_as_it_was(tmp_path):
    pytest.importorskip("ladybug", reason="poolhouse[store]")
    store = a_part_read_source(tmp_path)
    ingest.fold(store, say=lambda _: None)
    with ingest.Sources(store).store() as held:
        first = (held.nodes(), held.edges())

    ingest.fold(store, say=lambda _: None)
    with ingest.Sources(store).store() as held:
        assert (held.nodes(), held.edges()) == first


def test_a_second_fold_adds_to_the_source_and_only_rebuild_takes_anything_out(tmp_path):
    """Adam: "if the source already exists, it should append new nodes/connect new edges.
    additive." A section re-read into something else adds what it now says; what the
    first fold wrote stays until a person asks for a rebuild."""
    pytest.importorskip("ladybug", reason="poolhouse[store]")
    slug = "velthorne-open-texts"
    store = a_part_read_source(tmp_path)
    ingest.fold(store, say=lambda _: None)
    assert "concept:seam-wall" in in_store(store)

    ingest._write_json(ingest.reads_path(store, slug), {
        f"{slug}:1:1.1": a_read(f"{slug}:1:1.1", source=slug,
                                extracted=said("vault", "flux ring",
                                               relations=[("vault", "produces", "flux ring")]))})
    ingest.fold(store, say=lambda _: None)

    held = in_store(store)
    assert "concept:flux-ring" in held, "added"
    assert {"concept:seam-wall", "concept:charge"} <= held, "and nothing taken out"
    with ingest.Sources(store).store() as store_handle:
        rels = {(e["source"], e["rel"], e["target"]) for e in store_handle.edges()}
    assert ("concept:vault", "produces", "concept:charge") in rels
    assert ("concept:vault", "produces", "concept:flux-ring") in rels

    ingest.fold(store, rebuild=True, say=lambda _: None)
    held = in_store(store)
    assert "concept:flux-ring" in held and "concept:seam-wall" not in held \
        and "concept:charge" not in held, "a rebuild is the full fold from the reads, alone"


def test_a_concept_two_sources_name_survives_one_of_them_being_rebuilt(tmp_path):
    pytest.importorskip("ladybug", reason="poolhouse[store]")
    store = tmp_path / "sources.ladybug"
    a_part_read_source(tmp_path, store=store)
    a_part_read_source(tmp_path, store=store, slug="lattice-studies", title="Lattice Studies",
                     sections=2, rows=[a_read("lattice-studies:1:1.1", source="lattice-studies",
                                              extracted=said("vault", "glimmer node",
                                                             relations=[("glimmer node",
                                                                         "part_of", "vault")]))])
    ingest.fold(store, say=lambda _: None)
    assert {"source:velthorne-open-texts", "source:lattice-studies"} <= in_store(store)

    ingest._write_json(ingest.reads_path(store, "velthorne-open-texts"), {
        "velthorne-open-texts:1:1.1": a_read("velthorne-open-texts:1:1.1",
                                             extracted=said("flux ring"))})
    ingest.fold(store, source="velthorne-open-texts", rebuild=True, say=lambda _: None)

    held = in_store(store)
    assert "concept:vault" in held, "the other source still names it"
    assert "concept:glimmer-node" in held
    with ingest.Sources(store).store() as handle:
        sources = {(e["source"], e["target"]) for e in handle.edges("read_from")}
    assert ("concept:vault", "source:lattice-studies") in sources
    assert ("concept:vault", "source:velthorne-open-texts") not in sources


def test_a_unit_that_failed_contributes_nothing_to_the_fold(tmp_path):
    """What a failed extraction wrote is kept for reading, not for believing."""
    slug = "velthorne-open-texts"
    rows = [a_read(f"{slug}:1:1.1", extracted=said("vault")),
            a_read(f"{slug}:1:1.2", section="1.2", error="ServerError: the reply was cut off",
                   extracted=said("half a concept"))]
    store = a_part_read_source(tmp_path, rows=rows)
    graph = ingest.Sources(store).graph(slug)
    assert {n["id"] for n in graph["nodes"]} == {"concept:vault"}


def test_fold_on_a_store_nothing_was_read_into_says_so(tmp_path, capsys):
    assert ingest.main(["fold", "--out", str(tmp_path / "empty.ladybug")]) == 1
    assert "nothing to fold" in capsys.readouterr().out
    assert ingest.main(["fold"]) == 2


# -- the sources, as an application reads it ----------------------------------------------------


def test_the_sources_view_names_every_one_and_how_much_of_it_is_read(tmp_path):
    store = a_part_read_source(tmp_path)
    a_part_read_source(tmp_path, store=store, slug="lattice-studies", title="Lattice Studies",
                     sections=1, rows=[a_read("lattice-studies:1:1.1", source="lattice-studies",
                                              extracted=said("glimmer node"))])
    sources = {b.slug: b for b in ingest.Sources(store).sources()}

    assert set(sources) == {"velthorne-open-texts", "lattice-studies"}
    partial = sources["velthorne-open-texts"]
    assert (partial.units, partial.read, partial.wanted) == (2, 2, 4)
    assert partial.partial and partial.title == "Velthorne Open Texts"
    assert not sources["lattice-studies"].partial
    assert partial.per_unit == 86.0 and partial.left == 2 * 86.0


def test_a_part_read_source_folds_with_no_store_and_no_pdf(tmp_path):
    store = a_part_read_source(tmp_path)
    graph = ingest.Sources(store).graph("velthorne-open-texts")

    assert {n["id"] for n in graph["nodes"]} == {"concept:vault", "concept:charge",
                                                 "concept:seam-wall"}
    vault = next(n for n in graph["nodes"] if n["id"] == "concept:vault")
    assert vault["provenance"] == ["velthorne-open-texts:1:1.1",
                                   "velthorne-open-texts:1:1.2"]
    assert "page" not in vault["attrs"] and "section" not in vault["attrs"], "pointers only"
    assert not (store.exists() or ingest.Progress.beside(store).with_suffix(".none").exists())


def test_a_unit_read_in_parts_keeps_the_id_its_provenance_names(tmp_path):
    """A section split into parts has a `#2` in its unit id, and rebuilding that id from
    the row's fields would name a unit nothing was read from."""
    row = a_read("velthorne-open-texts:1:1.1#2", pages=(6, 7))
    unit = ingest.unit_of(row)
    assert unit.id == "velthorne-open-texts:1:1.1#2"
    assert unit.where == {"source": "velthorne-open-texts", "chapter": "1", "section": "1.1",
                          "page": 6, "pages": [6, 7],
                          "unit": "velthorne-open-texts:1:1.1#2"}


def test_the_sources_view_opens_the_store_read_only_while_a_writer_has_it_open(tmp_path):
    """An application reads a sources the run is still writing into."""
    pytest.importorskip("ladybug", reason="poolhouse[store]")
    from poolhouse.graph.store import GraphStore

    store = a_part_read_source(tmp_path)
    ingest.fold(store, say=lambda _: None)
    with GraphStore(store) as writer:
        writer.upsert_node({"id": "concept:ward", "kind": "concept", "label": "ward"})
        with ingest.Sources(store).store() as reader:
            assert reader.read_only
            assert "concept:vault" in {n["id"] for n in reader.nodes()}


# -- folding as the run goes ------------------------------------------------------------------


def test_the_store_holds_the_first_chapter_before_the_second_is_read(tmp_path, server,
                                                                    monkeypatch):
    """The whole point: a sources that takes days is answerable while it is being read."""
    pytest.importorskip("ladybug", reason="poolhouse[store]")
    monkeypatch.setattr(ingest, "FOLD_EVERY", 1)
    store = tmp_path / "sources.ladybug"
    seen: list[set] = []

    def script(prompt):
        if "2.1" in prompt:
            seen.append(in_store(store))
        return LATTICE

    source, instance, _ = a_reading(tmp_path, server, script)
    assert run([source, "--out", str(store), "--base-url", instance.base_url]) == 0
    assert seen and "concept:glimmer-node" in seen[0], \
        "chapter 1 was in the store before chapter 2 was asked for"
    assert "figure:lattice:2:2.1:1" not in seen[0], "and chapter 2 was not"


def test_the_progress_file_records_how_far_each_source_is_folded(tmp_path, server):
    pytest.importorskip("ladybug", reason="poolhouse[store]")
    source, instance, _ = a_reading(tmp_path, server)
    store = tmp_path / "sources.ladybug"
    run([source, "--out", str(store), "--base-url", instance.base_url])

    held = json.loads(ingest.Progress.beside(store).read_text())["sources"]["lattice"]
    assert held["folded_at"] == 2 and held["folded_nodes"] > 0 and held["folded_edges"] > 0
    assert held["sections"] == 2, "and no existing key was renamed"
    assert set(held["done"]) == {"lattice:1:1.1", "lattice:2:2.1"}


def test_a_chapter_ends_a_fold_and_a_long_chapter_folds_inside_itself():
    assert not ingest._time_to_fold(ingest.FOLD_EVERY - 1, True), "too soon to pay for one"
    assert ingest._time_to_fold(ingest.FOLD_EVERY, True)
    assert not ingest._time_to_fold(ingest.FOLD_EVERY, False), "no chapter has ended"
    assert ingest._time_to_fold(2 * ingest.FOLD_EVERY, False)


def test_folding_a_few_hundred_units_of_one_source_costs_a_second_or_two(tmp_path):
    """What the interval is chosen from. The fold itself is `entities.fold_names`, which
    grows with the square of the vocabulary; the write grows with the units."""
    pytest.importorskip("ladybug", reason="poolhouse[store]")
    slug = "velthorne-open-texts"
    words = [f"vault {n}" for n in range(120)] + [f"seam {n}" for n in range(120)]
    rows = []
    for n in range(300):
        chapter = str(n // 15 + 1)
        picks = [words[(n * 5 + k) % len(words)] for k in range(5)]
        rows.append(a_read(f"{slug}:{chapter}:{chapter}.{n % 15 + 1}", chapter=chapter,
                           section=f"{chapter}.{n % 15 + 1}", pages=(n * 2, n * 2 + 1),
                           extracted=said(*picks, relations=[
                               (picks[i], "part_of", picks[i + 1]) for i in range(4)])))
    store = a_part_read_source(tmp_path, rows=rows, sections=515)

    began = time.time()
    got = ingest.fold_into(store, slug)
    spent = time.time() - began

    assert got["units"] == 300 and got["nodes"] > 200 and got["partial"]
    assert spent < 20.0, f"a fold of 300 units took {spent:.1f}s"


# -- stopping -----------------------------------------------------------------------------------


def test_a_run_told_to_stop_folds_what_it_read_and_ends_cleanly(tmp_path):
    """SIGTERM mid-source: the unit in flight is lost, the units before it are in the store."""
    pytest.importorskip("ladybug", reason="poolhouse[store]")
    import subprocess
    import threading

    from conftest import REPO

    from poolhouse.testing.canned import Canned, canned_server

    store = tmp_path / "sources.ladybug"
    source = a_textbook(tmp_path / "lattice.pdf")
    second = threading.Event()
    asked: list[dict] = []

    def extracted(body: dict) -> str:
        asked.append(body)
        if len(asked) > 1:
            second.set()
            time.sleep(10)          # long enough for the stop to land inside this unit
        return json.dumps(LATTICE)

    with canned_server(Canned(answer=extracted)) as model, model.unmarked():
        url = model.base_url
        child = subprocess.Popen(
            [sys.executable, "-m", "poolhouse.ingest", source, "--out", str(store),
             "--base-url", url],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            env={**os.environ, "PYTHONPATH": str(REPO / "src"), "PYTHONUNBUFFERED": "1"})
        try:
            assert second.wait(60), "the run reached its second unit"
            child.terminate()
            out = child.communicate(timeout=60)[0].decode()
        finally:
            if child.poll() is None:            # pragma: no cover - only on a hung run
                child.kill()

    assert child.returncode == 0, out
    assert "stopped:" in out and "--resume" in out
    assert "concept:glimmer-node" in in_store(store), "the first unit is in the store"
    assert ingest.Sources(store).source("lattice").folded_at == 1


def test_stop_waits_for_the_run_and_says_the_fold_landed(tmp_path, capsys):
    store = tmp_path / "sources.ladybug"
    a_part_read_source(tmp_path, slug="lattice-studies", title="Lattice Studies", store=store,
                     sections=4, rows=[a_read("lattice-studies:1:1.1", source="lattice-studies",
                                              extracted=said("vault"))])
    folding = (
        "import json, pathlib, signal, sys, time\n"
        "p, ready = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])\n"
        "def landed(*a):\n"
        "    held = json.loads(p.read_text())\n"
        "    held['sources']['lattice-studies']['folded_at'] = 1\n"
        "    p.write_text(json.dumps(held))\n"
        "    sys.exit(0)\n"
        "signal.signal(signal.SIGTERM, landed)\n"
        "ready.write_text('up')\n"
        "time.sleep(60)\n")
    ready = tmp_path / "ready"
    job, run = running_ingest(str(ingest.Progress.beside(store)), str(ready), "source.pdf", "--out", str(store), code=folding)
    try:
        wait_until(ready.is_file, what="the run installed its stop handler")
        assert ingest.stop() == 0
        line = capsys.readouterr().out.strip()
        assert line.count("\n") == 0, "one line for what it did"
        assert "folded lattice-studies at unit 1" in line and "--resume" in line
        assert jobs.standing(job) == "stopped"
    finally:
        jobs.stop_run(run, grace_s=5)


def test_stop_ends_a_run_that_ignores_the_ask_once_the_wait_is_over(tmp_path, capsys):
    deaf = ("import pathlib, signal, sys, time\n"
            "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
            "pathlib.Path(sys.argv[1]).write_text('up')\n"
            "time.sleep(60)\n")
    ready = tmp_path / "ready"
    job, run = running_ingest(str(ready), code=deaf)
    wait_until(ready.is_file, what="the run is ignoring SIGTERM")
    assert ingest.stop(wait=1.0) == 0
    assert not procscan.alive(run.pid, reap=True) and jobs.standing(job) == "stopped", "its group is killed, nothing is left holding the store"


# -- what was read ------------------------------------------------------------------------------


def test_show_prints_the_concepts_the_relations_and_the_folds_of_each_source(tmp_path, capsys):
    slug = "velthorne-open-texts"
    rows = [a_read(f"{slug}:1:1.1", extracted={
        "concepts": [{"name": "vault", "kind": "structure", "aliases": [],
                      "definition": "A shell that holds many nodes."},
                     {"name": "vaults", "kind": "structure", "aliases": [],
                      "definition": ""}],
        "relations": [{"from": "vault", "rel": "produces", "to": "charge"},
                      {"from": "vaults", "rel": "requires", "to": "charge"}],
        "figures": [{"label": "Figure 1.1", "caption": "A vault in cross-section.",
                     "shows": "One vault.", "concepts": ["vault"]}],
        "key_terms": []})]
    store = a_part_read_source(tmp_path, rows=rows)

    assert ingest.main(["show", "--out", str(store)]) == 0
    out = capsys.readouterr().out
    assert "Velthorne Open Texts (velthorne-open-texts): 1 of 4 units read, partial" in out
    assert "1 figure(s)" in out
    assert "vault [structure] -- A shell that holds many nodes." in out
    assert "vault --produces--> charge   p.2" in out and "(velthorne-open-texts:1:1.1)" in out
    assert "read by" in out
    assert "names joined: vaults -> vault" in out


def test_show_takes_one_source_and_a_sample_size(tmp_path, capsys):
    slug = "velthorne-open-texts"
    store = a_part_read_source(tmp_path)
    a_part_read_source(tmp_path, store=store, slug="lattice-studies", title="Lattice Studies",
                     sections=1, rows=[a_read("lattice-studies:1:1.1", source="lattice-studies",
                                              extracted=said("glimmer node"))])

    assert ingest.main(["show", "--out", str(store), "--source", slug, "--sample", "1"]) == 0
    out = capsys.readouterr().out
    assert "Lattice Studies" not in out
    assert "... and 2 more" in out and "... and 1 more" in out


def test_show_on_a_store_nothing_was_read_into_says_so(tmp_path, capsys):
    assert ingest.main(["show", "--out", str(tmp_path / "empty.ladybug")]) == 1
    assert "nothing read into" in capsys.readouterr().out


def test_status_says_what_is_in_the_store_and_how_long_the_rest_will_take(tmp_path, capsys):
    store = a_part_read_source(tmp_path, sections=6)
    assert ingest.status(store) == 0
    out = capsys.readouterr().out
    assert "in store: nothing folded yet" in out
    assert "~6 min left" in out, "four units at the 86 s each this source measured"

    pytest.importorskip("ladybug", reason="poolhouse[store]")
    ingest.fold(store, say=lambda _: None)
    capsys.readouterr()
    ingest.status(store)
    out = capsys.readouterr().out
    assert "folded at unit 2 of 6" in out and "in store: " in out
