"""Asking a graph: the tools, what is lit, streaming and the turns of one question."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from poolhouse.asking import Asking
from poolhouse.client import Reply
from poolhouse.graph.answers import Answer
from poolhouse.graph.community import graph as invented
from poolhouse.graph.conversation import converse, converse_stream
from poolhouse.graph.looking import LISTED, list_kind, look_at, look_up, path_between, tools_for
from poolhouse.graph.prompts import (
    EARLIER,
    OVER,
    RECALLED,
    SEARCHING,
    SHOW_PARAGRAPH,
    SUMMARY_PROMPTS,
    SYSTEM,
    TERSE,
    TIGHT_SHOW_PARAGRAPH,
    TIGHT_SYSTEM_SENTENCE,
    TOOL_PROMPTS,
    TOOLS,
    prompts_for,
    routing_prompts,
    schema_for,
)
from poolhouse.graph.replies import is_working, spoken_show, without_notes
from poolhouse.graph.route import rank
from poolhouse.testing import ScriptedModel
from poolhouse.testing.embedding import bag_of_words_embedder
from tests.kit.graph_ask import (
    GRAPH,
    SCRATCH,
    Answering,
    Playing,
    call,
    names,
    picture_tool,
    refused,
    saying,
    tiny_png,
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
    schema = {"type": "function", "function": {"name": "head_count",
        "description": "How many entries of a kind the graph holds.", "parameters": {
        "type": "object", "properties": {"kind": {"type": "string"}}, "required": ["kind"]}}}
    model = ScriptedModel([call("head_count", kind="person")])
    out = converse("how many people?", GRAPH, model, tools=[*tools_for(GRAPH), (schema, census)])
    assert seen["args"] == {"kind": "person"}
    assert out.steps == ["used head_count"]
    tool_turns = turns(model)
    assert any('"people": 2' in m["content"] for m in tool_turns)


def test_what_was_read_is_told_apart_from_what_was_merely_found():
    model = ScriptedModel([call("look_up", text="compil"), call("look_at", ids=["person:bea"])])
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
    # two tool rounds, a refused search, the answer, and the ask for what to light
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
    """No call in a question changes the tools or system message, which keeps the prompt cache."""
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
    """A search after being told is refused once; then the plain nudge applies."""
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
    model = ScriptedModel([call("look_at", ids=["person:ada"]), call("look_up", text="Bea Marlow")])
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
    # recovered by whichever ask reached it first, the nudge or the notes offered back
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
    # sent back to search once, so the stream restarts rather than appending
    assert [e["event"] for e in events] == ["thinking", "thinking", "answer", "answer", "restart",
        "thinking", "thinking", "answer", "answer", "done"]
    assert [e.get("text") for e in events[:2]] == ["weigh ", "it up"]
    assert [e.get("text") for e in events[2:4]] == ["Ada works ", "on compilers."]
    assert out.content == "Ada works on compilers."


def test_a_streamed_answer_that_did_search_is_not_restarted():
    """The restart is for an answer built on nothing, not for every answer."""
    model = ScriptedModel([call("look_at", ids=["person:ada"]), call("show", ids=["person:ada"])])
    events = []
    out = converse_stream("who?", GRAPH, model, on_event=events.append)
    assert "restart" not in [e["event"] for e in events]
    assert out.read == ["person:ada"]
    assert out.content == "Ada and Bea both work on compilers."


def test_a_client_without_deltas_still_streams_whole_pieces():
    """The scripted client ignores on_delta; its thinking and answer arrive as one event each."""
    events = []
    out = converse_stream("who?", GRAPH, saying(Reply(content="Nobody here.", thinking="an empty room")), on_event=events.append)
    assert [e["event"] for e in events] \
        == ["thinking", "answer", "restart", "thinking", "answer", "done"]
    assert events[0]["text"] == "an empty room"
    assert events[1]["text"] == "Nobody here."
    assert out.content == "Nobody here."       # it declined to look again, so it stands


def test_show_is_what_the_answer_is_about_not_what_was_opened():
    """The tools' working is not the answer, and lighting the working hides the answer."""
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
    """Held entries are told to the model so it knows what the reader is looking at."""
    model = ScriptedModel([call("look_at", ids=["org:pellard"]), call("show", ids=["person:bea"])])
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
    """A model that spends its whole budget planning replies with the plan."""
    notes = ["We need to answer: who can do this. Need people with both.",
        "Let me look up the names first.", "From data: one person is interested in it.",
        "Okay, so the question is about two things.", "The user asks who could help."]
    answers = ["Ada Lovelace is the one to ask; she has spent years on compilers.",
        "Nobody in the graph does both.", "The graph does not answer that.",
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
    """`matched` on each hit is carried to the step's `why`, which the trace reads."""
    def finder(text):
        return [{"id": "person:ada", "label": "Ada Lovelace", "kind": "person", "matched": ["label",
            "words"]}, {"id": "topic:compilers", "label": "compilers", "kind": "topic", "matched": [
            "meaning"]}]
    tools = tools_for(GRAPH, finder=finder)
    model = ScriptedModel([call("look_up", text="who writes compilers?")])
    out = converse("?", GRAPH, model, tools=tools, finder=finder)
    assert "looked up 'who writes compilers?' by label, words, meaning" in out.why


def test_a_finder_that_does_not_say_how_it_matched_leaves_the_step_as_it_was():
    """Hits with no `matched` leave the step as it was."""
    model = ScriptedModel([call("look_up", text="compilers")])
    assert converse("?", GRAPH, model).why == "looked up 'compilers'"


def test_a_tool_call_written_out_as_prose_is_cut_and_believed():
    """A model that wanted `show` on the last turn may write the call out instead of calling it."""
    said = ('It would be worthwhile for them to chat about robotics. '
            'show({"ids":["person:ada","person:bea"]})')
    text, ids = spoken_show(said)
    assert text.endswith("chat about robotics.")
    assert ids == ["person:ada", "person:bea"]
    # a harmony wrapper around it comes off too
    wrapped, wrapped_ids = spoken_show('They agree. <|tool_call|>show({"ids": ["person:ada"]})<|end|>')
    assert wrapped == "They agree." and wrapped_ids == ["person:ada"]
    # and an ordinary answer that merely uses the word is left alone
    plain = "She will show you the graph if you ask her nicely."
    assert spoken_show(plain) == (plain, [])


def test_a_written_out_call_without_brackets_or_mid_answer_is_taken_off():
    said = 'Alan Turing leads the group. show {"ids": ["person:alan"]}'
    assert spoken_show(said) == ("Alan Turing leads the group.", ["person:alan"])
    inline = ('Ada leads it show({"ids": ["person:ada"]}) and Bea keeps the books. '
              'show {"ids": ["person:bea"]} That is all.')
    assert spoken_show(inline) == ("Ada leads it and Bea keeps the books. That is all.",
                                   ["person:ada", "person:bea"])
    shown = "Show {braces} in a sentence stay when they are not a call."
    assert spoken_show(shown) == (shown, [])


def test_the_written_out_call_is_what_gets_lit():
    """A model that says what to light in words is not asked to say it again."""
    model = saying(use(("look_at", {"ids": ["topic:compilers"]})),
                   Reply(content='Ada and Bea both work on compilers. show({"ids":["person:ada","person:bea"]})'))
    out = converse("who works on compilers?", GRAPH, model)
    assert out.show == ["person:ada", "person:bea"]
    assert out.content == "Ada and Bea both work on compilers."
    assert "said what to light in words, so it was not asked again" in out.steps


def test_a_turn_that_stops_searching_can_still_act():
    """Fails when the last call is made with no tools at all."""
    raised = []
    def record(args):
        raised.append(str(args.get("text") or ""))
        return {"recorded": True}
    change = ({"type": "function", "function": {"name": "request_change",
        "description": "Ask for something in the graph to be different.", "parameters": {
        "type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]}}},
        record)
    def circles(model, messages):
        """Searches until it is stopped, then asks for the change it came to ask for."""
        if any(m.get("role") == "tool" and m.get("name") == "request_change" for m in messages):
            return Reply(content="Recorded.")
        if not told_to_stop(messages):
            return use(("look_up", {"text": "Denver"}))
        assert "request_change" in model.offered[-1], f"nothing left to act with: {model.offered[-1]}"
        return use(("request_change", {"text": "I moved to Denver"}))
    going = Playing(circles)
    out = converse("I moved to Denver, please fix my entry.", GRAPH, going,
                   tools=[*tools_for(GRAPH), change], asking=Asking(rounds=2))
    assert raised == ["I moved to Denver"], "the request never reached the tool"
    assert "did not finish an answer" not in out.content
    assert out.content == "Recorded."
    assert len(set(going.offered)) == 1, f"the tools changed between calls: {going.offered}"
    assert {"look_up", "request_change", "show"} <= set(going.offered[-1])


def test_an_answer_built_on_nothing_is_sent_back_to_search():
    """A model that answers without touching the graph answered from memory it does not have."""
    def blurt(model, messages):
        if model.calls == 1:
            return Reply(content="Probably somebody in engineering.")
        return Reply(content="Ada works on compilers.") if refused(messages) else use(("look_up", {"text": "compilers"}))
    model = Playing(blurt)
    out = converse("who works on compilers?", GRAPH, model)
    assert "topic:compilers" in out.found                    # it went and looked
    assert out.content == "Ada works on compilers."           # and the second answer stands
    assert "answered without looking, so it was sent to look" in out.steps
    # one chance to look: the second search is refused, and that is what got the answer
    assert "refused look_up: the searching is over" in out.steps
    # the blurt, the search, the refused one, the answer, the ask for what to light
    assert model.calls == 5


def test_a_model_that_will_not_search_keeps_the_answer_it_gave():
    """One chance to look, not an argument. Its answer stands rather than being thrown away."""
    out = converse("who welds underwater?", GRAPH, saying(Reply(content="Nobody here does underwater welding.")))
    assert out.content == "Nobody here does underwater welding."
    assert out.found == out.read == out.path == []
    assert "answered without looking, so it was sent to look" not in out.steps


def test_the_tool_descriptions_show_a_call_and_never_use_the_bench_community():
    """Small models need an example, and an example must not be the bench's own answers."""
    nodes = invented()["nodes"]
    theirs = {n["id"].casefold() for n in nodes}
    # whole words of names short enough to memorise, not fragments or sentences
    theirs |= {w for n in nodes if len(str(n.get("label") or "").split()) <= 3 for w in str(n.get(
        "label") or "").casefold().split() if len(w) > 3}
    # labels are split into words, since an example once leaked a topic label
    for schema in TOOLS:
        fn = schema["function"]
        said = fn["description"].casefold()
        assert "{" in said and "example" in said, f"{fn['name']} shows no example call"
        assert fn["name"] in said or "call it" in said
        leaked = sorted(w for w in theirs if w and w in said)
        assert not leaked, f"{fn['name']}'s example uses {leaked}, which the bench asks about"


def test_the_tools_can_be_said_briefly_or_at_length():
    """What a model needs to be told depends on the model."""
    assert [t["function"]["name"] for t in TERSE] \
        == [t["function"]["name"] for t in TOOLS], "the same six tools, said differently"
    def shape(schema):
        """The callable shape: names, types and what is required -- not the prose."""
        params = schema["function"]["parameters"]
        return (sorted(params.get("required") or []),
                {name: prop.get("type") for name, prop in params["properties"].items()})
    for terse, full in zip(TERSE, TOOLS, strict=True):
        assert shape(terse) == shape(full), \
            "only the words differ; a model that reads either must call either identically"
        assert len(terse["function"]["description"]) < len(full["function"]["description"])
    graph = {"nodes": [], "edges": [], "messages": {}}
    assert [s["function"]["name"] for s, _fn in tools_for(graph, terse=True)] \
        == [s["function"]["name"] for s, _fn in tools_for(graph)]
    # tight hands out copies and loose the sets; look_up is the same either way
    assert tools_for(graph, terse=True, asking=Asking(tight=False))[0][0] is TERSE[0]
    assert tools_for(graph, asking=Asking(tight=False))[0][0] is TOOLS[0]
    assert tools_for(graph, terse=True)[0][0] == TERSE[0]
    assert tools_for(graph)[0][0] == TOOLS[0]


def test_a_turn_stops_as_soon_as_it_has_said_what_to_light():
    """`show` is the last thing a turn does."""
    model = saying(use(("look_at", {"ids": ["person:ada"]})), use(("show", {"ids": ["person:ada"]})),
                   Reply(content="Ada works on compilers."))
    out = converse("who?", GRAPH, model)
    assert out.show == ["person:ada"]
    assert "said what to light, so the searching stopped" in out.steps
    assert model.calls == 3, f"one search, one show, one answer -- not {model.calls}"


def test_a_turn_that_shows_and_keeps_looking_is_not_finished():
    """Showing in the same breath as another search is not a finished turn."""
    model = saying(use(("show", {"ids": ["person:ada"]}), ("look_up", {"text": "compilers"})),
                   Reply(content="Ada works on compilers."))
    out = converse("who?", GRAPH, model)
    assert "said what to light, so the searching stopped" not in out.steps
    assert len(out.found) > 0, "the search in that round still happened"


def test_going_in_circles_costs_a_handful_of_calls_and_stops():
    """The round limit is checked before the next request, so hitting it costs none."""
    model = Playing(lambda _, messages: Reply(content="Nothing more to find.") if told_to_stop(messages)
                    else use(("look_up", {"text": "compilers"})))
    out = converse("who?", GRAPH, model, asking=Asking(rounds=10))
    assert "stopped searching in circles" in out.steps
    assert model.calls == 5, f"a circle costs five calls here, not {model.calls}"


def test_list_kind_lists_a_kind_most_mentioned_first_and_names_the_kinds_when_it_misses():
    """Listing answers what no search reaches, and a wrong kind name gets the right ones."""
    out = list_kind(GRAPH, "person")
    assert out["kind"] == "person" and out["total"] == 2
    assert [e["id"] for e in out["entries"]] == ["person:ada", "person:bea"]
    assert out["entries"][0] == {"id": "person:ada", "label": "Ada Lovelace", "mentions": 4}
    # case and number are not the model's problem: Orgs is org, topics is topic
    assert [e["id"] for e in list_kind(GRAPH, "Orgs")["entries"]] == ["org:pellard"]
    assert list_kind(GRAPH, "Topics")["kind"] == "topic"
    # a miss says so and names every kind there is, biggest first, so the next call is right
    missed = list_kind(GRAPH, "company")
    assert missed == {"none": "no kind 'company'", "kinds": {"person": 2, "org": 1, "topic": 1}}
    assert list_kind(GRAPH, "")["kinds"] == missed["kinds"]


def test_list_kind_reads_the_kind_off_the_id_when_a_node_does_not_say_and_is_capped():
    graph = {"nodes": [{"id": "place:turin", "label": "Turin", "mentions": 1}, {
        "id": "place:harrowgate", "label": "Harrowgate", "mentions": 1}, {"id": "place:selby",
        "label": "Selby", "mentions": 5}, {"id": "loose", "label": "no kind at all"}], "edges": [],
        "messages": {}}
    out = list_kind(graph, "places", limit=2)
    # most mentioned first, then by label; the total says what the cap left out
    assert [e["id"] for e in out["entries"]] == ["place:selby", "place:harrowgate"]
    assert out["total"] == 3
    assert list_kind(graph, "nothing")["kinds"] == {"place": 3}
    assert LISTED >= 40, "a community's every organisation fits in one listing"


def test_a_model_that_lists_a_kind_gets_the_entries_read_back():
    model = ScriptedModel([call("list_kind", kind="org"), call("show", ids=["org:pellard"])])
    out = converse("which companies do people here work for?", GRAPH, model)
    assert out.found == ["org:pellard"]
    assert out.show == ["org:pellard"]
    assert "listed 1 of kind 'org'" in out.steps
    tool_turns = turns(model)
    assert any("org:pellard" in m["content"] and "Pellard Foundry" in m["content"]
               for m in tool_turns)
    # a wrong guess is a step too, and it counts as having gone looking
    wrong = ScriptedModel([call("list_kind", kind="company")])
    out = converse("which companies?", GRAPH, wrong)
    assert "found no kind 'company'" in out.steps
    assert "answered without looking, so it was sent to look" not in out.steps


def test_listing_a_kind_is_a_search_and_is_refused_on_the_final_turn():
    """On the final turn list_kind is still offered but refused."""
    lister = Playing(lambda _, messages: Reply(content="Pellard Foundry is the only company here.")
                     if refused(messages) else use(("list_kind", {"kind": "org"})))
    out = converse("which companies?", GRAPH, lister, asking=Asking(rounds=2))
    assert out.content == "Pellard Foundry is the only company here."
    assert out.listed == ["org:pellard"]
    assert "list_kind" in lister.offered[0]
    assert len(set(lister.offered)) == 1, "the answering turn offered a different list"
    assert "show" in lister.offered[-1], "the tool that acts went away with the searches"
    assert "refused list_kind: the searching is over" in out.steps


def test_show_is_found_by_name_after_the_tools_were_reordered():
    """The closing nudge must find `show` by name, not by position in TOOLS."""
    assert TOOLS[3]["function"]["name"] != "show", "the reorder this test exists for"
    assert schema_for("show")["function"]["name"] == "show"
    assert schema_for("show", TERSE)["function"]["name"] == "show"
    def read(model, messages):
        """Reads once, answers, and shows when asked what to light."""
        if model.calls == 1:
            return use(("look_at", {"ids": ["person:ada"]}))
        if str(messages[-1].get("content") or "").startswith("Now call show once"):
            return use(("show", {"ids": ["person:ada"]}))
        return Reply(content="Ada works on compilers.")
    out = converse("who?", GRAPH, reader := Playing(read))
    assert len(reader.offered) == 3, "one read, one answer, one nudge to say what to light"
    assert len(set(reader.offered)) == 1 and "show" in reader.offered[-1]
    assert out.show == ["person:ada"]


def test_the_shortlist_comes_before_the_question_as_candidates_to_verify():
    """The shortlist precedes the question, which stays last, so it is not just echoed."""
    events = []
    model = ScriptedModel([call("show", ids=["person:ada"])])
    out = converse_stream("who works on compilers?", GRAPH, model, on_event=events.append,
                          opening=["person:ada", "person:ghost"])
    first = model.seen[0]
    assert [m["role"] for m in first] == ["system", "user", "user"]
    assert first[-1]["content"] == "who works on compilers?"
    handed = first[1]["content"]
    assert handed.startswith("A search turned up these entries; some may be irrelevant.")
    assert "before trusting them" in handed and "ignore the rest" in handed
    assert "Ada Lovelace (person)" in handed
    assert "Use them if they answer it" not in handed
    assert out.found == ["person:ada"] and out.steps[0] == "was handed 1 to start from"
    assert events[0] == {"event": "tool", "name": "shortlist", "detail": "1 to start from"}


def test_an_empty_answer_says_why_from_the_last_reply():
    """Measured: an empty answer is almost never the token budget."""
    def thinks(_):
        return Reply(content="", thinking=SCRATCH, finish_reason="stop")
    out = converse("who?", GRAPH, Answering([call("look_at", ids=["person:ada"])], thinks))
    assert "did not finish an answer" in out.content
    assert out.steps[-1] == f"no answer: finish_reason=stop, thinking {len(SCRATCH)} chars, " \
                            "answer 0 chars"
    # a truncated one says so too, which is the one case where the ceiling is the fix
    out = converse("who?", GRAPH, Answering([call("look_at", ids=["person:ada"])],
                                                    lambda _: Reply(content="", thinking="x" * 50, finish_reason="length")))
    assert out.steps[-1] == "no answer: finish_reason=length, thinking 50 chars, answer 0 chars"


def test_planning_welded_to_the_answer_without_a_space_is_cut_off():
    """A planning sentence stuck to the answer with no space is still cut off alone."""
    answer = ("Grace Hopper and Ada Lovelace are the two members who have spent years on "
              "compilers.")
    assert without_notes("We need to use tool search." + answer) == answer
    assert without_notes("We need to use tool search. " + answer) == answer
    # and an answer with no note on it is left exactly as it was
    assert without_notes(answer) == answer


# ------------------------------------------------------------ of any length


# The system prompt as the default asking sends it: tight.
TIGHT_SYSTEM = (SYSTEM.replace(SHOW_PARAGRAPH, TIGHT_SHOW_PARAGRAPH) + " " + TIGHT_SYSTEM_SENTENCE)


WINDOW_TURNS = [{"role": "user", "content": "who is Ada Lovelace?"}, {"role": "assistant",
    "content": "Ada Lovelace is an analyst at Pellard Foundry."}, {"role": "user",
    "content": "and Bea?"}, {"role": "assistant", "content": "Bea Marlow works on compilers too."}]


def test_without_a_summary_or_recall_the_messages_are_byte_for_byte_what_they_were():
    """With the new kwargs absent the messages are unchanged, which caches rely on."""
    before = ScriptedModel([])
    converse("who else?", GRAPH, before, turns=WINDOW_TURNS)
    assert before.seen[0] == [{"role": "system", "content": TIGHT_SYSTEM}, *WINDOW_TURNS,
                              {"role": "user", "content": "who else?"}]
    # and the control still sends SYSTEM itself
    loose = ScriptedModel([])
    converse("who else?", GRAPH, loose, turns=WINDOW_TURNS, asking=Asking(tight=False))
    assert loose.seen[0][0] == {"role": "system", "content": SYSTEM}
    explicit = ScriptedModel([])
    converse("who else?", GRAPH, explicit, turns=WINDOW_TURNS, summary=None, recalled=())
    assert explicit.seen == before.seen
    empty = ScriptedModel([])
    converse("who else?", GRAPH, empty, turns=WINDOW_TURNS, summary="   ",
             recalled=[{"role": "user", "content": ""}, None])
    assert empty.seen == before.seen
    listed = ScriptedModel([])
    converse("who else?", GRAPH, listed, turns=WINDOW_TURNS, opening=["person:ada"])
    seen = listed.seen[0]
    assert seen[:1 + len(WINDOW_TURNS)] == before.seen[0][:1 + len(WINDOW_TURNS)]
    assert seen[-2]["content"].startswith("A search turned up these entries")
    assert seen[-1] == {"role": "user", "content": "who else?"}


def test_the_summary_goes_first_then_the_recalled_then_the_window_then_the_shortlist():
    """Order, and the shapes each may arrive in: a string, a mapping, a Turn-like object."""
    model = ScriptedModel([])
    recalled = [{"role": "user", "content": "did Ada ever move?"},
                SimpleNamespace(role="assistant", text="Ada moved to Turin in the spring."),
                {"role": "user", "text": "a mapping with text rather than content"}]
    converse("where is she now?", GRAPH, model, turns=WINDOW_TURNS,
             summary=SimpleNamespace(role="summary", text="Ada is the subject.\n  Rests on person:ada."),
             recalled=recalled, opening=["person:ada"])
    seen = model.seen[0]
    assert seen[0] == {"role": "system", "content": TIGHT_SYSTEM}
    assert seen[1] == {"role": "user", "content": EARLIER + "Ada is the subject. Rests on person:ada."}
    assert seen[2:5] == [{"role": "user", "content": RECALLED + "did Ada ever move?"}, {
        "role": "assistant", "content": RECALLED + "Ada moved to Turin in the spring."}, {
        "role": "user", "content": RECALLED + "a mapping with text rather than content"}]
    assert seen[5:9] == WINDOW_TURNS
    assert seen[9]["content"].startswith("A search turned up these entries")
    assert seen[10] == {"role": "user", "content": "where is she now?"} and len(seen) == 11
    # a bare string is a summary too, and the streaming path assembles the same messages
    streamed = ScriptedModel([])
    converse_stream("where is she now?", GRAPH, streamed, on_event=lambda e: None,
                    turns=WINDOW_TURNS, summary="Ada is the subject.", recalled=recalled[:1])
    assert streamed.seen[0][1] == {"role": "user", "content": EARLIER + "Ada is the subject."}
    assert streamed.seen[0][2]["content"] == RECALLED + "did Ada ever move?"
    assert streamed.seen[0][3:7] == WINDOW_TURNS


def test_a_follow_up_resolves_from_the_window_alone():
    """"she" is resolved from the window with no summary or recall."""
    model = ScriptedModel([call("look_at", ids=["person:ada"])], answer="Ada is based in Turin.")
    out = converse("and where is she based?", GRAPH, model, turns=WINDOW_TURNS[:2])
    assert model.seen[0][1:3] == WINDOW_TURNS[:2]
    assert model.seen[0][3] == {"role": "user", "content": "and where is she based?"}
    assert out.read == ["person:ada"] and "Turin" in model.told()
    assert out.content == "Ada is based in Turin."


def test_an_answer_says_which_model_answered_and_what_every_call_spent():
    """`Answer.spent` totals model, calls, tokens and draft acceptance from every reply."""
    raw = {"model": "tiny-Q4.gguf", "usage": {"prompt_tokens": 500, "completion_tokens": 30},
           "timings": {"prompt_n": 200, "cache_n": 300, "prompt_ms": 50.0, "predicted_ms": 150.0,
                       "draft_n": 10, "draft_n_accepted": 7}}
    out = converse("what does Ada do?", GRAPH, saying(
        Reply(content=None, raw=raw, finish_reason="tool_calls", tool_calls=use(("look_up", {"text": "Ada"})).tool_calls),
        Reply(content="Ada works on compilers.", raw=raw, finish_reason="stop")))
    assert out.model == "tiny-Q4.gguf"
    assert out.spent.calls >= 2 and out.spent.tool_calls >= 1
    assert out.spent.read_tokens == 200 * out.spent.calls
    assert out.spent.cached_tokens == 300 * out.spent.calls
    assert out.spent.acceptance == 0.7 and out.spent.drafted
    assert out.spent.finish == "stop" and not out.spent.truncated
    assert out.spent.seconds >= 0
    # what the slot held is the server's count, per call, and the peak is what bounds users
    assert out.spent.context_peak == 200 + 300 and out.spent.context_last == 500
    # prompt parts: system, tools, question, tool results, answer (no window or summary)
    assert {"system", "tools", "question", "tool_results", "answer"} <= set(out.spent.parts)
    assert all(n > 0 for n in out.spent.parts.values())
    assert "window" not in out.spent.parts and "summary" not in out.spent.parts


def test_the_parts_of_a_prompt_are_counted_when_a_window_and_a_summary_are_sent():
    turns = [{"role": "user", "content": "who is Ada?"}, {"role": "assistant", "content": "A person."}]
    out = converse("and Bea?", GRAPH, saying(Reply(content="Ada.", raw={}, finish_reason="stop")), turns=turns, summary="Earlier they asked about Ada.")
    assert out.spent.parts.get("window", 0) > 0 and out.spent.parts.get("summary", 0) > 0
    # no timings from this fake: the peak falls back to the usage, which is absent, so 0
    assert out.spent.context_peak == 0


def test_pictures_a_tool_brings_back_are_shown_in_a_message_of_their_own():
    """Images leave the tool result before encoding and follow as a user message."""
    pytest.importorskip("PIL", reason="poolhouse[vision]")
    model = ScriptedModel([call("web_look", url="https://example.invalid/kiln")])
    events = []
    out = converse_stream("what does the page show?", GRAPH, model, on_event=events.append,
                          tools=[*tools_for(GRAPH), picture_tool([tiny_png()])])
    assert out.steps == ["used web_look"]
    turn = model.seen[-1]
    tool_at = next(i for i, m in enumerate(turn) if m.get("role") == "tool")
    assert "_images" not in turn[tool_at]["content"]
    assert json.loads(turn[tool_at]["content"])["title"] == "Tinsley Works"
    shown = turn[tool_at + 1]
    assert shown["role"] == "user"
    parts = shown["content"]
    assert parts[0] == {"type": "text",
                        "text": "What web_look returned for the call above, as seen:"}
    assert parts[1]["type"] == "image_url"
    assert parts[1]["image_url"]["url"].startswith("data:image/png;base64,")
    assert {"event": "tool_result", "name": "web_look", "count": 1} in events


def test_the_web_tools_are_searches_and_go_away_with_the_others():
    """The last turn refuses `web_search`, `web_read` and `web_look` like other searches."""
    assert {"web_search", "web_read", "web_look"} <= SEARCHING
    assert "show" not in SEARCHING


def test_a_broad_question_routes_to_the_summary_only_where_it_is_offered():
    """Summary route examples are added only when the tool is offered."""
    embedder = bag_of_words_embedder(*routing_prompts(summary=True).values(), [
        "what is this community about", "what does this group actually do", "who fixes machines"])
    def routed(question, **kw):
        return rank(question, base_url="http://nowhere.invalid", model="pretend",
                    embedder=embedder, prompts=routing_prompts(**kw))
    assert routed("what is this community about?", summary=True).order[0] == "summarise"
    assert routed("what does this group actually do?", summary=True).order[0] == "summarise"
    # a particular name is still a search, summary or not
    assert routed("who fixes machines?", summary=True).order[0] == "look_up"
    assert "summarise" not in routing_prompts()
    assert "summarise" not in TOOL_PROMPTS, \
        "TOOL_PROMPTS is read as 'every tool the model has'; the summary is offered on ask"
    assert prompts_for("summarise") == SUMMARY_PROMPTS
