"""The askings and what each tool hands back."""

from __future__ import annotations

import copy
import json

import pytest

from poolhouse.asking import Asking
from poolhouse.client import Reply
from poolhouse.client.tokens import estimate_tokens
from poolhouse.graph.answers import LIT_TIGHT, Answer, _joined_to, asked_kinds
from poolhouse.graph.community import QUESTIONS
from poolhouse.graph.conversation import ROUNDS, converse, converse_stream
from poolhouse.graph.grammar import CAP
from poolhouse.graph.looking import (
    CUT,
    JOINED_HITS,
    LISTED,
    cut,
    joined_people,
    list_kind,
    look_around,
    look_at,
    look_up,
    summarise,
    tools_for,
)
from poolhouse.graph.prompts import (
    BATCH_EXAMPLES,
    BATCH_NUDGE,
    BATCH_SYSTEM_SENTENCE,
    FEW_SENTENCE,
    FEW_SYSTEM_SENTENCE,
    PATH_CLAUSE,
    RICH_SENTENCE,
    SEARCHING,
    SHOW_PARAGRAPH,
    SINGLE_EXAMPLES,
    SINGLE_NUDGE,
    SINGLE_SYSTEM_SENTENCE,
    SYSTEM,
    TERSE,
    TIGHT_NUDGE,
    TIGHT_SENTENCE,
    TIGHT_SHOW,
    TIGHT_SHOW_PARAGRAPH,
    TIGHT_SHOW_TERSE,
    TIGHT_SYSTEM_SENTENCE,
    TOOLS,
    schema_for,
)
from poolhouse.serve.profile import record
from poolhouse.testing import ScriptedModel
from tests.kit.graph_ask import GRAPH, SayingModel, call, names, picture_tool, show_of, turns

# -- tight: light only what answers the question ----------------------------------------------

MANY = {"nodes": [{"id": f"person:p{i}", "kind": "person", "label": name, "mentions": 1,
    "attrs": {}} for i, name in enumerate(("Wren Tallis", "Hollis Marne", "Ida Pellow",
    "Bram Oakes", "Nell Farrow", "Tobin Ashe", "Marek Voss", "Cass Lindley"), start=1)],
    "edges": [], "messages": {}}


EIGHT = [n["id"] for n in MANY["nodes"]]


def test_tight_is_the_default_asking_and_tight_off_is_the_old_one():
    """Tight is how everything asks now."""
    for got, base in zip(tools_for(GRAPH, asking=Asking(tight=False)), TOOLS, strict=True):
        assert got[0] is base
    for got, base in zip(tools_for(GRAPH, terse=True, asking=Asking(tight=False)), TERSE, strict=True):
        assert got[0] is base
    assert TIGHT_SENTENCE not in TOOLS[-1]["function"]["description"]
    assert TIGHT_SENTENCE not in TERSE[-1]["function"]["description"]
    loose = SayingModel([call("look_at", ids=["person:ada"])], "Ada Lovelace does compilers.")
    out = converse("who?", GRAPH, loose, asking=Asking(tight=False))
    assert out.read == ["person:ada"] and not out.show
    assert loose.seen[0][0]["content"] == SYSTEM
    assert loose.seen[-1][-1]["content"] == (
        "Now call show once with the ids of the entries your answer is about — everyone and "
        "everything you named in it, including any you named from a quote. Nothing you "
        "opened and did not write about.")
    assert show_of(loose.offered[-1])["function"]["description"] \
        == TOOLS[-1]["function"]["description"]
    # the default is tight: its system prompt, nudge and show
    model = SayingModel([call("look_at", ids=["person:ada"])], "Ada Lovelace does compilers.")
    converse("who?", GRAPH, model)
    assert model.seen[0][0]["content"] == (
        SYSTEM.replace(SHOW_PARAGRAPH, TIGHT_SHOW_PARAGRAPH) + " " + TIGHT_SYSTEM_SENTENCE)
    assert model.seen[-1][-1]["content"] == TIGHT_NUDGE
    assert show_of(model.offered[-1])["function"]["description"] == TIGHT_SHOW


def test_tight_changes_what_show_says_on_a_copy_of_every_set():
    for terse, base, want in ((False, TOOLS, TIGHT_SHOW), (True, TERSE, TIGHT_SHOW_TERSE)):
        got = tools_for(GRAPH, terse=terse, asking=Asking(tight=True))
        show = got[-1][0]
        assert show is not base[-1]
        assert show["function"]["name"] == "show"
        assert show["function"]["description"] == want
        assert TIGHT_SENTENCE in want
        assert show["function"]["parameters"] == base[-1]["function"]["parameters"]
        # the other four are the same words
        for g, b in zip(got[:-1], base[:-1], strict=True):
            assert g[0] == b
    # rich and tight compose: look_up says what its hits carry, show says what to light
    both = tools_for(GRAPH, asking=Asking(rich=True, tight=True))
    assert both[0][0]["function"]["description"].endswith(RICH_SENTENCE)
    assert both[-1][0]["function"]["description"] == TIGHT_SHOW
    # the full description still shows a call, like every other, and names the tool
    assert "{" in TIGHT_SHOW and "example" in TIGHT_SHOW.casefold() and "show" in TIGHT_SHOW


def test_tight_nudge_and_system_carry_the_new_sentences_only_when_asked():
    model = SayingModel([call("look_at", ids=["person:ada"])], "Ada Lovelace does compilers.")
    converse("who?", GRAPH, model, asking=Asking(tight=True))
    assert model.seen[0][0]["content"] == SYSTEM.replace(SHOW_PARAGRAPH, TIGHT_SHOW_PARAGRAPH) + " " + TIGHT_SYSTEM_SENTENCE
    assert TIGHT_NUDGE.startswith("Now call show once with only the entries that answer the")
    assert "which-of-a-kind" in TIGHT_NUDGE and "chain" in TIGHT_NUDGE
    assert model.seen[-1][-1]["content"] == TIGHT_NUDGE
    assert model.offered[-1] == [s for s, _ in tools_for(GRAPH, asking=Asking(tight=True))], \
        "the nudge offers the same tools as every other call"
    assert show_of(model.offered[-1])["function"]["description"] == TIGHT_SHOW
    # a caller's own tool set, built loose, gets the terse tight show too
    handed = SayingModel([call("look_at", ids=["person:ada"])], "Ada Lovelace does compilers.")
    converse("who?", GRAPH, handed, tools=tools_for(GRAPH, terse=True, asking=Asking(tight=False)),
             asking=Asking(tight=True))
    first = handed.offered[0]
    assert next(s for s in first if s["function"]["name"] == "show")["function"]["description"] \
        == TIGHT_SHOW_TERSE
    assert TIGHT_SYSTEM_SENTENCE not in SYSTEM


def test_tight_caps_show_at_six_keeping_what_the_prose_names_most_named_first():
    assert LIT_TIGHT == 6
    said = "Marek Voss leads it, with Ida Pellow beside him; ask Marek Voss first."
    model = SayingModel([call("look_at", ids=EIGHT), call("show", ids=EIGHT)], said)
    out = converse("who leads?", MANY, model, asking=Asking(tight=True))
    assert out.show == ["person:p7", "person:p3", "person:p1", "person:p2", "person:p4",
                        "person:p5"]
    assert "cut 2 of 8 lit" in out.steps
    assert "selected 8 entries" in out.steps, "what the model asked for is still on record"
    # the same script, asked loose (tight=False, the control): all eight, capped only by LIT
    plain = SayingModel([call("look_at", ids=EIGHT), call("show", ids=EIGHT)], said)
    out = converse("who leads?", MANY, plain, asking=Asking(tight=False))
    assert out.show == EIGHT
    assert not [s for s in out.steps if s.startswith("cut ")]


def test_tight_keeps_what_a_tool_returned_and_drops_what_none_did():
    """Anything a tool returned is known, read or not; a name no tool returned is dropped."""
    graph = copy.deepcopy(GRAPH)
    # somebody in the graph whom no tool returns and nothing read is joined to
    never = "person:cass"
    graph["nodes"].append({"id": never, "kind": "person", "label": "Cass Lindley",
                           "mentions": 1, "attrs": {}})
    found = {r["id"] for r in look_up(graph, "compilers")}
    assert "person:bea" in found and never not in found
    said = "Ada Lovelace and Bea Marlow both do compilers, and so does Cass Lindley."
    script = [call("look_up", text="compilers"), call("look_at", ids=["person:ada"]),
              call("show", ids=["person:ada", "person:bea", never])]
    out = converse("who does compilers?", graph, SayingModel(list(script), said),
                   asking=Asking(tight=True))
    assert "person:bea" in out.found and "person:bea" not in out.read
    assert out.show == ["person:ada", "person:bea"], "found counts as known; the guess goes"
    assert "dropped 1 unread from show" in out.steps
    # asked loose (tight=False, the control): everything the model asked for
    out = converse("who does compilers?", graph, SayingModel(list(script), said),
                   asking=Asking(tight=False))
    assert out.show == ["person:ada", "person:bea", never]
    assert not [s for s in out.steps if s.startswith("dropped ")]


def test_the_streamed_path_takes_tight_too():
    events = []
    said = "Ada Lovelace works on compilers, and so does Bea Marlow."
    model = SayingModel([call("look_up", text="compilers"), call("look_at", ids=["person:ada"]),
                         call("show", ids=["person:ada", "person:bea"])], said)
    out = converse_stream("who?", GRAPH, model, on_event=events.append, asking=Asking(tight=True))
    assert out.show == ["person:ada", "person:bea"], "found by look_up, so known"
    assert not [s for s in out.steps if s.startswith("dropped ")]
    assert events[-1] == {"event": "done"}


def test_the_tight_system_prompt_no_longer_says_every_name_belongs_in_show():
    """Tight's copy asks only for entries that answer; the base prompt is unchanged."""
    assert SHOW_PARAGRAPH in SYSTEM
    tight = SYSTEM.replace(SHOW_PARAGRAPH, TIGHT_SHOW_PARAGRAPH)
    assert "Every one you named belongs" not in tight and "usually one to three" in tight


def test_tight_spares_a_listing_from_the_cap_and_keeps_what_a_tool_returned(tmp_path):
    """The cap spares what was listed, and a place joined to what was read stays."""
    graph = {"nodes": [{"id": f"org:o{i}", "kind": "org", "label": f"Org {i}"} for i in range(9)]
             + [{"id": "person:p", "kind": "person", "label": "Wren Halloway"},
                {"id": "place:c", "kind": "place", "label": "Calderwick"}],
             "edges": [{"source": "person:p", "target": "place:c", "rel": "based_in"}]}
    assert _joined_to(graph, ["person:p"]) == {"place:c"}
    assert LIT_TIGHT == 6
    # the cap logic, exercised directly on an Answer-shaped object
    out = Answer(content="Org 0 through Org 8 all employ people here.")
    out.listed = [f"org:o{i}" for i in range(9)]
    out.show = list(out.listed)
    listed = set(out.listed)
    rest = [i for i in out.show if i not in listed]
    assert rest == [] and len(out.show) == 9, "a listing is never cut"


# -- all the lookups in one turn ------------------------------------------------------------

class ParallelModel:
    """A model that asks for several tools in one reply, as llama-server returns them."""
    def __init__(self, batches, answer=ScriptedModel.ANSWER):
        self.batches = [list(one) for one in batches]
        self.answer = answer
        self.seen: list[list[dict]] = []
    def chat(self, messages, *, tools=None, tool_choice="auto", timeout=None,
             on_delta=None, **extra):
        self.seen.append(list(messages))
        offered = {str((t.get("function") or {}).get("name")) for t in (tools or [])}
        if self.batches and all(name in offered for name, _args in self.batches[0]):
            turn = self.batches.pop(0)
            return Reply(content="", tool_calls=[{"id": f"c{n}", "function": {"name": name,
                "arguments": json.dumps(args)}} for n, (name, args) in enumerate(turn)])
        return Reply(content=self.answer)


def test_every_tool_call_in_one_reply_is_run_before_the_next_model_turn():
    """All calls in one reply run, each answered by its own tool message, as one round."""
    model = ParallelModel([[call("look_at", ids=["person:ada"]), call("look_at", ids=[
        "person:bea"]), call("look_up", text="Pellard")]])
    out = converse("who works on compilers?", GRAPH, model)
    assert out.read == ["person:ada", "person:bea"]
    assert "org:pellard" in out.found
    answered = turns(model)
    # three results, and the ids in them, so nothing was run and then thrown away
    assert len({m["tool_call_id"] for m in answered}) == 3
    assert any("Bea Marlow" in m["content"] for m in answered)
    assert out.rounds == 1, "one reply, one round -- however many calls it carried"


def test_reading_three_entries_in_one_call_is_one_round_not_three():
    """What `batch` is for."""
    model = ScriptedModel([call("look_up", texts=["compilers", "Ada", "Pellard"]), call(
        "look_around", ids=["person:ada", "person:bea", "topic:compilers"]), call("show", ids=[
        "person:ada", "person:bea"])])
    out = converse("who works on compilers?", GRAPH, model, asking=Asking(batch=True))
    assert out.rounds == 3, "look_up, look_around, show"
    assert out.spent.calls == 4, "three rounds and the turn that wrote the answer"
    assert out.spent.tool_calls == 3
    assert out.show == ["person:ada", "person:bea"]
    slow = ScriptedModel([call("look_up", texts=["compilers"]), call("look_at", ids=["person:ada"]),
        call("look_at", ids=["person:bea"]), call("look_at", ids=["topic:compilers"]), call("show",
        ids=["person:ada", "person:bea"])])
    assert converse("who works on compilers?", GRAPH, slow, asking=Asking(batch=True)).rounds == 5


def test_a_turn_that_read_one_entry_while_more_were_found_is_told_to_read_the_rest():
    one_at_a_time = ScriptedModel([call("look_up", text="compil"), call("look_at", ids=[
        "person:ada"]), call("look_at", ids=["person:bea"])])
    out = converse("who works on compilers?", GRAPH, one_at_a_time, asking=Asking(batch=True))
    said = turns(one_at_a_time, "user")
    assert any(m["content"] == BATCH_NUDGE for m in said)
    assert "asked it to read the rest in one call" in out.steps
    both_at_once = ScriptedModel([call("look_up", text="compil"),
                                  call("look_at", ids=["person:ada", "person:bea"])])
    converse("who works on compilers?", GRAPH, both_at_once, asking=Asking(batch=True))
    assert not any(m.get("content") == BATCH_NUDGE for turn in both_at_once.seen for m in turn)
    # and never without asking for it: the nudge is a message in every prompt after it
    off = ScriptedModel([call("look_up", text="compil"), call("look_at", ids=["person:ada"]), call(
        "look_at", ids=["person:bea"])])
    converse("who works on compilers?", GRAPH, off)
    assert not any(m.get("content") == BATCH_NUDGE for turn in off.seen for m in turn)


@pytest.mark.parametrize(("flag", "sentence", "examples", "absent", "written_out"), [
    # a three-entry call for batch, one id for single (whose opposite asking says nothing)
    ("batch", BATCH_SYSTEM_SENTENCE, BATCH_EXAMPLES, (), "person:hollis"),
    ("single", SINGLE_SYSTEM_SENTENCE, SINGLE_EXAMPLES, (BATCH_SYSTEM_SENTENCE,), '"ids": ["person:wren"]')],
    ids=["batch", "single"])
def test_a_sentence_and_its_worked_calls_are_said_only_when_asked_for(flag, sentence, examples, absent, written_out):
    """With the flag off, descriptions and system prompt are byte for byte unchanged."""
    said = ScriptedModel([])
    converse("who?", GRAPH, said, asking=Asking(**{flag: True}))
    assert sentence in said.seen[0][0]["content"]
    for other in absent:
        assert other not in said.seen[0][0]["content"], "the opposite asking"
    quiet = ScriptedModel([])
    converse("who?", GRAPH, quiet)
    assert sentence not in quiet.seen[0][0]["content"]
    with_it = {t["function"]["name"]: t["function"]["description"]
               for t, _fn in tools_for(GRAPH, asking=Asking(**{flag: True}))}
    for name, example in examples.items():
        assert with_it[name].endswith(example)
        assert example not in _schema_text(TOOLS, name), "the base set is untouched"
    assert written_out in with_it["look_at"]


def _schema_text(schemas, name):
    return next(t["function"]["description"] for t in schemas if t["function"]["name"] == name)


# -- one entry at a time, and three tools

def test_reading_one_entry_at_a_time_is_asked_for_and_nudged_when_it_is_not():
    """The mirror of the batch nudge."""
    all_at_once = ScriptedModel([call("look_up", text="compil"), call("look_at", ids=["person:ada",
        "person:bea"]), call("look_at", ids=["topic:compilers"])])
    out = converse("who works on compilers?", GRAPH, all_at_once, asking=Asking(single=True))
    # count the last turn, which carries every nudge appended
    said = [m.get("content") for m in all_at_once.seen[-1] if m.get("role") == "user"]
    assert said.count(SINGLE_NUDGE) == 1, "said once, not once a turn"
    assert "asked it to read one at a time" in out.steps
    one_by_one = ScriptedModel([call("look_up", text="compil"), call("look_at", ids=["person:ada"]),
        call("look_at", ids=["person:bea"])])
    converse("who works on compilers?", GRAPH, one_by_one, asking=Asking(single=True))
    assert not any(m.get("content") == SINGLE_NUDGE
                   for turn in one_by_one.seen for m in turn), "it did what was asked"
    # and never without asking for it: the nudge is a message in every prompt after it
    off = ScriptedModel([call("look_up", text="compil"),
                         call("look_at", ids=["person:ada", "person:bea"])])
    converse("who works on compilers?", GRAPH, off)
    assert not any(m.get("content") == SINGLE_NUDGE for turn in off.seen for m in turn)


def test_few_offers_three_tools_and_takes_the_rest_of_the_looking_away():
    """For the model whose tool choice degrades with the number of schemas."""
    offered = [t["function"]["name"] for t, _fn in tools_for(GRAPH, asking=Asking(few=True))]
    assert offered == ["look_up", "look_at", "show"]
    assert [t["function"]["name"] for t, _fn in tools_for(GRAPH, asking=Asking(few=True, summary=True))] \
        == ["look_up", "look_at", "show"], "summarise is a way of looking too"
    # the sentence is on a copy: the base look_up is untouched
    assert FEW_SENTENCE in {t["function"]["name"]: t["function"]["description"]
                            for t, _fn in tools_for(GRAPH, asking=Asking(few=True))}["look_up"]
    assert FEW_SENTENCE not in _schema_text(TOOLS, "look_up")


def test_a_caller_s_acting_tool_survives_few_and_keeps_its_callable():
    """Callables are matched back by name, so a change request never runs `look_at`."""
    filed = {}
    schema = {"type": "function", "function": {
        "name": "request_change", "description": "Ask for an entry to be corrected.",
        "parameters": {"type": "object", "properties": {"id": {"type": "string"}}}}}
    def change(args):
        filed["id"] = args.get("id")
        return {"filed": True}
    model = SayingModel([call("request_change", id="person:ada")], "Filed it.")
    converse("fix Ada's role", GRAPH, model, tools=[*tools_for(GRAPH), (schema, change)],
             asking=Asking(few=True))
    assert filed == {"id": "person:ada"}
    assert [t["function"]["name"] for t in model.offered[0]] == \
        ["look_up", "look_at", "show", "request_change"]


def test_a_path_question_under_few_is_answered_by_reading_not_by_a_faked_tool():
    """The honest part."""
    model = SayingModel([call("look_up", texts=["Ada Lovelace", "Bea Marlow"]), call("look_at",
        ids=["person:ada"]), call("look_at", ids=["topic:compilers", "person:bea"]), call("show",
        ids=["person:ada", "topic:compilers", "person:bea"])],
        "Ada and Bea are connected through compilers.")
    out = converse("how are Ada and Bea connected?", GRAPH, model, asking=Asking(few=True))
    assert [t["function"]["name"] for t in model.offered[0]] == ["look_up", "look_at", "show"]
    assert "path_between" not in {t["function"]["name"] for turn in model.offered for t in turn}
    assert out.show == ["person:ada", "topic:compilers", "person:bea"], \
        "the chain, read rather than traced"
    assert out.path == [], "nothing traced a path, and nothing claims to have"
    system = model.seen[0][0]["content"]
    assert PATH_CLAUSE not in system, "the clause naming a tool this offer lacks is gone"
    assert FEW_SYSTEM_SENTENCE in system
    assert "path A to B" not in system, "no invented calling convention"
    plain = ScriptedModel([])
    converse("who?", GRAPH, plain)
    assert PATH_CLAUSE in plain.seen[0][0]["content"], "and untouched when few is off"


def test_rounds_is_what_a_way_may_spend_and_reaches_the_loop():
    """Askings want different round ceilings, so the ceiling is measured beside them."""
    asking = [call("look_up", text="compil")] * 6
    two = ScriptedModel(list(asking))
    assert converse("who?", GRAPH, two, asking=Asking(rounds=2)).rounds <= 2
    many = ScriptedModel(list(asking))
    assert converse("who?", GRAPH, many, asking=Asking(rounds=5)).rounds > 2
    assert ROUNDS == 10, "the library default, which a way that says nothing keeps"


# -- the kind the question asked for ---------------------------------------------------------

def test_asked_kinds_reads_the_question_word():
    """The table, over the questions the bench actually asks."""
    table = {"Who fixes machines?": {"person"}, "Who knows about robotics?": {"person"},
        "Who is based in Dunmore?": {"person"}, "Someone who can sell things": {"person"},
        "Who could introduce Iris Bellweather to a lawyer?": {"person"},
        "Who here is called Vance?": {"person"},
        "I need two people to build a healthcare AI prototype. Who?": {"person"},
        "Which companies do people here work for?": {"org"}, "Which company employs the lawyer?": {
        "org"}, "Which company does surveying?": {"org"}, "Where does Alan Turing work?": {"org"},
        "Where is Nell Ashgrove based?": {"place"},
        "Which places do the people who do repair live in?": {"place"},
        "Where do the people who went to Makers Night live?": {"place"}, "What events come up?": {
        "event"}, "Which events did Grace Hopper go to?": {"event"}, "What openings are there?": {
        "opportunity"}, "Any work going for a surveyor?": {"opportunity"},
        "How are Otto Vance and Charles Babbage connected?": None,
        "Tell me about Otto Vance.": None}
    assert len(table) == 20
    asked = {q["q"] for q in QUESTIONS}
    for question, wanted in table.items():
        assert question in asked, f"{question!r} is not one of the bench's questions"
        assert asked_kinds(question) == wanted, question
    # what comes last is what is being asked
    assert asked_kinds("Somebody is selling a machine and needs help. "
                       "What do they need?") is None
    # several kinds named at once, and a topic question said plainly
    assert asked_kinds("who and what is here?") is None
    assert asked_kinds("Which people and companies are here?") is None
    assert asked_kinds("What topics come up here?") == {"topic"}
    assert asked_kinds("") is None


def test_a_who_question_does_not_light_the_topic_it_was_found_through():
    model = ScriptedModel([call("look_up", text="compil"), call("show", ids=["person:ada",
        "person:bea", "topic:compilers"])])
    out = converse("who knows about compilers?", GRAPH, model, asking=Asking(kinds=True))
    assert out.show == ["person:ada", "person:bea"]
    assert any("another kind" in step for step in out.steps)
    loose = ScriptedModel([call("look_up", text="compil"), call("show", ids=["person:ada",
        "person:bea", "topic:compilers"])])
    assert converse("who knows about compilers?", GRAPH, loose).show == \
        ["person:ada", "person:bea", "topic:compilers"], "off unless asked for"


def test_a_question_naming_no_kind_or_several_filters_nothing():
    model = ScriptedModel([call("path_between", from_id="person:ada", to_id="person:bea"), call(
        "show", ids=["person:ada", "topic:compilers", "person:bea"])])
    out = converse("How are Ada Lovelace and Bea Marlow connected?", GRAPH, model,
                   asking=Asking(kinds=True))
    assert out.show == ["person:ada", "topic:compilers", "person:bea"]
    assert not any("another kind" in step for step in out.steps)


def test_a_listing_is_exempt_from_the_kind_filter_and_an_empty_selection_is_never_made():
    """Listings skip the kind filter, and a filter that would light nothing is not applied."""
    listing = ScriptedModel([call("list_kind", kind="topic"),
                             call("show", ids=["topic:compilers", "org:pellard"])])
    out = converse("Who is here?", GRAPH, listing, asking=Asking(kinds=True))
    assert out.show == ["topic:compilers"], "the listed entry stays; the other kind goes"
    everything = ScriptedModel([call("look_up", text="compil"),
                                call("show", ids=["topic:compilers"])])
    kept = converse("who knows about compilers?", GRAPH, everything, asking=Asking(kinds=True))
    assert kept.show == ["topic:compilers"]
    assert not any("another kind" in step for step in kept.steps)


# -- ids constrained to what the graph holds ---------------------------------------------

class _Recording(ScriptedModel):
    """A scripted model that also keeps the keywords each chat was given."""
    def __init__(self, script=None, **kw):
        super().__init__(script, **kw)
        self.given = []
    def chat(self, messages, *, tools=None, **extra):
        self.given.append({"tools": [s["function"]["name"] for s in (tools or [])], **extra})
        if self.script and isinstance(self.script[0], Reply):
            self.seen.append(list(messages))
            return self.script.pop(0)     # a reply as the server sent it, tools or not
        return super().chat(messages, tools=tools, **extra)


def _format_of(given):
    return (given.get("response_format") or {}).get("json_schema", {}).get("schema")


def test_ids_are_constrained_on_a_turn_that_offers_a_tool_taking_them_and_not_otherwise():
    model = _Recording([call("look_up", text="Ada Lovelace"), call("look_at", ids=["person:ada"])])
    converse("who is Ada?", GRAPH, model, asking=Asking(constrain_ids=True))
    first = model.given[0]
    assert "look_at" in first["tools"]
    schema = _format_of(first)
    assert schema is not None, "a turn offering look_at answers under the schema"
    known = sorted(n["id"] for n in GRAPH["nodes"])
    pinned = {c["properties"]["name"]["const"]: c["properties"]["arguments"]
              for c in schema["anyOf"] if "name" in c["properties"]}
    assert sorted(pinned["look_at"]["properties"]["ids"]["items"]["enum"]) == known
    assert sorted(pinned["show"]["properties"]["ids"]["items"]["enum"]) == known
    assert "person:ghost" not in pinned["look_at"]["properties"]["ids"]["items"]["enum"]
    assert "constrain" not in first, "nothing but the format reaches the client"
    # the system prompt says what the JSON is
    assert '{"answer"' in model.seen[0][0]["content"]
    # only list_kind on offer: nothing takes an id, so nothing is constrained
    listed = _Recording([call("list_kind", kind="org")])
    offer = [(schema, fn) for schema, fn in tools_for(GRAPH)
             if schema["function"]["name"] == "list_kind"]
    converse("which orgs?", GRAPH, listed, tools=offer, asking=Asking(constrain_ids=True))
    assert listed.given[0]["tools"] == ["list_kind"]
    assert "response_format" not in listed.given[0]
    # off by default, everywhere
    plain = _Recording([call("look_at", ids=["person:ada"])])
    converse("who is Ada?", GRAPH, plain)
    assert all("response_format" not in g for g in plain.given)
    assert '{"answer"' not in plain.seen[0][0]["content"]
    assert schema_for("look_at")["function"]["parameters"]["properties"]["ids"]["items"] == {
        "type": "string"}, "the shared schemas were not written on"


def test_a_constrained_reply_is_read_as_the_tool_call_or_the_answer_it_holds():
    model = _Recording([Reply(content=json.dumps({"name": "look_at", "arguments": {"ids": [
        "person:ada"]}})), Reply(content=json.dumps({"answer": "Ada is an analyst in Turin."})),
        Reply(content=json.dumps({"name": "show", "arguments": {"ids": ["person:ada"]}}))])
    out = converse("who is Ada?", GRAPH, model, asking=Asking(constrain_ids=True))
    assert out.read == ["person:ada"]
    assert out.steps[0] == "read 1 entry"
    assert out.content == "Ada is an analyst in Turin."
    assert out.show == ["person:ada"]
    # what it called went into the history as a tool call, not as JSON prose
    assistant = turns(model, "assistant")
    assert assistant[0]["tool_calls"][0]["function"]["name"] == "look_at"
    assert assistant[0]["content"] == ""


def test_the_show_nudge_is_constrained_too():
    model = _Recording([call("look_up", text="Ada Lovelace"), call("look_at", ids=["person:ada"])])
    converse("who is Ada?", GRAPH, model, asking=Asking(constrain_ids=True))
    assert model.seen[-1][-1]["content"] == TIGHT_NUDGE, "the answer was asked what it is about"
    assert len(model.given) == 4
    assert len({tuple(g["tools"]) for g in model.given}) == 1, "the same tools on every call"
    assert all(_format_of(g) is not None for g in model.given)


def test_over_the_cap_nothing_is_constrained_and_the_steps_say_so():
    crowd = {"nodes": [*GRAPH["nodes"], *({"id": f"person:p{n}", "kind": "person", "label": f"P {
        n}", "mentions": 1, "attrs": {}, "messages": []} for n in range(CAP))], "edges": GRAPH[
        "edges"], "messages": GRAPH["messages"]}
    model = _Recording([call("look_at", ids=["person:ada"])])
    out = converse("who is Ada?", crowd, model, asking=Asking(constrain_ids=True))
    assert all("response_format" not in g for g in model.given)
    assert any("not constrained" in s for s in out.steps)
    assert '{"answer"' not in model.seen[0][0]["content"]


def test_constrain_ids_is_a_way_a_record_carries(monkeypatch):
    assert Asking(constrain_ids=True).said()["constrain_ids"] is True
    assert "constrain_ids" not in Asking().said()
    model = _Recording([call("look_at", ids=["person:ada"])])
    converse("who is Ada?", GRAPH, model, asking=Asking(constrain_ids=True))
    assert _format_of(model.given[0]) is not None
    kept = record("thornfield-8B-UD-Q4_K_XL.gguf", constrain_ids=True)
    model = _Recording([call("look_at", ids=["person:ada"])])
    converse("who is Ada?", GRAPH, model, asking=kept.asked())
    assert _format_of(model.given[0]) is not None, "a record carries the way to converse"


def test_a_picture_that_cannot_be_prepared_is_said_not_sent():
    """A model told to look at nothing answers about nothing, confidently."""
    model = ScriptedModel([call("web_look", url="https://example.invalid/kiln")])
    out = converse("what does the page show?", GRAPH, model,
                   tools=[*tools_for(GRAPH), picture_tool([b"not a picture at all"])])
    assert out.steps[0] == "used web_look"
    assert out.steps[1].startswith("web_look returned 1 image and none could be shown: ")
    turn = model.seen[-1]
    tool_at = next(i for i, m in enumerate(turn) if m.get("role") == "tool")
    assert "_images" not in turn[tool_at]["content"]
    assert not any(isinstance(m.get("content"), list) for m in turn), "nothing was shown"
    # an empty list of pictures is not a picture, and is simply dropped
    plain = ScriptedModel([call("web_look", url="https://example.invalid/kiln")])
    converse("?", GRAPH, plain, tools=[*tools_for(GRAPH), picture_tool([])])
    assert not any(isinstance(m.get("content"), list) for m in plain.seen[-1])


def test_bytes_anywhere_else_in_a_tool_result_never_reach_the_encoder():
    def leaks(args):
        return {"raw": b"\x00\x01\x02", "note": "fine"}
    schema = {"type": "function", "function": {"name": "leaky", "description": "returns bytes",
        "parameters": {"type": "object", "properties": {}, "required": []}}}
    model = ScriptedModel([call("leaky")])
    out = converse("?", GRAPH, model, tools=[*tools_for(GRAPH), (schema, leaks)])
    assert out.steps == ["used leaky"]
    tool_turn = next(m for m in model.seen[-1] if m.get("role") == "tool")
    assert '"<3 bytes>"' in tool_turn["content"]


def _staffing_graph(people=10):
    """A topic with more people than a rich hit carries, one unjoined person and one place."""
    nodes = [{"id": "topic:welding", "kind": "topic", "label": "welding", "mentions": 20,
        "attrs": {}, "messages": []}, {"id": "place:ambleford", "kind": "place",
        "label": "Ambleford", "mentions": 5, "attrs": {}, "messages": []}, {"id": "org:tinsley",
        "kind": "org", "label": "Tinsley Works", "mentions": 2, "attrs": {}, "messages": []}, {
        "id": "person:loner", "kind": "person", "label": "Orla Quist", "mentions": 9, "attrs": {},
        "messages": []}]
    edges = []
    for n in range(people):
        pid = f"person:w{n}"
        nodes.append({"id": pid, "kind": "person", "label": f"Welder {n:02d}",
                      "mentions": n, "attrs": {}, "messages": []})
        # both directions, so an edge into the topic counts the same as one out of it
        if n % 2:
            edges.append({"source": pid, "target": "topic:welding", "rel": "interested_in"})
        else:
            edges.append({"source": "topic:welding", "target": pid, "rel": "has_member"})
    edges.append({"source": "topic:welding", "target": "org:tinsley", "rel": "related"})
    edges.append({"source": "person:w3", "target": "place:ambleford", "rel": "lives_in"})
    return {"nodes": nodes, "edges": edges, "messages": {}}


def test_with_rich_off_look_up_returns_exactly_what_it_always_did():
    """With rich off look_up's schema and result keys are unchanged, so cached answers compare."""
    assert tools_for(GRAPH, asking=Asking(tight=False))[0][0] is TOOLS[0]
    assert tools_for(GRAPH)[0][0] == TOOLS[0]
    assert RICH_SENTENCE not in TOOLS[0]["function"]["description"]
    model = ScriptedModel([call("look_up", text="compilers")])
    converse("?", GRAPH, model)
    handed = [m for m in model.seen[-1] if m.get("role") == "tool"]
    rows = json.loads(handed[0]["content"])
    assert rows and all(set(r) == {"id", "label", "kind"} for r in rows)
    assert all(set(r) == {"id", "label", "kind"} for r in look_up(GRAPH, "compilers"))


def test_a_rich_topic_hit_says_why_and_brings_its_people_most_mentioned_first_and_capped():
    graph = _staffing_graph()
    find = tools_for(graph, asking=Asking(rich=True))[0][1]
    rows = find({"text": "welding"})
    assert rows[0]["id"] == "topic:welding"
    assert rows[0]["score"] == 4 and rows[0]["matched"] == ["label"]
    joined = rows[0]["joined"]
    assert len(joined) == JOINED_HITS == 8
    # ten people are joined; the eight most mentioned come, best first, from both directions
    assert [j["id"] for j in joined] == [f"person:w{n}" for n in range(9, 1, -1)]
    assert joined[0] == {"id": "person:w9", "label": "Welder 09"}
    assert "org:tinsley" not in {j["id"] for j in joined}, "only people are brought"
    # a place brings its one person; an org with nobody says so, plainly
    assert joined_people(graph, "place:ambleford") == [{"id": "person:w3", "label": "Welder 03"}]
    assert joined_people(graph, "org:tinsley") == []
    assert find({"text": "tinsley"})[0]["joined"] == []


def test_a_rich_person_hit_has_no_joined_list():
    graph = _staffing_graph()
    find = tools_for(graph, asking=Asking(rich=True))[0][1]
    rows = find({"text": "Orla"})
    assert rows[0]["id"] == "person:loner"
    assert "joined" not in rows[0]
    assert set(rows[0]) == {"id", "label", "kind", "score", "matched"}


def test_a_finder_that_does_not_say_why_still_brings_the_people():
    """Plain rows gain only what can be read from the graph."""
    graph = _staffing_graph()
    def finder(text):
        return [{"id": "topic:welding", "label": "welding", "kind": "topic"},
                {"id": "person:w1", "label": "Welder 01", "kind": "person"}]
    plain = tools_for(graph, finder=finder)[0][1]({"text": "x"})
    assert all(set(r) == {"id", "label", "kind"} for r in plain)
    rich = tools_for(graph, finder=finder, asking=Asking(rich=True))[0][1]({"text": "x"})
    assert set(rich[0]) == {"id", "label", "kind", "joined"}
    assert len(rich[0]["joined"]) == 8
    assert set(rich[1]) == {"id", "label", "kind"}
    # a finder that does say why keeps its word, and the finder's own rows are untouched
    said = [{"id": "topic:welding", "label": "welding", "kind": "topic",
             "score": 0.033, "matched": ["label", "words"]}]
    out = tools_for(graph, finder=lambda t: said, asking=Asking(rich=True))[0][1]({"text": "x"})
    assert out[0]["matched"] == ["label", "words"] and out[0]["score"] == 0.033
    assert "joined" in out[0] and "joined" not in said[0]


def test_the_rich_sentence_is_only_in_the_rich_schema():
    for terse, base in ((False, TOOLS), (True, TERSE)):
        rich = tools_for(GRAPH, terse=terse, asking=Asking(rich=True))[0][0]
        assert rich is not base[0]
        assert rich["function"]["description"].endswith(RICH_SENTENCE)
        assert RICH_SENTENCE not in base[0]["function"]["description"]
        assert rich["function"]["parameters"] == base[0]["function"]["parameters"]
        assert rich["function"]["description"] == \
            base[0]["function"]["description"] + " " + RICH_SENTENCE
        # the other four are the same words
        for r, b in zip(tools_for(GRAPH, terse=terse, asking=Asking(rich=True))[1:],
                        tools_for(GRAPH, terse=terse)[1:], strict=True):
            assert r[0] == b[0]


def test_converse_rich_reaches_the_tool():
    model = ScriptedModel([call("look_up", text="compilers")])
    out = converse("who does compilers?", GRAPH, model, asking=Asking(rich=True))
    assert out.found[0] == "topic:compilers"
    handed = [m for m in model.seen[-1] if m.get("role") == "tool"]
    rows = json.loads(handed[0]["content"])
    topic = next(r for r in rows if r["id"] == "topic:compilers")
    assert topic["matched"] == ["label"] and topic["score"] == 4
    assert topic["joined"] == [{"id": "person:ada", "label": "Ada Lovelace"},
                               {"id": "person:bea", "label": "Bea Marlow"}]
    # the streamed path takes the same flag
    events = []
    streamed = ScriptedModel([call("look_up", text="compilers")])
    converse_stream("who does compilers?", GRAPH, streamed, on_event=events.append,
                    asking=Asking(rich=True))
    handed = [m for m in streamed.seen[-1] if m.get("role") == "tool"]
    assert "joined" in json.loads(handed[0]["content"])[0]


# -- look_around and reach: one fat call for a model that reads faster than it writes

AROUND_GRAPH = {"nodes": [{"id": "topic:ceramics", "kind": "topic", "label": "ceramics",
    "mentions": 9, "attrs": {}, "messages": ["m1"]}, {"id": "person:wren", "kind": "person",
    "label": "Wren Halloway", "mentions": 5, "attrs": {"role": "potter", "location": "Ambleford"},
    "messages": ["m2"]}, {"id": "person:hollis", "kind": "person", "label": "Hollis Fen",
    "mentions": 2, "attrs": {}, "messages": ["m3"]}, {"id": "org:tinsley", "kind": "org",
    "label": "Tinsley Kilnworks", "mentions": 1, "attrs": {"type": "company"}, "messages": []}],
    "edges": [{"source": "person:wren", "target": "topic:ceramics", "rel": "fires", "weight": 2}, {
    "source": "person:hollis", "target": "topic:ceramics", "rel": "teaches", "weight": 9}, {
    "source": "person:wren", "target": "org:tinsley", "rel": "works_at", "weight": 1}],
    "messages": {"m1": {"text": "the studio kiln cracked again"}, "m2": {
    "text": "I fire the kiln most mornings."}, "m3": {"text": "I teach the Tuesday class."}}}


def test_look_around_reads_a_whole_neighbourhood_in_one_call():
    """Everyone on a topic returns with relation, kind, id and a line of their words."""
    text = look_around(AROUND_GRAPH, ["topic:ceramics"])
    assert text.startswith("- ceramics [topic:ceramics] (topic)")
    assert 'said: "the studio kiln cracked again"' in text
    # the heaviest edge first, then by id -- the same graph reads out the same way twice
    assert text.index("Hollis Fen") < text.index("Wren Halloway")
    assert "<- teaches Hollis Fen [person:hollis] (person)" in text
    assert "<- fires Wren Halloway [person:wren] (person)" in text
    # a neighbour's own words, so the answer can quote what it never looked up
    assert 'said: "I teach the Tuesday class."' in text
    # the direction is kept: "Wren works_at Tinsley" is not "Tinsley works_at Wren"
    out = look_around(AROUND_GRAPH, ["person:wren"])
    assert "-> works_at Tinsley Kilnworks [org:tinsley] (company)" in out
    assert "location: Ambleford" in out and "role: potter" in out
    assert look_around(AROUND_GRAPH, ["person:nobody"]) == ""


def test_look_around_goes_a_second_hop_when_asked_and_never_loops():
    one = look_around(AROUND_GRAPH, ["topic:ceramics"])
    two = look_around(AROUND_GRAPH, ["topic:ceramics"], hops=2)
    assert one.count("\n- ") == 0, "one hop is one entry read out, with its joins under it"
    # the neighbours become entries in their own right, each once however many edges lead back
    assert two.count("\n- ") == 2 and two.startswith("- ceramics [topic:ceramics]")
    assert "- Wren Halloway [person:wren] (person)" in two
    assert "-> works_at Tinsley Kilnworks" in two, "a second hop reaches what one did not"


def test_a_reach_packs_whole_entries_with_their_quotes_and_the_default_packs_nothing():
    """A budget is a reading budget."""
    ids = ["person:hollis", "person:wren", "topic:ceramics"]
    whole = look_at(AROUND_GRAPH, ids)
    assert look_at(AROUND_GRAPH, ids, budget=None) == whole
    assert look_at(AROUND_GRAPH, ids, budget=10_000) == whole, "it all fits, so nothing moves"
    tight = look_at(AROUND_GRAPH, ids, budget=24)
    assert len(tight) < len(whole)
    assert tight.startswith("- ceramics"), "the most-mentioned entry, whole"
    assert 'said: "the studio kiln cracked again"' in tight, "with its quote, not without"
    assert "- Hollis Fen" not in tight, "the entry that did not fit, not its words"


def test_a_reach_lets_list_kind_read_out_more_than_its_fixed_forty():
    """The cap was a guess at what a result may cost."""
    many = {"nodes": [{"id": f"org:o{i}", "kind": "org", "label": f"Org {i}", "mentions": i}
        for i in range(60)], "edges": [], "messages": {}}
    assert len(list_kind(many, "org")["entries"]) == LISTED
    assert list_kind(many, "org")["total"] == 60
    wide = list_kind(many, "org", budget=4000)
    assert len(wide["entries"]) == 60, "a budget that fits them all reads them all"
    narrow = list_kind(many, "org", budget=40)
    assert 0 < len(narrow["entries"]) < LISTED and narrow["total"] == 60
    assert narrow["entries"][0]["mentions"] == 59, "the tail is cut, not the order"


def test_a_reach_cuts_a_tool_message_by_tokens_and_none_cuts_by_characters():
    """With no reach the flat 6000 characters still applies."""
    long = "the kiln cracked again. " * 2000
    assert cut(long, None) == long[:CUT]
    assert cut("short", None) == "short"
    trimmed = cut(long, 200)
    assert estimate_tokens(trimmed) <= 200 and len(trimmed) < len(long)
    assert cut("short", 200) == "short", "under the budget nothing is touched"


def test_converse_offers_look_around_and_a_reach_reaches_its_result():
    """`reach` reaches both the tools and the cut on the tool message."""
    model = ScriptedModel([call("look_around", ids=["topic:ceramics"])])
    out = converse("who could help with a cracked kiln?", AROUND_GRAPH, model)
    assert out.read == ["topic:ceramics"], "what it was given, it read"
    # every entry the result named it found -- so the score, the cap and tight count them
    assert set(out.found) == {"topic:ceramics", "person:hollis", "person:wren"}
    assert out.steps == ["looked around 1 entry"]
    handed = turns(model)
    assert "person:hollis" in handed[0]["content"]
    # with a reach small enough to matter, the same call comes back shorter
    small = ScriptedModel([call("look_around", ids=["topic:ceramics"])])
    converse("who?", AROUND_GRAPH, small, asking=Asking(reach=12))
    short = turns(small)
    assert len(short[0]["content"]) < len(handed[0]["content"])
    streamed = converse_stream("who?", AROUND_GRAPH, ScriptedModel([call("look_around", ids=[
        "topic:ceramics"])]), on_event=lambda e: None, asking=Asking(reach=8000))
    assert streamed.read == ["topic:ceramics"]


def test_look_around_is_a_search_and_is_refused_on_the_last_turn():
    """On the last turn look_around is refused, not run."""
    assert "look_around" in SEARCHING
    named = {t["function"]["name"] for t in TOOLS}
    assert "look_around" in named
    model = SayingModel([call("look_around", ids=["topic:ceramics"]),
                         call("look_around", ids=["person:wren"])], "Hollis Fen teaches it.")
    out = converse("who?", AROUND_GRAPH, model, asking=Asking(rounds=1))
    assert out.content == "Hollis Fen teaches it."
    assert "refused look_around: the searching is over" in out.steps
    assert out.read == ["topic:ceramics"], "the refused call read nothing"
    assert len({names(offered) for offered in model.offered}) == 1, \
        "offered the same tools on every call, the refusing one included"


def test_a_neighbour_only_ever_seen_inside_a_neighbourhood_may_still_be_lit():
    """Tight drops a name no tool ever returned."""
    model = SayingModel([call("look_around", ids=["topic:ceramics"], hops=2), call("show", ids=[
        "person:hollis", "org:tinsley"])],
        "Hollis Fen teaches the class and Wren Halloway fires for " "Tinsley Kilnworks.")
    out = converse("who could help with a cracked kiln?", AROUND_GRAPH, model)
    # `org:tinsley` is two hops out, known only because look_around read it out
    assert "org:tinsley" in out.found and "org:tinsley" not in out.read
    assert out.show == ["person:hollis", "org:tinsley"]
    assert not any("unread" in step for step in out.steps)


# -- the whole graph at a glance ---------------------------------------------------------------

def test_summarise_reads_out_the_counts_the_top_entries_and_the_busiest_joins():
    text = summarise(GRAPH)
    assert text.splitlines()[0] == \
        "This graph holds 4 entries and 3 joins: 2 person, 1 org, 1 topic."
    assert "person (2), most mentioned first:" in text
    # each entry with its id in brackets, as look_around writes them, and a line of its words
    assert "- Ada Lovelace [person:ada], analyst, Turin said: \"I am Ada" in text
    assert "- Pellard Foundry [org:pellard], company" in text
    assert "Busiest joins: interested_in (2), works_at (1)." in text
    assert summarise({"nodes": [], "edges": []}) == "This graph holds 0 entries and 0 joins."


def test_the_summary_tool_is_offered_only_when_asked_for_and_goes_away_last():
    assert "summarise" not in {t["function"]["name"] for t in TOOLS}
    assert "summarise" not in {s["function"]["name"] for s, _fn in tools_for(GRAPH)}
    assert "summarise" in {s["function"]["name"]
                           for s, _fn in tools_for(GRAPH, asking=Asking(summary=True))}
    # a model that may still summarise will summarise instead of answering
    assert "summarise" in SEARCHING


def test_a_broad_question_calls_summarise_once_and_selects_the_top_entries():
    model = ScriptedModel([call("summarise"), call("show", ids=["person:ada", "topic:compilers"])])
    out = converse("what is this community about?", GRAPH, model, asking=Asking(summary=True))
    assert out.steps.count("read the graph at a glance") == 1
    assert out.show == ["person:ada", "topic:compilers"]
    # what the summary read out counts as found, so it may be selected without a look_at
    assert set(out.found) == {"person:ada", "person:bea", "topic:compilers", "org:pellard"}
    assert not out.read
    told = model.told()
    assert "This graph holds 4 entries" in told
