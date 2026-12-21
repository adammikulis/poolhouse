"""The tools a question is answered with, what is lit, and how an answer streams."""

from __future__ import annotations

from poolhouse.asking import Asking
from poolhouse.client import Reply
from poolhouse.graph.answers import Answer
from poolhouse.graph.conversation import converse, converse_stream
from poolhouse.graph.looking import look_at, look_up, path_between, tools_for
from poolhouse.graph.prompts import OVER
from poolhouse.graph.replies import is_working
from poolhouse.testing import ScriptedModel
from tests.kit.graph_ask import (
    GRAPH,
    SCRATCH,
    Answering,
    Playing,
    call,
    names,
    refused,
    saying,
    told_to_stop,
    turns,
    use,
)


def test_look_up_finds_by_name_then_by_attribute_then_by_what_was_said():
    assert [r["id"] for r in look_up(GRAPH, "Ada Lovelace")] == ["person:ada"]
    assert next(r["id"] for r in look_up(GRAPH, "compil")) == "topic:compilers"
    assert [r["id"] for r in look_up(GRAPH, "Turin")] == ["person:ada"]
    # both the topic and the person carry that message, and both are honest answers
    assert {r["id"] for r in look_up(GRAPH, "mostly")} == {"person:bea", "topic:compilers"}
    assert look_up(GRAPH, "  ") == []
    assert look_up(GRAPH, "nothing here") == []


def test_look_at_reads_out_what_is_held_including_what_was_said():
    text = look_at(GRAPH, ["person:ada", "person:nobody"])
    assert "Ada Lovelace (person)" in text and "analyst" in text and "Turin" in text
    assert "interested_in compilers" in text and "works_at Pellard Foundry" in text
    assert 'said: "I am Ada' in text
    assert look_at(GRAPH, []) == ""


def test_path_between_reads_as_a_chain():
    out = path_between(GRAPH, "person:ada", "person:bea")
    assert out["path"] == ["person:ada", "topic:compilers", "person:bea"]
    assert out["reads"] == "Ada Lovelace → compilers → Bea Marlow"
    assert path_between(GRAPH, "person:ada", "org:nowhere")["path"] == []


def test_what_the_model_touched_is_what_comes_back():
    model = ScriptedModel([call("look_up", text="Ada Lovelace"),
                           call("path_between", from_id="person:ada", to_id="person:bea")])
    out = converse("how are they connected?", GRAPH, model)
    assert isinstance(out, Answer)
    assert out.ids == ["person:ada", "topic:compilers", "person:bea"]
    assert out.steps == ["looked up 'Ada Lovelace'", "traced a path"]
    assert out.content == "Ada and Bea both work on compilers."
    # the tool's answer was actually put in front of the model
    tool_turns = turns(model)
    assert any("topic:compilers" in m["content"] for m in tool_turns)


def test_an_id_the_model_invents_is_not_lit_up():
    model = ScriptedModel([call("look_at", ids=["person:ada", "person:ghost"])])
    out = converse("who?", GRAPH, model)
    assert out.ids == ["person:ada"]


def test_a_tool_the_caller_adds_is_offered_and_called():
    seen = {}

    def census(args):
        seen["args"] = dict(args)
        return {"people": 2}

    schema = {"type": "function", "function": {
        "name": "head_count",
        "description": "How many entries of a kind the graph holds.",
        "parameters": {"type": "object", "properties": {"kind": {"type": "string"}},
                       "required": ["kind"]}}}
    model = ScriptedModel([call("head_count", kind="person")])
    out = converse("how many people?", GRAPH, model,
                   tools=[*tools_for(GRAPH), (schema, census)])
    assert seen["args"] == {"kind": "person"}
    assert out.steps == ["used head_count"]
    tool_turns = turns(model)
    assert any('"people": 2' in m["content"] for m in tool_turns)


def test_what_was_read_is_told_apart_from_what_was_merely_found():
    model = ScriptedModel([call("look_up", text="compil"),
                           call("look_at", ids=["person:bea"])])
    out = converse("what does Bea do?", GRAPH, model, limit=2)
    assert out.found == ["topic:compilers", "person:ada", "person:bea"]
    assert out.read == ["person:bea"]
    assert out.path == []
    # the cap keeps what was read; only what was merely found falls off
    assert out.ids == ["person:bea", "topic:compilers"]


def test_a_question_needing_no_tools_still_answers():
    out = converse("hello", GRAPH, ScriptedModel([]))
    assert out.ids == [] and out.steps == [] and out.content


def test_running_out_of_rounds_still_answers():
    """The last reply of an exhausted loop is a tool call; the question still deserves words."""
    asking = [call("look_up", text="Ada Lovelace")] * 3
    model = ScriptedModel(asking)
    out = converse("who?", GRAPH, model, asking=Asking(rounds=2))
    assert out.content == "Ada and Bea both work on compilers."
    assert out.ids == ["person:ada"]
    # two rounds of tools, the search refused on the final turn, the answer, and the ask
    # for what to light
    assert len(model.seen) == 5
    assert "refused look_up: the searching is over" in out.steps


class Recording:
    """Wraps a model, keeping the tool names and the system message of every call."""

    def __init__(self, model):
        self.model = model
        self.tools: list[tuple[str, ...]] = []
        self.systems: list[str] = []

    def chat(self, messages, tools=None, **kw):
        self.tools.append(names(tools))
        first = messages[0] if messages else {}
        self.systems.append(str(first.get("content")) if first.get("role") == "system" else "")
        return self.model.chat(messages, tools=tools, **kw)


def _same_prefix(recording, *, calls):
    assert len(recording.tools) == calls, f"{len(recording.tools)} calls, not {calls}"
    assert len(set(recording.tools)) == 1, f"the tools changed between calls: {recording.tools}"
    assert "look_up" in recording.tools[0] and "show" in recording.tools[0]
    assert len(set(recording.systems)) == 1, "the system message changed between calls"


def test_every_call_in_a_question_offers_the_same_tools_and_the_same_system_message():
    """A prompt cache holds from the first byte that differs, and the tools block comes
    before every message; so no call in a question -- the final turn, the ask for what to
    light, the ask for the answer the notes were working towards, the one sent back to
    search -- offers a different tool list, and none changes the system message.
    Mutation: offer only the acting tools on the final turn, or only `show` when asking
    what to light."""
    # ran out of rounds: two searches, the refused one, the answer, the ask for what to light
    over = Recording(ScriptedModel([call("look_up", text="Ada"), call("look_up", text="Bea"),
                                    call("look_up", text="compilers")]))
    out = converse("who?", GRAPH, over, asking=Asking(rounds=2))
    assert out.content == ScriptedModel.ANSWER
    _same_prefix(over, calls=5)

    # answered in prose without saying what to light: the search, the answer, the ask
    asked = Recording(ScriptedModel([call("look_at", ids=["person:ada"])]))
    out = converse("who?", GRAPH, asked)
    assert out.content == ScriptedModel.ANSWER
    _same_prefix(asked, calls=3)

    # answered with its notes: the search, the notes, the ask for the answer, what to light
    planning = saying(use(("look_at", {"ids": ["person:ada"]})),
                      Reply(content="We need to answer: who works on compilers. Need to check."),
                      Reply(content="Ada Lovelace has spent years on compilers."))

    noted = Recording(planning)
    out = converse("who?", GRAPH, noted)
    assert out.content == "Ada Lovelace has spent years on compilers."
    _same_prefix(noted, calls=4)

    # answered without searching and sent back to look: the answer, the second one
    memory = Recording(ScriptedModel([]))
    converse("who?", GRAPH, memory)
    _same_prefix(memory, calls=2)


def test_the_final_turn_is_told_the_searching_is_over_and_refuses_a_search_once():
    """A search called after being told is not run: its tool message says the searching is
    over, and the turn after that is the answer. One refusal; a model that searches again
    after it gets the plain nudge that already exists."""

    # searches until refused, then answers
    deaf = Playing(lambda _, messages: Reply(content="Ada works on compilers.") if refused(messages)
                   else use(("look_at", {"ids": ["person:bea"]})))

    out = converse("who?", GRAPH, deaf, asking=Asking(rounds=1))
    assert out.content == "Ada works on compilers."
    assert out.steps.count("refused look_at: the searching is over") == 1
    assert out.read == ["person:bea"], "the refused call read nothing"
    # what the model saw: told as the user, then refused as the tool it called
    told = [m for m in deaf.seen[-1] if m.get("role") == "user" and m.get("content") == OVER]
    assert len(told) == 1
    refusal = [m for m in deaf.seen[-1] if m.get("role") == "tool" and "refused" in str(m["content"])]
    assert len(refusal) == 1 and OVER in refusal[0]["content"]
    assert deaf.seen[-1].index(told[0]) < deaf.seen[-1].index(refusal[0])

    # never stops searching; the plain nudge is the only thing it answers
    stubborn = Playing(lambda _, messages: Reply(content="Nothing more to find.")
                       if any("plain words" in str(m.get("content")) for m in messages if m.get("role") == "user")
                       else use(("look_up", {"text": "Ada"})))

    out = converse("who?", GRAPH, stubborn, asking=Asking(rounds=1))
    assert out.content == "Nothing more to find."
    assert out.steps.count("refused look_up: the searching is over") == 1


def test_held_entries_are_named_to_the_model_by_label_and_id():
    model = ScriptedModel([])
    converse("and what else?", GRAPH, model, highlighted=["person:ada", "topic:compilers"])
    system = model.seen[0][0]["content"]
    assert "Currently highlighted: Ada Lovelace (person:ada), compilers (topic:compilers)" in system


def test_a_follow_up_that_re_reads_held_keeps_it_in_the_answer():
    model = ScriptedModel([call("look_at", ids=["person:ada"]),
                           call("look_up", text="Bea Marlow")])
    out = converse("also show Bea", GRAPH, model, highlighted=["person:ada"])
    assert out.ids == ["person:ada", "person:bea"]


def test_a_subject_change_does_not_drag_held_along():
    model = ScriptedModel([call("look_up", text="Pellard")])
    out = converse("what is Pellard Foundry?", GRAPH, model, highlighted=["person:ada", "person:bea"])
    assert out.ids == ["org:pellard"]


def test_an_unknown_held_id_is_dropped_silently():
    model = ScriptedModel([])
    out = converse("hello", GRAPH, model, highlighted=["person:ghost"])
    assert out.ids == []
    assert "Currently highlighted" not in model.seen[0][0]["content"]


def test_a_model_that_goes_quiet_is_told_to_answer():
    """Rounds exhausted, the no-tools re-ask comes back empty: one plain nudge gets words."""

    class Quiet(ScriptedModel):
        def __init__(self, script):
            super().__init__(script)
            self.silences = 1

        def chat(self, messages, tools=None, **kw):
            # the answering turn is the one told the searching is over
            if told_to_stop(messages) and self.silences:
                self.silences -= 1
                self.seen.append(list(messages))
                return Reply(content="")
            return super().chat(messages, tools=tools, **kw)

    model = Quiet([("look_up", {"text": "compilers"})] * 3)
    out = converse("who works on compilers?", GRAPH, model, asking=Asking(rounds=5))
    assert out.content
    assert any("plain words" in m["content"] for said in model.seen for m in said)


def test_a_model_that_stops_calling_tools_without_answering_is_nudged():
    """It ran its tools, then returned an empty message rather than an answer."""

    said = iter([Reply(content="   ")])

    model = Answering([("look_up", {"text": "compilers"})],
                      lambda _: next(said, Reply(content="Ada works on compilers.")))
    out = converse("who works on compilers?", GRAPH, model, asking=Asking(rounds=5))
    assert out.content == "Ada works on compilers."
    assert any("plain words" in m["content"] for said in model.seen for m in said)


def test_an_answer_left_in_the_thinking_channel_is_asked_for_again():
    """gpt-oss can put everything in the reasoning channel and none in content."""

    said = iter([Reply(content="", thinking=SCRATCH)])

    model = Answering([call("look_at", ids=["person:ada"])],
                      lambda _: next(said, Reply(content="Ada works on compilers.")))
    out = converse("who works on compilers?", GRAPH, model)
    assert out.content == "Ada works on compilers."
    # recovered by whichever ask reached it first — the plain nudge or the one that offers
    # the notes back; both are asking for the answer rather than printing the working
    said = [m["content"] for turn in model.seen for m in turn]
    assert any("plain words" in x or "working towards" in x for x in said)


def test_the_working_out_is_never_shown_as_the_answer():
    """A scratchpad reads as a broken machine: say plainly that no answer came."""


    out = converse("who works on compilers?", GRAPH, Answering([call("look_at", ids=["person:ada"])],
                                                              lambda _: Reply(content="", thinking=SCRATCH)))
    assert SCRATCH not in out.content
    assert "did not finish an answer" in out.content
    assert out.read == ["person:ada"]


def test_a_model_that_only_searched_gets_the_top_finds_read_to_it():
    """All look_ups and no look_at: the finds are read out before the final ask."""

    def read_out(messages):
        if any("What the graph holds" in str(m.get("content") or "") for m in messages if m.get("role") == "user"):
            return Reply(content="Ada and Bea, going by what they said.")
        return Reply(content="")

    model = Answering([call("look_up", text="compilers")] * 3, read_out)
    out = converse("who works on compilers?", GRAPH, model, asking=Asking(rounds=3))
    assert out.content == "Ada and Bea, going by what they said."
    assert out.read == ["topic:compilers", "person:ada", "person:bea"]
    assert out.steps[-1] == "read the top 3 finds"
    handed = [m["content"] for turn in model.seen for m in turn]
    assert any("Ada Lovelace (person)" in x and "plain words" in x for x in handed)


def test_streaming_reports_tools_and_the_answer_in_order():
    events = []
    model = ScriptedModel([call("look_up", text="Ada Lovelace"),
                           call("look_at", ids=["person:ada"])])
    out = converse_stream("who is Ada?", GRAPH, model, on_event=events.append)
    assert [e["event"] for e in events] \
        == ["tool", "tool_result", "tool", "tool_result", "answer", "done"]
    assert events[0] == {"event": "tool", "name": "look_up", "detail": "'Ada Lovelace'"}
    assert events[1] == {"event": "tool_result", "name": "look_up", "count": 1}
    assert events[2]["detail"] == "1 id"
    assert events[4]["text"] == out.content == "Ada and Bea both work on compilers."
    assert out.ids == ["person:ada"]


def test_streaming_passes_deltas_through_as_they_arrive():
    """A client whose chat takes on_delta streams thinking and answer piece by piece."""

    class Streamer:
        def chat(self, messages, tools=None, on_delta=None, **kw):
            for piece in ("weigh ", "it up"):
                on_delta("thinking", piece)
            for piece in ("Ada works ", "on compilers."):
                on_delta("content", piece)
            return Reply(content="Ada works on compilers.", thinking="weigh it up")

    events = []
    out = converse_stream("who?", GRAPH, Streamer(), on_event=events.append)
    # it answered without searching, so it is sent back to look once and streams again; the
    # reader is told to start over rather than have the second answer appended to the first
    assert [e["event"] for e in events] \
        == ["thinking", "thinking", "answer", "answer",
            "restart", "thinking", "thinking", "answer", "answer", "done"]
    assert [e.get("text") for e in events[:2]] == ["weigh ", "it up"]
    assert [e.get("text") for e in events[2:4]] == ["Ada works ", "on compilers."]
    assert out.content == "Ada works on compilers."


def test_a_streamed_answer_that_did_search_is_not_restarted():
    """The restart is for an answer built on nothing, not for every answer."""

    model = ScriptedModel([call("look_at", ids=["person:ada"]),
                           call("show", ids=["person:ada"])])
    events = []
    out = converse_stream("who?", GRAPH, model, on_event=events.append)
    assert "restart" not in [e["event"] for e in events]
    assert out.read == ["person:ada"]
    assert out.content == "Ada and Bea both work on compilers."


def test_a_client_without_deltas_still_streams_whole_pieces():
    """The scripted client ignores on_delta; its thinking and answer arrive as one event
    each."""


    events = []
    out = converse_stream("who?", GRAPH, saying(Reply(content="Nobody here.", thinking="an empty room")), on_event=events.append)
    assert [e["event"] for e in events] \
        == ["thinking", "answer", "restart", "thinking", "answer", "done"]
    assert events[0]["text"] == "an empty room"
    assert events[1]["text"] == "Nobody here."
    assert out.content == "Nobody here."       # it declined to look again, so it stands


def test_show_is_what_the_answer_is_about_not_what_was_opened():
    """The tools' working is not the answer, and lighting the working hides the answer.

    A question about people is answered by reading the topic they share — so `read` holds a
    topic, and the people are named from what it returned. Lighting `read` lit the topic and
    left the people dark, which is what a reader saw on the live page.
    """
    model = ScriptedModel([call("look_at", ids=["topic:compilers"]),
                           call("show", ids=["person:ada", "person:bea"])])
    out = converse("who works on compilers?", GRAPH, model)
    assert out.show == ["person:ada", "person:bea"]
    assert out.read == ["topic:compilers"]
    assert "topic:compilers" not in out.show


def test_show_refuses_an_id_the_model_invented():
    model = ScriptedModel([call("show", ids=["person:ada", "person:nobody", "person:ada"])])
    out = converse("who?", GRAPH, model)
    assert out.show == ["person:ada"]


def test_a_held_entry_the_answer_never_names_is_not_shown():
    """Held entries are told to the model so it knows what the reader is looking at.

    It reads them, so they land in ``read`` — which is exactly how a previous answer's nodes
    kept lighting up a turn later. They reach ``show`` only if the model puts them there.
    """
    model = ScriptedModel([call("look_at", ids=["org:pellard"]),
                           call("show", ids=["person:bea"])])
    out = converse("what about Bea?", GRAPH, model, highlighted=["org:pellard"])
    assert "org:pellard" in out.read
    assert out.show == ["person:bea"]


def test_show_says_what_it_lit_and_is_capped_like_ids():
    model = ScriptedModel([call("show", ids=["person:ada", "person:bea"])])
    out = converse("who?", GRAPH, model, limit=1)
    assert out.show == ["person:ada"]
    assert "selected 2 entries" in out.steps
    one = ScriptedModel([call("show", ids=["person:ada"])])
    assert "selected 1 entry" in converse("who?", GRAPH, one).steps


def test_show_is_offered_as_a_tool_over_any_graph():
    names = [(s.get("function") or {}).get("name") for s, _ in tools_for(GRAPH)]
    assert "show" in names
    # a finder replaces look_up's callable and must not drop the others
    swapped = [(s.get("function") or {}).get("name")
               for s, _ in tools_for(GRAPH, finder=lambda t: [])]
    assert swapped == names


def test_a_streamed_answer_carries_show_too():
    events = []
    model = ScriptedModel([call("show", ids=["person:ada"])])
    out = converse_stream("who?", GRAPH, model, on_event=events.append)
    assert out.show == ["person:ada"]
    assert {e["event"] for e in events} >= {"tool", "tool_result", "done"}


def test_notes_are_never_handed_back_as_the_answer():
    """A model that spends its whole budget planning replies with the plan.

    The empty-reply guard never fired, because the reply was not empty — it was
    "We need to answer: ... Search for X again maybe missing.", printed to the reader
    as the answer. Notes are notes however they arrive.
    """

    notes = ["We need to answer: who can do this. Need people with both.",
             "Let me look up the names first.",
             "From data: one person is interested in it.",
             "Okay, so the question is about two things.",
             "The user asks who could help."]
    answers = ["Ada Lovelace is the one to ask; she has spent years on compilers.",
               "Nobody in the graph does both.",
               "The graph does not answer that.",
               "Two members stand out, and we need not look further than them."]
    assert [is_working(x) for x in notes] == [True] * len(notes)
    assert [is_working(x) for x in answers] == [False] * len(answers)


def test_a_reply_that_is_only_notes_is_asked_again():
    model = saying(use(("look_at", {"ids": ["person:ada"]})),
                   Reply(content="We need to answer: who works on compilers. Need to check."),
                   Reply(content="Ada Lovelace has spent years on compilers."))

    out = converse("who works on compilers?", GRAPH, model)
    assert out.content == "Ada Lovelace has spent years on compilers."
    assert "answered with its notes, so was asked again" in out.steps


def test_look_up_takes_several_words_in_one_call():
    """A staffing question needs a lookup per skill; one at a time spends every round."""
    model = ScriptedModel([call("look_up", texts=["compilers", "Bea Marlow"]),
                           call("show", ids=["person:bea"])])
    out = converse("who works on compilers?", GRAPH, model)
    assert set(out.found) == {"topic:compilers", "person:ada", "person:bea"}
    assert "looked up 'compilers', 'Bea Marlow'" in out.steps
    # the single-word form still works, and a word that matches nothing says so
    one = ScriptedModel([call("look_up", text="compilers")])
    assert converse("?", GRAPH, one).found == ["topic:compilers", "person:ada", "person:bea"]


def test_a_finder_is_batched_the_same_way():
    seen = []

    def finder(text):
        seen.append(text)
        return [{"id": "person:ada", "label": "Ada Lovelace", "kind": "person"}]

    tools = tools_for(GRAPH, finder=finder)
    model = ScriptedModel([call("look_up", texts=["one", "two"])])
    out = converse("?", GRAPH, model, tools=tools, finder=finder)
    assert seen == ["one", "two"]
    assert out.found == ["person:ada"]


def test_the_step_names_what_found_the_hits_when_they_say():
    """`search.hybrid` says on each hit which voters found it; the step carries those
    through to `why`, which is what the page's folded trace reads."""
    def finder(text):
        return [{"id": "person:ada", "label": "Ada Lovelace", "kind": "person",
                 "matched": ["label", "words"]},
                {"id": "topic:compilers", "label": "compilers", "kind": "topic",
                 "matched": ["meaning"]}]

    tools = tools_for(GRAPH, finder=finder)
    model = ScriptedModel([call("look_up", text="who writes compilers?")])
    out = converse("?", GRAPH, model, tools=tools, finder=finder)

    assert "looked up 'who writes compilers?' by label, words, meaning" in out.why


def test_a_finder_that_does_not_say_how_it_matched_leaves_the_step_as_it_was():
    """The mutation of the test above: `look_up`'s own hits carry no `matched`, and the
    step reads exactly as it always did."""
    model = ScriptedModel([call("look_up", text="compilers")])

    assert converse("?", GRAPH, model).why == "looked up 'compilers'"
