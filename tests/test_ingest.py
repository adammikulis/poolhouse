"""Documents into a graph: the schema, the fold, the gold scorer, resume and status.

The server is a real HTTP server on a canned socket, answering scripted JSON the extraction path must parse
(so its text is bare, which each body says) -- the same discipline as the rest of the client tests, and the
reason the extraction path is exercised rather than described. It is not a model, and says so.
Every passage, concept and source here is invented; the gold fixture copies the *shape* of a
gold set (passages with triples and aliases) and none of its words.
"""
from __future__ import annotations

import json

import pytest
from test_sources_pdf import a_textbook

from poolhouse import ingest
from poolhouse.contracts import grammar_for
from tests.kit.ingest import EMPTY, LATTICE, a_model, a_reading, a_unit, run

pytest_plugins = ["extras"]
pytestmark = pytest.mark.needs("pymupdf", reason="pymupdf is the test-only PDF writer here (AGPL, opt-in): pip install pymupdf")


# -- the contract ---------------------------------------------------------------------------


def test_the_document_schema_compiles_to_a_grammar():
    """A schema a grammar cannot be built from is one no constrained decode can hold to."""
    text = grammar_for(ingest.schema())
    assert "root ::=" in text and "concepts" in text


def test_the_schema_takes_a_verb_and_a_kind_the_model_coined_and_refuses_another_shape():
    """A book states relations the core nineteen have no word for. The shape is the fence,
    not the list."""
    jsonschema = pytest.importorskip("jsonschema", reason="pip install jsonschema")
    validate, ValidationError = jsonschema.validate, jsonschema.ValidationError
    schema = ingest.schema()

    validate(LATTICE, schema)
    validate(EMPTY, schema)

    coined = json.loads(json.dumps(LATTICE))
    coined["relations"][0]["rel"] = "sits_inside"
    coined["concepts"][0]["kind"] = "lattice_part"
    validate(coined, schema)

    for wrong in ("Sits_Inside", "sits inside", "sits-inside", "_sits", "sits__inside",
                  "s", "sits_inside" * 8):
        bad = json.loads(json.dumps(LATTICE))
        bad["relations"][0]["rel"] = wrong
        with pytest.raises(ValidationError):
            validate(bad, schema)
        bad = json.loads(json.dumps(LATTICE))
        bad["concepts"][0]["kind"] = wrong
        with pytest.raises(ValidationError):
            validate(bad, schema)

    extra = json.loads(json.dumps(LATTICE))
    extra["concepts"][0]["colour"] = "blue"
    with pytest.raises(ValidationError):
        validate(extra, schema)


def test_core_only_fences_the_verbs_and_the_kinds_back_to_the_core_lists():
    jsonschema = pytest.importorskip("jsonschema", reason="pip install jsonschema")
    validate, ValidationError = jsonschema.validate, jsonschema.ValidationError
    schema = ingest.schema(core_only=True)

    validate(LATTICE, schema)
    assert ingest.closed(schema) and not ingest.closed(ingest.schema())
    assert ingest.fenced(schema) == set(ingest.VERBS)
    assert ingest.fenced(ingest.schema()) == set(), "an open shape fences nothing"

    coined = json.loads(json.dumps(LATTICE))
    coined["relations"][0]["rel"] = "sits_inside"
    with pytest.raises(ValidationError):
        validate(coined, schema)

    other = json.loads(json.dumps(LATTICE))
    other["concepts"][0]["kind"] = "lattice_part"
    with pytest.raises(ValidationError):
        validate(other, schema)

    assert "root" in grammar_for(schema), "and the grammar builder takes the fenced one"


def test_the_vague_predicates_are_one_shared_list_and_not_a_refusal():
    """The reader and the import read one list. It marks and it reports; it never fences
    the decode, because a passage that hedges is read as it hedges -- epidemiology says
    'associated with' to avoid claiming cause."""
    from poolhouse.contracts import load

    held = load("vague-predicates.json")
    assert set(held["predicates"]) == set(ingest.VAGUE)
    assert "associated_with" in ingest.VAGUE and ingest.vague("associated_with")

    shape = ingest.schema()
    validate = pytest.importorskip("jsonschema", reason="pip install jsonschema").validate
    said = json.loads(json.dumps(LATTICE))
    said["relations"][0]["rel"] = "associated_with"
    validate(said, shape), "a hedged relation is still a relation the schema takes"
    named = [w for w in ingest.VAGUE if "_" in w and w in ingest.INSTRUCTIONS]
    assert named == [], f"{named}: a list of forbidden verbs in the prompt is the refusal"
    assert "associated with" in ingest.INSTRUCTIONS, "the hedge is named as one to keep"


def test_the_instructions_ask_for_a_relation_grounded_in_the_passage():
    """A filler edge and an overclaimed one are both failures, and the second is worse."""
    for shape in (ingest.INSTRUCTIONS, ingest.instructions(core_only=True)):
        assert "grounded in the passage's own words" in shape
        assert "write no relation between them" in shape
        assert "keep the hedge" in shape
        assert "a wrong `causes` is worse than no edge at all" in shape


def test_the_instructions_follow_the_shape_the_section_is_read_under():
    """A prompt telling the model to use the schema's verbs and no other, sent with a shape
    that takes any verb, would fence by suggestion alone."""
    unit = a_unit()
    open_turns, _ = ingest.prompt_for(unit)
    closed_turns, _ = ingest.prompt_for(unit, core_only=True)
    assert "and no other" in closed_turns[0]["content"]
    assert "and no other" not in open_turns[0]["content"]
    assert "name the relation the text states" in open_turns[0]["content"]
    for kind, gloss in ingest.CORE_KINDS.items():
        assert f"{kind} -- {gloss}" in open_turns[0]["content"]


def test_the_schema_mirrors_the_message_one_so_the_same_fold_takes_both():
    """`entities.fold_edges` keys on from/rel/to. A document relation named its fields
    differently would need a second reader, and the two would drift."""
    from poolhouse.contracts import load

    relation = ingest.schema()["properties"]["relations"]["items"]["properties"]
    assert set(relation) == set(load("extraction.schema.json")
                                ["properties"]["relations"]["items"]["properties"])


# -- one extraction as a graph ------------------------------------------------------------------


def test_an_extraction_becomes_nodes_and_edges_that_say_where_they_came_from():
    nodes, edges = ingest.build(LATTICE, a_unit(), book_title="Lattice Studies")

    node = nodes["concept:glimmer-node"]
    assert node["kind"] == "structure" and node["label"] == "glimmer node"
    assert node["attrs"]["definition"].startswith("The smallest part")
    assert node["attrs"]["aliases"] == ["node", "glimmer nodes"]
    assert node["attrs"]["defined_in"] == "lattice:1:1.1", "a pointer, resolved by located()"
    assert node["provenance"] == ["lattice:1:1.1"]
    assert not {"chapter", "section", "page", "source"} & set(node["attrs"]), "pointers only"

    assert ("concept:glimmer-node", "part_of", "concept:vault") in edges
    edge = edges[("concept:glimmer-node", "part_of", "concept:vault")]
    assert edge["provenance"] == ["lattice:1:1.1"] and "where" not in edge


def test_a_figure_becomes_a_node_joined_to_what_it_illustrates():
    nodes, edges = ingest.build(LATTICE, a_unit())
    figure = next(n for n in nodes.values() if n["kind"] == "figure")
    assert figure["attrs"]["caption"] == "A glimmer node in cross-section."
    assert (figure["id"], "illustrates", "concept:glimmer-node") in edges
    assert (figure["id"], "illustrates", "concept:vault") in edges


def test_a_key_term_is_a_concept_and_is_marked_as_one():
    nodes, _ = ingest.build(LATTICE, a_unit())
    assert nodes["concept:quickened"]["attrs"]["key_term"] is True
    assert nodes["concept:glimmer-node"]["attrs"]["key_term"] is False


def test_a_relation_naming_the_same_concept_twice_is_dropped():
    said = dict(EMPTY, relations=[{"from": "vault", "rel": "part_of", "to": "vault"}])
    _, edges = ingest.build(said, a_unit())
    assert edges == {}


# -- the fold across two sections ----------------------------------------------------------------


def test_two_sections_naming_the_same_concept_make_one_node_with_both_behind_it():
    first, second = a_unit(), a_unit(section="1.2", section_title="Vaults", first_page=4,
                                     last_page=5)
    reads = [{"unit": first.id, "extracted": LATTICE},
             {"unit": second.id, "extracted": dict(EMPTY, concepts=[
                 {"name": "vault", "kind": "structure", "aliases": [],
                  "definition": "A shell that holds many nodes."}])}]
    graph = ingest.fold_source(reads, {first.id: first, second.id: second})

    vault = next(n for n in graph["nodes"] if n["id"] == "concept:vault")
    assert vault["mentions"] == 4, "named in the relations and the figure of one, and again"
    assert vault["provenance"] == ["lattice:1:1.1", "lattice:1:1.2"]
    assert vault["attrs"]["definition"] == "A shell that holds many nodes."


def test_one_relationship_spelled_twice_is_one_edge():
    """The whole reason `entities.fold` is here: a model coins the relation as it goes."""
    first, second = a_unit(), a_unit(section="1.2", first_page=4, last_page=5)
    reads = [
        {"unit": first.id, "extracted": dict(EMPTY, relations=[
            {"from": "glimmer node", "rel": "part_of", "to": "vault"}])},
        {"unit": second.id, "extracted": dict(EMPTY, relations=[
            {"from": "glimmer node", "rel": "partof", "to": "vault"}])},
    ]
    graph = ingest.fold_source(reads, {first.id: first, second.id: second})

    joined = [e for e in graph["edges"] if e["source"] == "concept:glimmer-node"]
    assert len(joined) == 1 and joined[0]["rel"] == "part_of" and joined[0]["weight"] == 2
    assert joined[0]["provenance"] == ["lattice:1:1.1", "lattice:1:1.2"]
    assert graph["folds"]["relations"], "a fold is on record, not silent"


def test_a_plural_and_its_singular_fold_into_the_name_the_source_uses_more():
    first, second = a_unit(), a_unit(section="1.2", first_page=4, last_page=5)
    reads = [
        {"unit": first.id, "extracted": dict(EMPTY, relations=[
            {"from": "glimmer node", "rel": "part_of", "to": "vault"},
            {"from": "glimmer node", "rel": "requires", "to": "charge"}])},
        {"unit": second.id, "extracted": dict(EMPTY, relations=[
            {"from": "glimmer nodes", "rel": "part_of", "to": "vault"}])},
    ]
    graph = ingest.fold_source(reads, {first.id: first, second.id: second})

    ids = {n["id"] for n in graph["nodes"]}
    assert "concept:glimmer-node" in ids and "concept:glimmer-nodes" not in ids
    kept = next(n for n in graph["nodes"] if n["id"] == "concept:glimmer-node")
    assert "glimmer nodes" in kept["attrs"]["aliases"]


# -- writing a store -------------------------------------------------------------------------------


def test_a_source_is_written_as_a_node_everything_it_holds_hangs_off(tmp_path):
    pytest.importorskip("ladybug", reason="poolhouse[store]")
    from poolhouse.graph.store import GraphStore

    unit = a_unit()
    graph = ingest.fold_source([{"unit": unit.id, "extracted": LATTICE}], {unit.id: unit})
    counts = ingest.write(tmp_path / "sources.ladybug", graph, source="lattice",
                          title="Lattice Studies",
                          docs={"ingest:unit:lattice:1:1.1": {"extracted": LATTICE}})

    assert counts["nodes"] == len(graph["nodes"]) + 1
    with GraphStore(tmp_path / "sources.ladybug", read_only=True) as store:
        labels = {n["id"]: n["label"] for n in store.nodes()}
        assert labels["source:lattice"] == "Lattice Studies"
        assert labels["concept:glimmer-node"] == "glimmer node"
        read_from = list(store.edges("read_from"))
        assert {e["target"] for e in read_from} == {"source:lattice"}
        assert store.get_doc("ingest:unit:lattice:1:1.1")["extracted"] == LATTICE


def test_a_verb_and_a_kind_from_outside_the_core_lists_survive_the_fold_and_the_store(tmp_path):
    """A book's own vocabulary is a finding: which relations and kinds came out of the core
    lists and which the reader named itself reaches the store."""
    pytest.importorskip("ladybug", reason="poolhouse[store]")
    from poolhouse.graph.store import GraphStore

    said = json.loads(json.dumps(LATTICE))
    said["relations"].append({"from": "glimmer node", "rel": "sits_inside", "to": "vault"})
    said["concepts"][1]["kind"] = "lattice_part"
    unit = a_unit()
    graph = ingest.fold_source([{"unit": unit.id, "extracted": said}], {unit.id: unit})

    assert {e["rel"] for e in graph["edges"] if e.get("extension")} == {"sits_inside"}
    assert all("extension" not in e for e in graph["edges"]
               if e["rel"] in ("part_of", "consumes", "illustrates"))
    kinds = {n["label"]: (n["attrs"] or {}).get("extension_kind") for n in graph["nodes"]
             if n["id"].startswith("concept:")}
    assert kinds["vault"] is True and kinds["glimmer node"] is None

    store = tmp_path / "shelf.ladybug"
    ingest.write(store, graph, source="lattice", title="Lattice Studies")
    with GraphStore(store, read_only=True) as held:
        back = {e["rel"]: e.get("extension") for e in held.edges()}
        assert back["sits_inside"] is True
        assert back["part_of"] is None and back["read_from"] is None, \
            "a core verb and the graph's own links are not the book's vocabulary"
        kinds = {n["label"]: (n["attrs"] or {}).get("extension_kind") for n in held.nodes()}
        assert kinds["vault"] is True and kinds["glimmer node"] is None
        assert kinds["Lattice Studies"] is None, "nor is the book itself"


def test_a_kind_a_later_read_takes_from_the_core_list_stops_being_an_extension(tmp_path):
    """The mark is derived from the kind the store ends up holding, never merged into it."""
    pytest.importorskip("ladybug", reason="poolhouse[store]")
    from poolhouse.graph.store import GraphStore

    unit = a_unit()
    coined = json.loads(json.dumps(LATTICE))
    coined["concepts"][1]["kind"] = "lattice_part"
    store = tmp_path / "shelf.ladybug"
    for said in (coined, LATTICE):
        graph = ingest.fold_source([{"unit": unit.id, "extracted": said}], {unit.id: unit})
        ingest.write(store, graph, source="lattice", title="Lattice Studies")
    with GraphStore(store, read_only=True) as held:
        vault = next(n for n in held.nodes() if n["label"] == "vault")
        assert vault["kind"] == "structure"
        assert "extension_kind" not in (vault["attrs"] or {})


def test_a_source_is_read_section_by_section_into_a_store(tmp_path, server, capsys):
    pytest.importorskip("ladybug", reason="poolhouse[store]")
    source, instance, asked = a_reading(tmp_path, server)
    store = tmp_path / "sources.ladybug"

    assert run([source, "--out", str(store), "--base-url", instance.base_url]) == 0
    said = capsys.readouterr().out
    assert len(asked) == 2, "one call per section"
    assert "2 section(s) of 1 source(s)" in said
    done = ingest.Progress(ingest.Progress.beside(store)).state["sources"]["lattice"]["done"]
    assert set(done) == {"lattice:1:1.1", "lattice:2:2.1"}

    from poolhouse.graph.store import GraphStore
    with GraphStore(store, read_only=True) as held:
        assert {n["id"] for n in held.nodes()} >= {"source:lattice", "concept:glimmer-node"}


def test_resume_skips_what_is_already_done_and_asks_the_model_nothing_more(tmp_path, server):
    pytest.importorskip("ladybug", reason="poolhouse[store]")
    source, instance, asked = a_reading(tmp_path, server)
    store = tmp_path / "sources.ladybug"

    run([source, "--out", str(store), "--base-url", instance.base_url])
    assert len(asked) == 2

    run([source, "--out", str(store), "--base-url", instance.base_url, "--resume"])
    assert len(asked) == 2, "a section already read is not read again"

    run([source, "--out", str(store), "--base-url", instance.base_url])
    assert len(asked) == 4, "without --resume the whole source is read again"


def test_resume_still_folds_what_an_earlier_run_extracted(tmp_path, server):
    """A resumed run that folded only the sections it read itself would write a graph
    missing everything the run before it found."""
    pytest.importorskip("ladybug", reason="poolhouse[store]")
    from poolhouse.graph.store import GraphStore

    source, instance, _ = a_reading(tmp_path, server)
    store = tmp_path / "sources.ladybug"
    run([source, "--out", str(store), "--base-url", instance.base_url])
    with GraphStore(store, read_only=True) as held:
        first = {n["id"] for n in held.nodes()}

    run([source, "--out", str(store), "--base-url", instance.base_url, "--resume"])
    with GraphStore(store, read_only=True) as held:
        # every run leaves its own hidden run node; the source's nodes are the same
        assert ({n["id"] for n in held.nodes() if not n["id"].startswith("run:")}
                == {i for i in first if not i.startswith("run:")})


def test_sample_reads_only_the_first_sections(tmp_path, server):
    pytest.importorskip("ladybug", reason="poolhouse[store]")
    source, instance, asked = a_reading(tmp_path, server)
    run([source, "--out", str(tmp_path / "sources.ladybug"), "--base-url", instance.base_url,
         "--sample", "1"])
    assert len(asked) == 1


def test_a_chapter_reads_only_that_chapter(tmp_path, server):
    pytest.importorskip("ladybug", reason="poolhouse[store]")
    source, instance, asked = a_reading(tmp_path, server)
    run([source, "--out", str(tmp_path / "sources.ladybug"), "--base-url", instance.base_url,
         "--chapter", "2"])
    assert len(asked) == 1


def test_status_reports_the_sources_the_sections_and_the_rate(tmp_path, server, capsys):
    pytest.importorskip("ladybug", reason="poolhouse[store]")
    source, instance, _ = a_reading(tmp_path, server)
    store = tmp_path / "sources.ladybug"
    run([source, "--out", str(store), "--base-url", instance.base_url])
    capsys.readouterr()

    assert run(["status", "--out", str(store)]) == 0
    said = capsys.readouterr().out
    assert "2 of 2 sections in 1 source(s)" in said
    assert "lattice" in said and "s/section" in said


def test_status_on_a_store_nothing_was_ingested_into_says_so(tmp_path, capsys):
    assert run(["status", "--out", str(tmp_path / "empty.ladybug")]) == 1
    assert "nothing ingested" in capsys.readouterr().out


def test_a_failed_section_is_recorded_and_the_next_one_is_still_read(tmp_path, server, capsys):
    pytest.importorskip("ladybug", reason="poolhouse[store]")

    def script(prompt):
        return LATTICE if "1.1" in prompt else "not json at all"

    source, instance, asked = a_reading(tmp_path, server, script)
    store = tmp_path / "sources.ladybug"
    assert run([source, "--out", str(store), "--base-url", instance.base_url]) == 0
    assert len(asked) == 2, "the section after the failure was still read"
    assert "1 failed" in capsys.readouterr().out

    progress = ingest.Progress(ingest.Progress.beside(store))
    assert progress.totals()["failed"] == 1


# -- the parser ---------------------------------------------------------------------------------


def test_naming_no_document_and_no_gold_is_an_error(tmp_path, capsys):
    assert run(["--out", str(tmp_path / "store")]) == 2
    assert "name at least one document" in capsys.readouterr().err


def test_reading_a_document_without_a_store_to_write_it_into_is_an_error(tmp_path, capsys):
    assert run([str(tmp_path / "source.pdf")]) == 2
    assert "needs --out STORE" in capsys.readouterr().err


def test_status_without_a_store_is_an_error(capsys):
    assert run(["status"]) == 2
    assert "status needs --out STORE" in capsys.readouterr().err


def test_a_document_that_is_not_there_is_said_and_the_run_still_ends(tmp_path, server, capsys):
    instance, _ = a_model(server, lambda prompt: LATTICE)
    assert run([str(tmp_path / "missing.pdf"), "--out", str(tmp_path / "sources.ladybug"),
                "--base-url", instance.base_url]) == 2
    assert "no such document" in capsys.readouterr().err


def test_the_parser_refuses_an_abbreviated_flag_rather_than_guessing():
    with pytest.raises(SystemExit):
        ingest.parser().parse_args(["source.pdf", "--out", "s", "--resu"])


def test_the_images_go_to_the_model_as_pictures_only_when_asked_for(tmp_path):
    from poolhouse.sources import pdf

    document = pdf.read(a_textbook(tmp_path / "lattice.pdf"), images=True)
    unit = pdf.units(document)[0]

    plain, shown = ingest.prompt_for(unit)
    assert shown == 0 and all(isinstance(t["content"], str) for t in plain)

    seen, shown = ingest.prompt_for(unit, images=True)
    assert shown == 1
    parts = seen[-1]["content"]
    assert [p["type"] for p in parts] == ["text", "image_url"]
    assert parts[1]["image_url"]["url"].startswith("data:image/")


def test_a_section_with_no_rendered_figure_sends_no_picture_and_claims_none(tmp_path):
    from poolhouse.sources import pdf

    unit = pdf.units(pdf.read(a_textbook(tmp_path / "lattice.pdf")))[0]
    turns, shown = ingest.prompt_for(unit, images=True)
    assert shown == 0 and len(turns) == 2


def test_what_a_section_cost_is_kept_call_by_call(tmp_path, server):
    from poolhouse.client import Client
    from poolhouse.sources import pdf

    instance, _ = a_model(server, lambda prompt: LATTICE)
    unit = pdf.units(pdf.read(a_textbook(tmp_path / "lattice.pdf")))[0]
    row = ingest.extract_unit(Client(instance.base_url), unit, ingest.schema())

    assert row.concepts == 3 and row.relations == 2 and row.figures == 1
    assert len(row.calls) == 1 and row.calls[0]["tool"] == "extract"
    assert row.calls[0]["seconds"] >= 0.0 and not row.error


def test_the_core_verbs_and_kinds_are_the_glossed_ones_and_the_instructions_name_each():
    """A core verb without a gloss would be used for whatever the model guessed."""
    assert list(ingest.VERBS) == ingest.core_verbs(ingest.schema())
    assert list(ingest.CORE_KINDS) == ingest.core_kinds(ingest.schema())
    assert ingest.core_verbs(ingest.schema(core_only=True)) == list(ingest.VERBS)
    for verb, gloss in ingest.VERBS.items():
        assert f"{verb} -- {gloss}" in ingest.INSTRUCTIONS
    for kind, gloss in ingest.CORE_KINDS.items():
        assert f"{kind} -- {gloss}" in ingest.INSTRUCTIONS


def test_a_unit_that_failed_is_not_done_so_resume_reads_it_again(tmp_path):
    """Chapter 2 of a biology source lost one unit to a timeout, and --resume would have
    skipped it forever: written down is not the same as finished."""
    progress = ingest.Progress(tmp_path / "sources.progress.json")
    progress.source("velthorne", title="Velthorne", path="v.pdf", sections=2)
    fields = {"source": "velthorne", "chapter": "1", "section": "1.1", "title": "Vault Currents"}
    progress.note("velthorne", ingest.Read(unit="velthorne:1:1.1#0", seconds=1.0, concepts=3,
                                           relations=2, **fields))
    progress.note("velthorne", ingest.Read(unit="velthorne:1:1.1#1", seconds=300.0,
                                           error="ServerUnreachable: timed out", **fields))
    assert progress.done("velthorne", "velthorne:1:1.1#0")
    assert not progress.done("velthorne", "velthorne:1:1.1#1")
    assert progress.totals()["failed"] == 1, "and status still says it failed"


def test_plurals_fold_into_their_singular_and_nothing_else_does():
    from poolhouse.graph.names import plurals

    got = plurals(["acid", "Acids", "hydrogen ion", "hydrogen ions", "species",
                  "base", "bases", "bus", "vertebrae", "Currents"])
    assert got == {"acids": "acid", "hydrogen ions": "hydrogen ion", "bases": "base"}


def test_the_source_fold_joins_a_plural_to_its_singular():
    """acid and acids, each with its own edges, are one concept in the folded source."""
    unit = a_unit()
    reads = [{"unit": unit.id, "extracted": {
        "concepts": [{"name": "acid", "kind": "substance", "definition": "", "aliases": []},
                     {"name": "acids", "kind": "substance", "definition": "", "aliases": []},
                     {"name": "base", "kind": "substance", "definition": "", "aliases": []}],
        "relations": [{"from": "acid", "rel": "contrasts_with", "to": "base"},
                      {"from": "acids", "rel": "produces", "to": "base"}],
        "figures": [], "key_terms": []}}]
    graph = ingest.fold_source(reads, {unit.id: unit}, book_title="Velthorne")
    labels = {n["label"] for n in graph["nodes"] if n["kind"] != "figure"}
    assert "acids" not in labels and "acid" in labels
    sources = {e["source"] for e in graph["edges"]}
    assert "concept:acids" not in sources


def test_a_failed_unit_keeps_the_whole_reply_for_reading_later(monkeypatch):
    """The server cut the reply; the row keeps every character it did write."""
    from poolhouse.client import Client
    from poolhouse.client.chat import Reply

    client = Client("http://127.0.0.1:1")
    half = '{"concepts": [{"name": "Vault Currents", "kind": "concept"}' * 40

    def cut(*a, **k):
        return Reply(content=half, finish_reason="length")

    monkeypatch.setattr(client, "chat", cut)
    row = ingest.extract_unit(client, a_unit(), ingest.schema())
    assert row.error.startswith("ServerError: the reply was cut off")
    assert row.raw == half


def test_a_unit_that_failed_twice_is_left_alone_and_status_says_so(tmp_path, capsys):
    progress = ingest.Progress(ingest.Progress.beside(tmp_path / "sources"))
    progress.source("velthorne", title="Velthorne", path="v.pdf", sections=1)
    fields = {"source": "velthorne", "chapter": "1", "section": "1.1", "title": "Vault Currents"}
    bad = ingest.Read(unit="velthorne:1:1.1#0", seconds=700.0,
                      error="ServerError: the reply was cut off (finish_reason=length)", **fields)
    progress.note("velthorne", bad)
    assert not progress.done("velthorne", bad.unit), "one failure: read it again"
    progress.note("velthorne", bad)
    assert progress.done("velthorne", bad.unit), "two: leave it"
    assert progress.totals()["given_up"] == 1
    ingest.status(tmp_path / "sources")
    assert "given up" in capsys.readouterr().out


def test_the_schema_caps_every_list_so_a_greedy_decode_cannot_circle():
    """One unit wrote 378 relations, 282 of them distinct, until n_predict cut it."""
    from poolhouse.contracts.jsonschema import grammar_for

    shape = ingest.schema()
    for name in ("concepts", "relations", "figures", "key_terms"):
        assert shape["properties"][name].get("maxItems"), name
    assert "root" in grammar_for(shape), "and the grammar builder accepts the caps"


def test_retry_frees_the_units_given_up_on(tmp_path, capsys):
    progress = ingest.Progress(ingest.Progress.beside(tmp_path / "sources"))
    progress.source("velthorne", title="Velthorne", path="v.pdf", sections=1)
    fields = {"source": "velthorne", "chapter": "1", "section": "1.1", "title": "Vault Currents"}
    bad = ingest.Read(unit="velthorne:1:1.1#0", seconds=700.0, error="cut off", **fields)
    progress.note("velthorne", bad)
    progress.note("velthorne", bad)
    assert progress.done("velthorne", bad.unit)
    assert ingest.retry(tmp_path / "sources") == 0
    assert "1 unit(s)" in capsys.readouterr().out
    again = ingest.Progress(ingest.Progress.beside(tmp_path / "sources"))
    assert not again.done("velthorne", bad.unit)
    assert ingest.main(["retry"]) == 2, "retry needs --out"


# -- the files a kill can land in the middle of -----------------------------------------------


def test_a_reads_file_that_cannot_be_written_is_left_as_it_was(tmp_path):
    """A rename is what makes a kill mid-write survivable; a write in place is not."""
    path = tmp_path / "sources.velthorne-open-texts.reads.json"
    ingest._write_json(path, {"velthorne-open-texts:1:1.1": {"unit": "1.1"}})
    before = path.read_text()

    with pytest.raises(TypeError):
        ingest._write_json(path, {"unit": object()})

    assert path.read_text() == before
    assert list(tmp_path.glob("*.part")) == [], "and no half-written file is left behind"


def test_a_reads_file_that_will_not_parse_stops_the_run_rather_than_being_replaced(tmp_path):
    """These files are the only copy of every extraction for their source, and what
    `fold --rebuild` restores a store from. Reading one as nothing meant `_keep_reads`
    started from an empty dict and wrote the current unit over the lot."""
    out = tmp_path / "sources"
    path = ingest.reads_path(out, "velthorne-open-texts")
    damaged = '{"velthorne-open-texts:1:1.1": {"unit": "1.1", "concept'
    path.write_text(damaged, encoding="utf-8")

    with pytest.raises(ingest.Damaged, match="not JSON"):
        ingest._keep_reads(out, "velthorne-open-texts", [{"unit": "9.9"}])

    assert path.read_text(encoding="utf-8") == damaged, "the only copy was overwritten"


def test_a_reads_file_that_is_not_there_is_not_a_damaged_one(tmp_path):
    out = tmp_path / "sources"
    ingest._keep_reads(out, "velthorne-open-texts", [{"unit": "1.1"}])
    assert list(ingest._read_json(ingest.reads_path(out, "velthorne-open-texts"))) == ["1.1"]
