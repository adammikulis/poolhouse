"""The invented lattice textbook, what a scripted model says about it, and the part-read sources the ingest tests start from.

The server is a real HTTP server on a canned socket answering scripted JSON; it is not a model, and says so.
"""

from __future__ import annotations

import json
import sys

from test_sources_pdf import a_textbook

from poolhouse import ingest, jobs
from poolhouse.testing.canned import canned_chat_reply

# What a model is scripted to say about the invented lattice textbook.
LATTICE = {
    "concepts": [
        {"name": "glimmer node", "kind": "structure", "aliases": ["node", "glimmer nodes"],
         "definition": "The smallest part of a lattice that can hold a charge."},
        {"name": "vault", "kind": "structure", "aliases": [], "definition": ""},
        {"name": "vault current", "kind": "process", "aliases": ["current"],
         "definition": "A flow of charge between quickened nodes."},
    ],
    "relations": [
        {"from": "glimmer node", "rel": "part_of", "to": "vault"},
        {"from": "vault current", "rel": "consumes", "to": "charge"},
    ],
    "figures": [
        {"label": "Figure 1.1", "caption": "A glimmer node in cross-section.",
         "shows": "One node with the vault wall around it.",
         "concepts": ["glimmer node", "vault"]},
    ],
    "key_terms": [{"term": "quickened", "definition": "Charged, and passing that charge on."}],
}

EMPTY = {"concepts": [], "relations": [], "figures": [], "key_terms": []}


def a_model(server, script):
    """A server answering every extraction with ``script(prompt)``, counting what it was asked."""
    asked: list[dict] = []

    def handler(method, path, body):
        sent = json.loads(body)
        asked.append(sent)
        prompt = "\n".join(str(m.get("content")) for m in sent.get("messages") or ())
        said = script(prompt)
        # a string is sent verbatim, so a test can script a reply that is not JSON at all
        content = said if isinstance(said, str) else json.dumps(said)
        return canned_chat_reply(content, bare=True)

    return server(handler), asked


def a_unit(**over):
    from poolhouse.sources.pdf import Unit

    fields = {"source": "lattice", "book_title": "Lattice Studies", "chapter": "1",
              "chapter_title": "The Glimmer Cascade", "section": "1.1",
              "section_title": "Glimmer Nodes", "first_page": 2, "last_page": 3,
              "text": "Glimmer nodes sit inside vaults."}
    return Unit(**{**fields, **over})


# The shape of a gold set, with invented passages. Aliases are the point: an extractor that
# writes the singular where the gold writes the plural is right, and a scorer without them
# would report a failure that is not one.
LATTICE_GOLD = {
    "name": "lattice",
    "passages": [
        {"passage_id": "lattice-nodes",
         "source": "Lattice Studies -- The Glimmer Cascade",
         "text": "Glimmer nodes are structures found inside a vault. Each node holds a "
                 "charge, and a quickened node passes that charge to the vault wall.",
         "triples": [
             {"subject": "glimmer node", "predicate": "part_of", "object": "vault",
              "subject_aliases": ["glimmer nodes", "node"],
              "predicate_aliases": ["inside", "located_in"]},
             {"subject": "glimmer node", "predicate": "produces", "object": "charge",
              "subject_aliases": ["glimmer nodes"], "object_aliases": ["a charge"]},
         ]},
        {"passage_id": "lattice-currents",
         "source": "Lattice Studies -- Vault Currents",
         "text": "A vault current runs between quickened nodes and consumes charge.",
         "triples": [
             {"subject": "vault current", "predicate": "consumes", "object": "charge",
              "subject_aliases": ["current"]},
         ]},
    ],
}


def a_gold_file(tmp_path):
    where = tmp_path / "gold.json"
    where.write_text(json.dumps(LATTICE_GOLD))
    return where


def a_reading(tmp_path, server, script=lambda prompt: LATTICE):
    instance, asked = a_model(server, script)
    source = a_textbook(tmp_path / "lattice.pdf")
    return source, instance, asked


def run(argv):
    """`python -m poolhouse.ingest` with these arguments, reaching no embedder."""
    return ingest.main([*argv, "--no-embed"])


def running_ingest(*argv: str, code: str = "import time; time.sleep(60)") -> tuple[jobs.Job, jobs.Run]:
    """A job of kind `ingest` running a real child under its watcher, as a detached run is: ``code`` is what the child runs."""
    job = jobs.save(jobs.Job(kind="ingest", argv=(sys.executable, "-c", code, *argv)))
    return job, jobs.run_detached(job)


def a_read(unit, *, source="velthorne-open-texts", chapter="1", section="1.1",  # noqa: PLR0913 - one row of a reads file
           title="Vault Currents", pages=(2, 3), extracted=None, error=""):
    """One row of a reads file, in the shape the run writes it."""
    return {"unit": unit, "source": source, "chapter": chapter, "section": section,
            "title": title, "pages": list(pages), "seconds": 86.0, "concepts": 0,
            "relations": 0, "figures": 0, "images": 0, "timed_out": False, "error": error,
            "raw": "", "calls": [], "extracted": dict(extracted or {})}


def said(*names, relations=(), figures=(), key_terms=()):
    """An extraction naming ``names`` as concepts and ``relations`` between them."""
    return {"concepts": [{"name": n, "kind": "structure", "definition": f"What a {n} is.",
                          "aliases": []} for n in names],
            "relations": [{"from": a, "rel": r, "to": b} for a, r, b in relations],
            "figures": list(figures), "key_terms": list(key_terms)}


def a_part_read_source(tmp_path, *, slug="velthorne-open-texts", rows=None,  # noqa: PLR0913 - one half-read source
                     title="Velthorne Open Texts", sections=4, store=None):
    """A reads file and a progress file beside a store, as a half-read source leaves them."""
    where = store or (tmp_path / "sources.ladybug")
    rows = rows if rows is not None else [
        a_read(f"{slug}:1:1.1", source=slug,
               extracted=said("vault", "charge", relations=[("vault", "produces", "charge")])),
        a_read(f"{slug}:1:1.2", source=slug, section="1.2", pages=(4, 5),
               extracted=said("vault", "seam wall",
                              relations=[("seam wall", "part_of", "vault")]))]
    ingest._write_json(ingest.reads_path(where, slug), {r["unit"]: r for r in rows})
    progress = ingest.Progress(ingest.Progress.beside(where))
    held = progress.source(slug, title=title, path=f"{slug}.pdf", sections=sections)
    for row in rows:
        held["done"][row["unit"]] = {"seconds": row["seconds"], "error": row["error"],
                                     "attempts": 1}
    progress.save()
    return where


def in_store(where):
    with ingest.Sources(where).store() as held:
        return {n["id"] for n in held.nodes()}
