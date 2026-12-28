"""The gold set, the matching it scores with, and the lease, sampling and lock a run that scores it takes.

The model is scripted and not a model (`tests/kit/ingest.py`), or `serve` is replaced so nothing is loaded.
"""

from __future__ import annotations

import contextlib
import json
from pathlib import Path

import pytest

from poolhouse import hub, ingest
from poolhouse.serve import Config, Serving
from tests.kit.ingest import EMPTY, LATTICE_GOLD, a_gold_file, a_model, a_reading, run

pytest_plugins = ["extras"]
pytestmark = pytest.mark.needs("pymupdf", reason="pymupdf is the test-only PDF writer here (AGPL, opt-in): pip install pymupdf")


def test_a_gold_set_is_read_back_and_an_empty_one_is_refused(tmp_path):
    assert len(ingest.read_gold(a_gold_file(tmp_path))) == 2
    (tmp_path / "none.json").write_text(json.dumps({"passages": []}))
    with pytest.raises(ValueError):
        ingest.read_gold(tmp_path / "none.json")


def test_a_perfect_reading_scores_one_and_names_no_misses(server, tmp_path):
    def script(prompt):
        if "vault current" in prompt:
            return dict(EMPTY, relations=[
                {"from": "vault current", "rel": "consumes", "to": "charge"}])
        return dict(EMPTY, relations=[
            {"from": "glimmer nodes", "rel": "located_in", "to": "vault"},
            {"from": "glimmer node", "rel": "produces", "to": "a charge"}])

    instance, asked = a_model(server, script)
    from poolhouse.client import Client

    scored = ingest.gold_score(Client(instance.base_url), ingest.read_gold(a_gold_file(tmp_path)),
                               ingest.schema())

    assert len(asked) == 2, "every passage goes through the same extraction the run uses"
    assert scored.recall == 1.0 and scored.precision == 1.0 and scored.f1 == 1.0
    assert scored.misses == [] and scored.spurious == []


def test_a_miss_and_an_invention_are_both_counted_and_both_listed(server, tmp_path):
    def script(prompt):
        if "vault current" in prompt:
            return dict(EMPTY, relations=[
                {"from": "vault current", "rel": "regulates", "to": "the lattice"}])
        return dict(EMPTY, relations=[
            {"from": "glimmer node", "rel": "part_of", "to": "vault"}])

    instance, _ = a_model(server, script)
    from poolhouse.client import Client

    scored = ingest.gold_score(Client(instance.base_url), ingest.read_gold(a_gold_file(tmp_path)),
                               ingest.schema())

    assert (scored.wanted, scored.found, scored.matched) == (3, 2, 1)
    assert scored.recall == round(1 / 3, 4) and scored.precision == 0.5
    assert [m["triple"] for m in scored.misses] == [
        "glimmer node produces charge", "vault current consumes charge"]
    assert [m["triple"] for m in scored.spurious] == ["vault current regulates the lattice"]
    assert any("missed" in line for line in ingest.gold_lines(scored))


def test_a_gold_predicate_the_schema_has_no_word_for_is_named_rather_than_hidden(server,
                                                                                  tmp_path):
    """A gold set written before the vocabulary was closed drags recall down for a reason
    that is nothing to do with the model, and nobody can see it from the number alone."""
    older = json.loads(json.dumps(LATTICE_GOLD))
    older["passages"][1]["triples"][0]["predicate"] = "drains"
    older["passages"][1]["triples"][0]["predicate_aliases"] = ["drain"]
    where = tmp_path / "older.json"
    where.write_text(json.dumps(older))

    instance, _ = a_model(server, lambda prompt: EMPTY)
    from poolhouse.client import Client

    scored = ingest.gold_score(Client(instance.base_url), ingest.read_gold(where),
                               ingest.schema(core_only=True))
    assert [m["predicate"] for m in scored.unsayable] == ["drains"]
    assert any("no word for" in line for line in ingest.gold_lines(scored))

    plain = ingest.gold_score(Client(instance.base_url), ingest.read_gold(a_gold_file(tmp_path)),
                              ingest.schema())
    assert plain.unsayable == []


def test_matching_forgives_a_plural_and_an_alias_but_not_a_different_concept():
    assert ingest._same("glimmer nodes", "glimmer node", [])
    assert ingest._same("node", "glimmer node", ["node"])
    assert ingest._same("the vault wall", "vault wall", [])
    assert not ingest._same("vault", "glimmer node", ["node"])


# -- the gold gate, through the command -------------------------------------------------------


def test_gold_through_the_command_prints_the_rates(tmp_path, server, capsys):
    instance, _ = a_model(server, lambda prompt: dict(EMPTY, relations=[
        {"from": "glimmer node", "rel": "part_of", "to": "vault"}]))
    assert run(["--base-url", instance.base_url, "--gold", str(a_gold_file(tmp_path))]) == 0
    assert "recall 33%" in capsys.readouterr().out


def test_core_only_reads_a_section_under_the_core_lists_alone(tmp_path, server, capsys):
    """The two ways of reading, through the command: what the server is sent says which."""
    pytest.importorskip("ladybug", reason="poolhouse[store]")

    def sent_rel(argv):
        source, instance, asked = a_reading(tmp_path, server)
        assert run([source, "--out", str(tmp_path / f"{len(argv)}.ladybug"),
                    "--base-url", instance.base_url, *argv]) == 0
        shape = asked[0]["response_format"]["json_schema"]["schema"]
        return (shape["properties"]["relations"]["items"]["properties"]["rel"],
                shape["properties"]["concepts"]["items"]["properties"]["kind"],
                str(asked[0]["messages"][0]["content"]))

    rel, kind, told = sent_rel(["--core-only"])
    assert rel["enum"] == list(ingest.VERBS) and "pattern" not in rel
    assert kind["enum"] == list(ingest.CORE_KINDS)
    assert "and no other" in told

    rel, kind, told = sent_rel([])
    assert "enum" not in rel and rel["pattern"] and "enum" not in kind
    assert "name the relation the text states" in told


def test_fail_under_is_a_gate(tmp_path, server, capsys):
    instance, _ = a_model(server, lambda prompt: EMPTY)
    argv = ["--base-url", instance.base_url, "--gold", str(a_gold_file(tmp_path))]
    assert run([*argv, "--fail-under", "0.8"]) == 1
    assert run([*argv, "--fail-under", "0.0"]) == 0


def test_a_gold_triple_written_the_other_way_round_is_still_found():
    """`charter created_by orlan vesk` says `orlan vesk authored charter`; the first gold run
    counted that a miss and the predicate unsayable."""
    said = {"from": "Charter of Velthorne", "rel": "created_by", "to": "Orlan Vesk"}
    gold = {"subject": "orlan vesk", "predicate": "authored",
            "object": "charter of velthorne",
            "predicate_aliases": ["author_of", "wrote"]}
    assert ingest._matches(said, gold)
    assert not ingest._matches({**said, "rel": "adopted_by"}, gold), "only its own inverse"
    assert not ingest._matches({"from": "Orlan Vesk", "rel": "created_by",
                                "to": "Charter of Velthorne"}, gold), \
        "created_by the right way round is the wrong fact"


def test_a_coined_verb_that_states_a_core_one_backwards_is_still_found():
    """An open vocabulary lets the model write `veltrose produced_by spindrel` where the
    gold says `spindrel produces veltrose`. Same fact, and the gate counted it a miss."""
    gold = {"subject": "spindrel", "predicate": "produces", "object": "veltrose"}
    assert ingest._matches({"from": "veltrose", "rel": "produced_by", "to": "spindrel"}, gold)
    assert not ingest._matches({"from": "spindrel", "rel": "produced_by", "to": "veltrose"},
                               gold), "the same verb the right way round is the wrong fact"
    assert ingest._matches({"from": "thornwick", "rel": "contains", "to": "amberine"},
                           {"subject": "amberine", "predicate": "part_of",
                            "object": "thornwick"})
    assert not ingest._matches({"from": "veltrose", "rel": "dissolves_in", "to": "spindrel"},
                               gold), "a verb no core one stands behind matches nothing"


def test_every_inverse_names_a_core_verb():
    assert set(ingest.INVERSES) <= set(ingest.core_verbs(ingest.schema()))


def _leased_by_a_gold_run(monkeypatch, tmp_path, *flags, **serving) -> dict:
    """What a `--gold --model` run asked for: ``slots`` from the profile and the ``lease`` `serve` was given, which ends the run."""
    seen: dict = {}

    class Found:
        def config(self, port, slots, resolve=True, n_predict=16384, timeout=300.0):
            seen["slots"] = slots
            return Config(serving=Serving(model="x.gguf", port=port, slots=slots, slot_context=16384, **serving))

        def said(self):
            return "measured"

    def fake_serve(model, manager=None, **lease):
        seen["lease"] = lease
        raise SystemExit(0)

    monkeypatch.setattr("poolhouse.serve.profile.profile_for", lambda m, **_: Found())
    monkeypatch.setattr("poolhouse.serve.profile.said", lambda m: "measured")
    monkeypatch.setattr(hub, "located", lambda *a, **k: Path("x.gguf"))
    monkeypatch.setattr("poolhouse.serve.manager.serve", fake_serve)
    (tmp_path / "g.json").write_text('{"passages": [{"passage_id": "p", "text": "Vault currents flow.", "triples": []}]}')
    with contextlib.suppress(SystemExit):
        ingest.main(["--gold", str(tmp_path / "g.json"), "--model", "x", *flags])
    return seen


def test_extraction_serves_one_slot_with_the_whole_context(monkeypatch, tmp_path):
    """Adam: "we shouldn't be handling parallel requests while extracting ... we should never
    be splitting the GPU like that" -- and measured: two workers averaged 140 s a unit
    against 86 alone. One slot, and --context is all its own."""
    seen = _leased_by_a_gold_run(monkeypatch, tmp_path, "--context", "32768")
    assert seen["slots"] == 1 and seen["lease"]["parallel"] == 1
    assert seen["lease"]["context"] == 32768
    with pytest.raises(SystemExit):
        ingest.parser().parse_args(["source.pdf", "--out", "s", "--workers", "2"])


def test_the_ingest_leases_one_run_and_the_record_reads_the_serving_off_it(monkeypatch,
                                                                          tmp_path):
    """Serving, ceiling, timeout and sampling are one `Config` laid over the model's measured
    profile -- not a lease built in one place and a client built beside it. The record says
    what was actually asked for, so the two can never disagree."""
    import contextlib
    from dataclasses import replace

    from poolhouse.serve.profile import Profile

    measured = Profile(model="kestrel-8B-UD-Q4_K_XL.gguf", slot_context=16384, parallel=4,
                       cache_type="q8_0", sampling={"temperature": 1.0})
    monkeypatch.setattr("poolhouse.serve.profile.profile_for",
                        lambda m, **_: replace(measured, served=str(m)))
    monkeypatch.setattr(hub, "located", lambda *a, **k: Path("kestrel-8B-UD-Q4_K_XL.gguf"))
    seen = {}

    class Up:
        base_url = "http://127.0.0.1:8099"

    @contextlib.contextmanager
    def fake_serve(model, manager=None, **lease):
        seen["model"], seen["lease"] = model, lease
        yield Up()

    monkeypatch.setattr("poolhouse.serve.manager.serve", fake_serve)
    args = ingest.parser().parse_args(
        ["--out", str(tmp_path / "sources"), "--model", "kestrel", "--context", "40000",
         "--per-section", "120", "--n-predict", "999", "--top-k", "20"])

    with ingest._serving(args, say=lambda line: None) as client:
        assert client.base_url == "http://127.0.0.1:8099"
        assert client.request.n_predict == 999 and client.transport.timeout == 120.0
        assert client.request.slot == 0, "one slot, and it is the one used"
        assert client.request.temperature == 0.1, "extraction's own default, not the " \
            "profile's answering temperature"
        assert client.request.top_k == 20, "and the command line laid its own over"

    assert seen["model"] == "kestrel-8B-UD-Q4_K_XL.gguf"
    lease = seen["lease"]
    assert lease["parallel"] == 1, "extraction never splits the GPU, whatever measured"
    assert lease["context"] == 65536, \
        "one slot holding the whole cache the record measured across four"
    assert lease["cache_type_k"] == lease["cache_type_v"] == "q8_0", "from the profile"
    assert (lease["timeout"], lease["cache_reuse"], lease["warmup"]) == (900.0, 256, False)

    said = ingest._serving_said(args)
    assert "context 65536, parallel 1" in said and "kestrel-8B" in said


def test_extraction_defaults_to_a_whisker_of_temperature_over_greedy():
    """No flag given: extraction's own default, not the server's, not a profile's."""
    args = ingest.parser().parse_args(["--out", "s"])
    assert ingest._sampling(args) == {"temperature": 0.1}


def test_a_temperature_flag_replaces_the_default_by_name_alone():
    args = ingest.parser().parse_args(["--out", "s", "--temperature", "1.0"])
    assert ingest._sampling(args) == {"temperature": 1.0}


def test_temperature_zero_also_zeroes_top_p_top_k_and_min_p():
    """Full greedy takes the rest of the surface with it, so nothing left at a server's own
    default -- top_p 0.95, top_k 20, whatever -- can reintroduce sampling."""
    args = ingest.parser().parse_args(["--out", "s", "--temperature", "0"])
    assert ingest._sampling(args) == {"temperature": 0.0, "top_k": 1, "top_p": 1.0,
                                      "min_p": 0.0}


def test_temperature_zero_keeps_a_knob_given_explicitly():
    args = ingest.parser().parse_args(
        ["--out", "s", "--temperature", "0", "--top-p", "0.9"])
    assert ingest._sampling(args) == {"temperature": 0.0, "top_p": 0.9, "top_k": 1,
                                      "min_p": 0.0}


def test_n_max_lengthens_the_profiles_draft_for_the_run(monkeypatch, tmp_path):
    seen = _leased_by_a_gold_run(monkeypatch, tmp_path, "--n-max", "12", draft="mtp.gguf", draft_n_max=4)
    assert seen["lease"]["spec_draft_max"] == 12 and seen["lease"]["draft"] == "mtp.gguf"


def _gold_with_a_fake_model(tmp_path, monkeypatch):
    """A `--gold --model` run whose server is a fake and whose scoring is a no-op."""
    import contextlib

    seen = {}

    class Up:
        base_url = "http://127.0.0.1:8099"

    @contextlib.contextmanager
    def fake_serve(model, manager=None, **lease):
        seen["lease"] = lease
        yield Up()

    monkeypatch.setattr("poolhouse.serve.manager.serve", fake_serve)
    monkeypatch.setattr("poolhouse.serve.profile.profile_for", lambda m, **_: None)
    monkeypatch.setattr(hub, "located", lambda *a, **k: Path("x.gguf"))
    monkeypatch.setattr("poolhouse.ingest.cli.gold_score",
                        lambda *a, **k: ingest.Scored())
    monkeypatch.setattr("poolhouse.ingest.cli.gold_lines", lambda scored: [])
    (tmp_path / "g.json").write_text(
        '{"passages": [{"passage_id": "p", "text": "Vault currents flow.", "triples": []}]}')
    return ["--gold", str(tmp_path / "g.json"), "--model", "x"], seen


def test_the_ingest_takes_the_benchs_measuring_lock_and_never_roams(tmp_path, monkeypatch,
                                                                    capsys):
    """One job on the GPU: the ingest waits on the same lock file the bench takes, says it
    is waiting for the bench, and leases on its own port rather than beside whatever the
    bench left there."""
    import contextlib

    import poolhouse.bench as bench
    import poolhouse.lock

    taken = {}

    @contextlib.contextmanager
    def recording(what, *, wait=True, timeout=0.0, announce=print):
        taken["path"], taken["wait"], taken["announce"] = Path(what), wait, announce
        yield Path(what)

    monkeypatch.setattr(poolhouse.lock, "only_one", recording)
    argv, seen = _gold_with_a_fake_model(tmp_path, monkeypatch)
    assert ingest.main(argv) == 0
    assert taken["path"] == bench.home_dir() / "measuring.lock"
    assert taken["wait"] is True
    assert seen["lease"]["roam"] is False
    taken["announce"]("waiting for measuring.lock, held by pid 7")
    assert "waiting for the bench" in capsys.readouterr().out


def test_no_queue_is_refused_at_once_while_the_bench_holds_the_lock(tmp_path, monkeypatch,
                                                                    capsys):
    import poolhouse.bench as bench
    from poolhouse.lock import only_one

    argv, seen = _gold_with_a_fake_model(tmp_path, monkeypatch)
    with only_one(bench.home_dir() / "measuring.lock", wait=False, announce=lambda *a: None):
        assert ingest.main([*argv, "--no-queue"]) == 3
    err = capsys.readouterr().err
    assert "held by pid" in err and "--no-queue" in err
    assert "lease" not in seen, "nothing was served"
    assert ingest.main(argv) == 0, "and with the lock free the same run goes through"
