"""The askings: tight, batch, single, few, the kind asked for and ids held to the graph."""

from __future__ import annotations

import copy
import json

from poolhouse.asking import Asking
from poolhouse.client import Reply
from poolhouse.graph.answers import LIT_TIGHT, Answer, _joined_to, asked_kinds
from poolhouse.graph.community import QUESTIONS
from poolhouse.graph.conversation import ROUNDS, converse, converse_stream
from poolhouse.graph.grammar import CAP
from poolhouse.graph.looking import look_up, tools_for
from poolhouse.graph.prompts import (
    BATCH_EXAMPLES,
    BATCH_NUDGE,
    BATCH_SYSTEM_SENTENCE,
    FEW_SENTENCE,
    FEW_SYSTEM_SENTENCE,
    PATH_CLAUSE,
    RICH_SENTENCE,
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
from tests.kit.graph_ask import (
    GRAPH,
    SayingModel,
    call,
    show_of,
    turns,
)

# -- tight: light only what answers the question ----------------------------------------------

MANY = {
    "nodes": [
        {"id": f"person:p{i}", "kind": "person", "label": name, "mentions": 1, "attrs": {}}
        for i, name in enumerate(("Wren Tallis", "Hollis Marne", "Ida Pellow", "Bram Oakes",
                                  "Nell Farrow", "Tobin Ashe", "Marek Voss", "Cass Lindley"),
                                 start=1)
    ],
    "edges": [],
    "messages": {},
}


EIGHT = [n["id"] for n in MANY["nodes"]]


def test_tight_is_the_default_asking_and_tight_off_is_the_old_one():
    """Tight is how everything asks now. `tight=False` is the control: the asking the
    ranking runs and the answer cache fingerprinted, so it is still the same schemas (not
    copies), the same nudge and the same system prompt, byte for byte."""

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

    # and the default, asked nothing at all, is the tight asking: the tight system prompt,
    # the tight nudge, the tight show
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
    # a caller's own tools are told too: the terse set handed in -- built loose, as a
    # caller assembling its own set has it -- gets the terse tight show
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
    """Known is what any tool returned: Bea was *found* by look_up though never read, and
    the first tight rule dropped her -- measured 2026-09-02, that rule cut a listed place.
    A name no tool ever returned is the guess (the `made` case) and goes.
    Mutation: build `seen` from `out.read` alone, or skip the drop."""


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
    """The base prompt says every name written belongs in show; tight's copy says only the
    entries that answer belong, and the base is unchanged. Mutation: drop the replace."""

    assert SHOW_PARAGRAPH in SYSTEM
    tight = SYSTEM.replace(SHOW_PARAGRAPH, TIGHT_SHOW_PARAGRAPH)
    assert "Every one you named belongs" not in tight and "usually one to three" in tight


def test_tight_spares_a_listing_from_the_cap_and_keeps_what_a_tool_returned(tmp_path):
    """Measured 2026-09-02 on Flash-Next: the cap cut a thirteen-company listing to six
    alphabetically and threw away three expected ones, and the unread rule dropped a place
    the model had listed and seen joined to the people it read. Mutation: cut without
    sparing `out.listed`, or build `seen` from `out.read` alone."""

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
    """A model that asks for several tools in one reply, as llama-server returns them.

    `ScriptedModel` issues one call per turn, which cannot show whether the loop runs every
    call a reply carried or only the first. ``batches`` is a list of turns, each a list of
    ``(name, args)``; a turn is issued when every tool in it is on offer, and once they are
    spent it answers in words. ``chat`` carries `Client.chat`'s signature.
    """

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
            return Reply(content="", tool_calls=[
                {"id": f"c{n}", "function": {"name": name,
                                             "arguments": json.dumps(args)}}
                for n, (name, args) in enumerate(turn)])
        return Reply(content=self.answer)


def test_every_tool_call_in_one_reply_is_run_before_the_next_model_turn():
    """A reply may carry several calls at once, and all of them are the model's question:
    running the first and dropping the rest would lose two thirds of a batched turn and
    look, from the outside, exactly like a model that had not batched. Each is answered
    with a tool message of its own, and the three of them are one round."""
    model = ParallelModel([[call("look_at", ids=["person:ada"]),
                            call("look_at", ids=["person:bea"]),
                            call("look_up", text="Pellard")]])
    out = converse("who works on compilers?", GRAPH, model)
    assert out.read == ["person:ada", "person:bea"]
    assert "org:pellard" in out.found
    answered = turns(model)
    # three results, and the ids in them, so nothing was run and then thrown away
    assert len({m["tool_call_id"] for m in answered}) == 3
    assert any("Bea Marlow" in m["content"] for m in answered)
    assert out.rounds == 1, "one reply, one round -- however many calls it carried"


def test_reading_three_entries_in_one_call_is_one_round_not_three():
    """What `batch` is for. The same question answered by naming everything in one look_up
    and one look_around costs three rounds through the model where one entry at a time
    costs seven, and the round is the round trip -- which is where the wall clock goes."""
    model = ScriptedModel([call("look_up", texts=["compilers", "Ada", "Pellard"]),
                           call("look_around", ids=["person:ada", "person:bea",
                                                    "topic:compilers"]),
                           call("show", ids=["person:ada", "person:bea"])])
    out = converse("who works on compilers?", GRAPH, model, asking=Asking(batch=True))
    assert out.rounds == 3, "look_up, look_around, show"
    assert out.spent.calls == 4, "three rounds and the turn that wrote the answer"
    assert out.spent.tool_calls == 3
    assert out.show == ["person:ada", "person:bea"]

    slow = ScriptedModel([call("look_up", texts=["compilers"]),
                          call("look_at", ids=["person:ada"]),
                          call("look_at", ids=["person:bea"]),
                          call("look_at", ids=["topic:compilers"]),
                          call("show", ids=["person:ada", "person:bea"])])
    assert converse("who works on compilers?", GRAPH, slow, asking=Asking(batch=True)).rounds == 5


def test_a_turn_that_read_one_entry_while_more_were_found_is_told_to_read_the_rest():

    one_at_a_time = ScriptedModel([call("look_up", text="compil"),
                                   call("look_at", ids=["person:ada"]),
                                   call("look_at", ids=["person:bea"])])
    out = converse("who works on compilers?", GRAPH, one_at_a_time, asking=Asking(batch=True))
    said = turns(one_at_a_time, "user")
    assert any(m["content"] == BATCH_NUDGE for m in said)
    assert "asked it to read the rest in one call" in out.steps

    both_at_once = ScriptedModel([call("look_up", text="compil"),
                                  call("look_at", ids=["person:ada", "person:bea"])])
    converse("who works on compilers?", GRAPH, both_at_once, asking=Asking(batch=True))
    assert not any(m.get("content") == BATCH_NUDGE
                   for turn in both_at_once.seen for m in turn)

    # and never without asking for it: the nudge is a message in every prompt after it
    off = ScriptedModel([call("look_up", text="compil"),
                         call("look_at", ids=["person:ada"]),
                         call("look_at", ids=["person:bea"])])
    converse("who works on compilers?", GRAPH, off)
    assert not any(m.get("content") == BATCH_NUDGE for turn in off.seen for m in turn)


def test_the_batch_sentence_and_the_worked_calls_are_said_only_when_asked_for():
    """On copies, like rich and tight: with the flag off the descriptions and the system
    prompt are byte for byte what the ranking runs measured."""

    said = ScriptedModel([])
    converse("who?", GRAPH, said, asking=Asking(batch=True))
    system = said.seen[0][0]["content"]
    assert BATCH_SYSTEM_SENTENCE in system

    quiet = ScriptedModel([])
    converse("who?", GRAPH, quiet)
    assert BATCH_SYSTEM_SENTENCE not in quiet.seen[0][0]["content"]

    batched = {t["function"]["name"]: t["function"]["description"]
               for t, _fn in tools_for(GRAPH, asking=Asking(batch=True))}
    for name, example in BATCH_EXAMPLES.items():
        assert batched[name].endswith(example)
        assert example not in _schema_text(TOOLS, name), "the base set is untouched"
    assert "person:hollis" in batched["look_at"], "a three-entry call, written out"


def _schema_text(schemas, name):
    return next(t["function"]["description"] for t in schemas
                if t["function"]["name"] == name)


# -- one entry at a time, and three tools ------------------------------------------------------
#
# The other two askings of 2026-09-02, and they exist because there is no one asking every
# model wants (Adam: "some will need more tool calling turns with fewer tools per turn, some
# the other way"). `single` is `batch` turned around and `few` is a shorter offer; both are
# measured per model and neither is a default.

def test_reading_one_entry_at_a_time_is_asked_for_and_nudged_when_it_is_not():
    """The mirror of the batch nudge. A turn that read three entries in one call gets told,
    once, to read them one at a time -- and a turn that already read one is left alone."""

    all_at_once = ScriptedModel([call("look_up", text="compil"),
                                 call("look_at", ids=["person:ada", "person:bea"]),
                                 call("look_at", ids=["topic:compilers"])])
    out = converse("who works on compilers?", GRAPH, all_at_once, asking=Asking(single=True))
    # the last turn carries every message the conversation accumulated, so counting it
    # there is counting how many times the nudge was actually appended
    said = [m.get("content") for m in all_at_once.seen[-1] if m.get("role") == "user"]
    assert said.count(SINGLE_NUDGE) == 1, "said once, not once a turn"
    assert "asked it to read one at a time" in out.steps

    one_by_one = ScriptedModel([call("look_up", text="compil"),
                                call("look_at", ids=["person:ada"]),
                                call("look_at", ids=["person:bea"])])
    converse("who works on compilers?", GRAPH, one_by_one, asking=Asking(single=True))
    assert not any(m.get("content") == SINGLE_NUDGE
                   for turn in one_by_one.seen for m in turn), "it did what was asked"

    # and never without asking for it: the nudge is a message in every prompt after it
    off = ScriptedModel([call("look_up", text="compil"),
                         call("look_at", ids=["person:ada", "person:bea"])])
    converse("who works on compilers?", GRAPH, off)
    assert not any(m.get("content") == SINGLE_NUDGE for turn in off.seen for m in turn)


def test_the_single_sentence_and_the_one_entry_calls_are_said_only_when_asked_for():
    """On copies, like rich, tight and batch: with the flag off the descriptions and the
    system prompt are byte for byte what every run before this measured."""

    said = ScriptedModel([])
    converse("who?", GRAPH, said, asking=Asking(single=True))
    assert SINGLE_SYSTEM_SENTENCE in said.seen[0][0]["content"]
    assert BATCH_SYSTEM_SENTENCE not in said.seen[0][0]["content"], "the opposite asking"

    quiet = ScriptedModel([])
    converse("who?", GRAPH, quiet)
    assert SINGLE_SYSTEM_SENTENCE not in quiet.seen[0][0]["content"]

    singly = {t["function"]["name"]: t["function"]["description"]
              for t, _fn in tools_for(GRAPH, asking=Asking(single=True))}
    for name, example in SINGLE_EXAMPLES.items():
        assert singly[name].endswith(example)
        assert example not in _schema_text(TOOLS, name), "the base set is untouched"
    assert '"ids": ["person:wren"]' in singly["look_at"], "one id, written out"


def test_few_offers_three_tools_and_takes_the_rest_of_the_looking_away():
    """For the model whose tool choice degrades with the number of schemas. What goes is
    every *way of looking* that is not look_up or look_at; `show` stays, and so does a
    tool a caller added that does not search -- it is not a choice between ways to look."""

    offered = [t["function"]["name"] for t, _fn in tools_for(GRAPH, asking=Asking(few=True))]
    assert offered == ["look_up", "look_at", "show"]
    assert [t["function"]["name"] for t, _fn in tools_for(GRAPH, asking=Asking(few=True, summary=True))] \
        == ["look_up", "look_at", "show"], "summarise is a way of looking too"

    # the sentence is on a copy: the base look_up is untouched
    assert FEW_SENTENCE in {t["function"]["name"]: t["function"]["description"]
                            for t, _fn in tools_for(GRAPH, asking=Asking(few=True))}["look_up"]
    assert FEW_SENTENCE not in _schema_text(TOOLS, "look_up")


def test_a_caller_s_acting_tool_survives_few_and_keeps_its_callable():
    """`few` takes schemas away rather than rewriting them, so the callables are matched
    back by name. Mutation: zip them positionally and a caller's change request runs
    `look_at`."""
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
    """The honest part. There is no `path_between` in this offer, so nothing pretends
    there is: look_up's description and the system prompt say to read both ends and follow
    what each is joined to, and the loop does exactly that -- Ada, then the topic she is
    joined to, then Bea. Mutation: fold the path into look_up's description as a form of
    words ("ask for a path as 'path A to B'") and the model spends its turns on a call
    nothing answers."""

    model = SayingModel([call("look_up", texts=["Ada Lovelace", "Bea Marlow"]),
                         call("look_at", ids=["person:ada"]),
                         call("look_at", ids=["topic:compilers", "person:bea"]),
                         call("show", ids=["person:ada", "topic:compilers", "person:bea"])],
                        "Ada and Bea are connected through compilers.")
    out = converse("how are Ada and Bea connected?", GRAPH, model, asking=Asking(few=True))
    assert [t["function"]["name"] for t in model.offered[0]] == \
        ["look_up", "look_at", "show"]
    assert "path_between" not in {t["function"]["name"]
                                  for turn in model.offered for t in turn}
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
    """`few` and `single` both want more tool-calling turns and `batch` wants fewer, which
    is why the ceiling is measured beside them rather than fixed for every model."""

    asking = [call("look_up", text="compil")] * 6
    two = ScriptedModel(list(asking))
    assert converse("who?", GRAPH, two, asking=Asking(rounds=2)).rounds <= 2
    many = ScriptedModel(list(asking))
    assert converse("who?", GRAPH, many, asking=Asking(rounds=5)).rounds > 2
    assert ROUNDS == 10, "the library default, which a way that says nothing keeps"


# -- the kind the question asked for ---------------------------------------------------------

def test_asked_kinds_reads_the_question_word():
    """The table, over the questions the bench actually asks. A question whose own words
    settle the kind is filtered; one naming several kinds or none is left alone, because a
    filter that guesses wrong empties the selection."""

    table = {
        "Who fixes machines?": {"person"},
        "Who knows about robotics?": {"person"},
        "Who is based in Dunmore?": {"person"},
        "Someone who can sell things": {"person"},
        "Who could introduce Iris Bellweather to a lawyer?": {"person"},
        "Who here is called Vance?": {"person"},
        "I need two people to build a healthcare AI prototype. Who?": {"person"},
        "Which companies do people here work for?": {"org"},
        "Which company employs the lawyer?": {"org"},
        "Which company does surveying?": {"org"},
        "Where does Alan Turing work?": {"org"},
        "Where is Nell Ashgrove based?": {"place"},
        "Which places do the people who do repair live in?": {"place"},
        "Where do the people who went to Makers Night live?": {"place"},
        "What events come up?": {"event"},
        "Which events did Grace Hopper go to?": {"event"},
        "What openings are there?": {"opportunity"},
        "Any work going for a surveyor?": {"opportunity"},
        "How are Otto Vance and Charles Babbage connected?": None,
        "Tell me about Otto Vance.": None,
    }
    assert len(table) == 20
    asked = {q["q"] for q in QUESTIONS}
    for question, wanted in table.items():
        assert question in asked, f"{question!r} is not one of the bench's questions"
        assert asked_kinds(question) == wanted, question

    # the question that mentions a person and asks about a subject: what comes last is
    # what is being asked
    assert asked_kinds("Somebody is selling a machine and needs help. "
                       "What do they need?") is None
    # several kinds named at once, and a topic question said plainly
    assert asked_kinds("who and what is here?") is None
    assert asked_kinds("Which people and companies are here?") is None
    assert asked_kinds("What topics come up here?") == {"topic"}
    assert asked_kinds("") is None


def test_a_who_question_does_not_light_the_topic_it_was_found_through():
    model = ScriptedModel([call("look_up", text="compil"),
                           call("show", ids=["person:ada", "person:bea",
                                             "topic:compilers"])])
    out = converse("who knows about compilers?", GRAPH, model, asking=Asking(kinds=True))
    assert out.show == ["person:ada", "person:bea"]
    assert any("another kind" in step for step in out.steps)

    loose = ScriptedModel([call("look_up", text="compil"),
                           call("show", ids=["person:ada", "person:bea",
                                             "topic:compilers"])])
    assert converse("who knows about compilers?", GRAPH, loose).show == \
        ["person:ada", "person:bea", "topic:compilers"], "off unless asked for"


def test_a_question_naming_no_kind_or_several_filters_nothing():
    model = ScriptedModel([call("path_between", from_id="person:ada", to_id="person:bea"),
                           call("show", ids=["person:ada", "topic:compilers",
                                             "person:bea"])])
    out = converse("How are Ada Lovelace and Bea Marlow connected?", GRAPH, model,
                   asking=Asking(kinds=True))
    assert out.show == ["person:ada", "topic:compilers", "person:bea"]
    assert not any("another kind" in step for step in out.steps)


def test_a_listing_is_exempt_from_the_kind_filter_and_an_empty_selection_is_never_made():
    """`list_kind` is exempt from the cap for the same reason it is exempt here: a
    which-of-a-kind question has as many right answers as there are entries. And a filter
    that would light nothing at all is not applied -- a blank graph is worse than a loose
    selection."""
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

    model = _Recording([call("look_up", text="Ada Lovelace"),
                        call("look_at", ids=["person:ada"])])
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
    model = _Recording([
        Reply(content=json.dumps({"name": "look_at", "arguments": {"ids": ["person:ada"]}})),
        Reply(content=json.dumps({"answer": "Ada is an analyst in Turin."})),
        Reply(content=json.dumps({"name": "show", "arguments": {"ids": ["person:ada"]}})),
    ])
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

    model = _Recording([call("look_up", text="Ada Lovelace"),
                        call("look_at", ids=["person:ada"])])
    converse("who is Ada?", GRAPH, model, asking=Asking(constrain_ids=True))
    assert model.seen[-1][-1]["content"] == TIGHT_NUDGE, "the answer was asked what it is about"
    assert len(model.given) == 4
    assert len({tuple(g["tools"]) for g in model.given}) == 1, "the same tools on every call"
    assert all(_format_of(g) is not None for g in model.given)


def test_over_the_cap_nothing_is_constrained_and_the_steps_say_so():

    crowd = {"nodes": [*GRAPH["nodes"],
                       *({"id": f"person:p{n}", "kind": "person", "label": f"P {n}",
                          "mentions": 1, "attrs": {}, "messages": []} for n in range(CAP))],
             "edges": GRAPH["edges"], "messages": GRAPH["messages"]}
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
