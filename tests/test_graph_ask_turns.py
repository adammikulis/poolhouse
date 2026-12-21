"""The turns of one question: the last one, the nudges, the listings, what was said before and what it cost."""

from __future__ import annotations

from types import SimpleNamespace

from poolhouse.asking import Asking
from poolhouse.client import Reply
from poolhouse.graph.community import graph as invented
from poolhouse.graph.conversation import converse, converse_stream
from poolhouse.graph.looking import LISTED, list_kind, tools_for
from poolhouse.graph.prompts import (
    EARLIER,
    RECALLED,
    SHOW_PARAGRAPH,
    SYSTEM,
    TERSE,
    TIGHT_SHOW_PARAGRAPH,
    TIGHT_SYSTEM_SENTENCE,
    TOOLS,
    schema_for,
)
from poolhouse.graph.replies import spoken_show, without_notes
from poolhouse.testing import ScriptedModel
from tests.kit.graph_ask import (
    GRAPH,
    SCRATCH,
    Answering,
    Playing,
    call,
    refused,
    saying,
    told_to_stop,
    turns,
    use,
)


def test_a_tool_call_written_out_as_prose_is_cut_and_believed():
    """A model that wanted `show` on the last turn may write the call out instead of calling it.

    Measured on the live graph: a good answer arrived with
    `show({"ids":[...]})` welded to the end of it, printed to the reader as part of the
    prose. It is not an answer — but it is the model saying exactly what it meant, and a
    tighter set than asking it again afterwards.
    """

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
    """Fails when the last call is made with no tools at all.

    Measured against a real model: "I moved to Denver, please fix my entry" went round in
    circles looking the place up, the loop stopped it — and the one call left had nothing to
    reach for, so a member's request to change their own entry came back as "the model did
    not finish an answer". Stopping the searching must not stop the acting -- and the final
    turn offers the same tools as every other, so the acting tool is there beside the
    searches it may no longer call.
    """

    raised = []

    def record(args):
        raised.append(str(args.get("text") or ""))
        return {"recorded": True}

    change = ({"type": "function", "function": {
        "name": "request_change",
        "description": "Ask for something in the graph to be different.",
        "parameters": {"type": "object", "properties": {"text": {"type": "string"}},
                       "required": ["text"]}}}, record)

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
    """A model that answers without touching the graph answered from memory it does not have.

    Measured over the invented community: six of gemma-4-E4B's nine failures were this shape
    — two model calls, a hundred characters of prose, no search. The `show` nudge could not
    catch it, because that one only fires for a turn that *did* search and forgot to say what
    it found. Nothing was correcting the turn that never looked.
    """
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
    """Small models need an example, and an example must not be the bench's own answers.

    The descriptions carry worked calls because a model that is only told what a tool is has
    to infer that it should be called. If those examples used the invented community's own
    people, a rising bench score would mean the examples had been memorised rather than the
    convention learned, so the two sets of names are kept apart on purpose.
    """

    nodes = invented()["nodes"]
    theirs = {n["id"].casefold() for n in nodes}
    # Words, not fragments: "Brayfield Survey Co" would otherwise flag every use of "co",
    # which matches inside "costs". A name short enough to collide by accident is not a
    # name anyone could memorise the answers from.
    #
    # And names, not sentences. An opportunity is labelled with a phrase -- "surveying a
    # site before it is bought" -- whose ordinary words ("before", "site") are nobody's
    # answer to anything. Only labels short enough to *be* a name contribute their words.
    theirs |= {w for n in nodes
               if len(str(n.get("label") or "").split()) <= 3
               for w in str(n.get("label") or "").casefold().split() if len(w) > 3}
    # "repair" leaked in on the first attempt through the look_up example, and it is a topic
    # label here — so labels are split into words rather than matched whole. Ordinary English
    # from the questions ("people", "about") is deliberately not in this set: every example
    # has to be written in some words, and only the graph's own vocabulary can be memorised.

    for schema in TOOLS:
        fn = schema["function"]
        said = fn["description"].casefold()
        assert "{" in said and "example" in said, f"{fn['name']} shows no example call"
        assert fn["name"] in said or "call it" in said
        leaked = sorted(w for w in theirs if w and w in said)
        assert not leaked, f"{fn['name']}'s example uses {leaked}, which the bench asks about"


def test_the_tools_can_be_said_briefly_or_at_length():
    """What a model needs to be told depends on the model. The worked examples took
    gemma-4-E4B from 17% to 70% recall and cost gpt-oss-120b twenty points over the same
    questions, so both exist and the caller chooses -- there is no answering that from
    first principles."""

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
    # tight is the asking now and hands out copies; loose -- tight=False, the control --
    # is the sets themselves. Either way look_up is word for word its own: tight changes
    # what show says and nothing else.
    assert tools_for(graph, terse=True, asking=Asking(tight=False))[0][0] is TERSE[0]
    assert tools_for(graph, asking=Asking(tight=False))[0][0] is TOOLS[0]
    assert tools_for(graph, terse=True)[0][0] == TERSE[0]
    assert tools_for(graph)[0][0] == TOOLS[0]


def test_a_turn_stops_as_soon_as_it_has_said_what_to_light():
    """`show` is the last thing a turn does. A round after it is a round trip spent to be
    told the same thing."""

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
    """The counter is checked at the top of the round, which is before the next request goes
    out -- so hitting the limit costs no extra round trip. Checked by measurement: moving
    the check to just after dispatch changed nothing, five calls either way, and the change
    was removed rather than kept as an unjustified difference."""

    model = Playing(lambda _, messages: Reply(content="Nothing more to find.") if told_to_stop(messages)
                    else use(("look_up", {"text": "compilers"})))
    out = converse("who?", GRAPH, model, asking=Asking(rounds=10))
    assert "stopped searching in circles" in out.steps
    assert model.calls == 5, f"a circle costs five calls here, not {model.calls}"


def test_list_kind_lists_a_kind_most_mentioned_first_and_names_the_kinds_when_it_misses():
    """The question no search reaches: nothing is labelled "company", so a small model
    searching for one finds nothing and gives up. Listing a kind is a capability, not a
    wording, and a wrong guess at the kind's name is answered with the right ones."""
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
    graph = {"nodes": [{"id": "place:turin", "label": "Turin", "mentions": 1},
                       {"id": "place:harrowgate", "label": "Harrowgate", "mentions": 1},
                       {"id": "place:selby", "label": "Selby", "mentions": 5},
                       {"id": "loose", "label": "no kind at all"}],
             "edges": [], "messages": {}}
    out = list_kind(graph, "places", limit=2)
    # most mentioned first, then by label; the total says what the cap left out
    assert [e["id"] for e in out["entries"]] == ["place:selby", "place:harrowgate"]
    assert out["total"] == 3
    assert list_kind(graph, "nothing")["kinds"] == {"place": 3}
    assert LISTED >= 40, "a community's every organisation fits in one listing"


def test_a_model_that_lists_a_kind_gets_the_entries_read_back():
    model = ScriptedModel([call("list_kind", kind="org"),
                           call("show", ids=["org:pellard"])])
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
    """The final turn is for answering; a tool that goes looking is still offered on it, so
    the prompt reads the same, and a call to it is refused rather than run."""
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
    """Fails when the closing nudge indexes TOOLS by position: adding list_kind before show
    would offer the model list_kind and ask it to show, and nothing would light up."""

    assert TOOLS[3]["function"]["name"] != "show", "the reorder this test exists for"
    assert schema_for("show")["function"]["name"] == "show"
    assert schema_for("show", TERSE)["function"]["name"] == "show"
    def read(model, messages):
        """Reads once, answers in words, and shows when asked to say what to light -- the closing
        nudge, which offers the same tools as every other call."""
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
    """Measured on gemma-4-E4B: eight likely entries as the *last* message after the
    question, phrased "use them if they answer it", took it from 58% F1 to 33% -- it echoed
    the list instead of selecting from it. So the list arrives before the question, as
    something to check, and the question is the last thing the model reads."""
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
    """Measured: an empty answer is almost never the token budget. The same failing question
    at n_predict 2048 and 6144 both came back finish_reason=stop with 628-767 characters of
    reasoning and no answer, and nothing printed that, so the ceiling was raised again and
    proved nothing. The steps now say what the last reply actually did."""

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
    """Measured: one sentence of planning arrives stuck to the front of a good answer with
    no space after the full stop. Splitting on ". " alone keeps them as one sentence, and
    then cutting the note cuts the answer with it."""

    answer = ("Grace Hopper and Ada Lovelace are the two members who have spent years on "
              "compilers.")
    assert without_notes("We need to use tool search." + answer) == answer
    assert without_notes("We need to use tool search. " + answer) == answer
    # and an answer with no note on it is left exactly as it was
    assert without_notes(answer) == answer


# ------------------------------------------------------------ of any length


# The system prompt as the default asking sends it: tight. `SYSTEM` itself is what the
# control -- tight=False -- still sends, byte for byte.
TIGHT_SYSTEM = (SYSTEM.replace(SHOW_PARAGRAPH, TIGHT_SHOW_PARAGRAPH) + " "
                + TIGHT_SYSTEM_SENTENCE)


WINDOW_TURNS = [{"role": "user", "content": "who is Ada Lovelace?"},
                {"role": "assistant", "content": "Ada Lovelace is an analyst at Pellard Foundry."},
                {"role": "user", "content": "and Bea?"},
                {"role": "assistant", "content": "Bea Marlow works on compilers too."}]


def test_without_a_summary_or_recall_the_messages_are_byte_for_byte_what_they_were():
    """The ranking runs and the answer cache depend on this: with the new kwargs absent,
    the messages are the system prompt, the window in order, the shortlist, the question --
    the prompt being the tight one, which is what the default asking sends."""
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
    assert seen[2:5] == [
        {"role": "user", "content": RECALLED + "did Ada ever move?"},
        {"role": "assistant", "content": RECALLED + "Ada moved to Turin in the spring."},
        {"role": "user", "content": RECALLED + "a mapping with text rather than content"}]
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
    """"And where is she based?" has its "she" in the window and nowhere else: no summary,
    nothing recalled, and the model reads Ada off the turn before and opens her entry."""
    model = ScriptedModel([call("look_at", ids=["person:ada"])], answer="Ada is based in Turin.")
    out = converse("and where is she based?", GRAPH, model, turns=WINDOW_TURNS[:2])
    assert model.seen[0][1:3] == WINDOW_TURNS[:2]
    assert model.seen[0][3] == {"role": "user", "content": "and where is she based?"}
    assert out.read == ["person:ada"] and "Turin" in model.told()
    assert out.content == "Ada is based in Turin."


def test_an_answer_says_which_model_answered_and_what_every_call_spent():
    """`Answer.spent` is noted from every reply of the loop: the model the server named, the
    calls, the tokens read, kept and written, and the draft head's acceptance -- so a person
    testing an answer sees the cost without running the bench."""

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
    # what filled the prompt, by part -- the window and summary are absent here, so the
    # parts are the system text, the tool schemas, the question, what the tools returned,
    # and the answer
    assert {"system", "tools", "question", "tool_results", "answer"} <= set(out.spent.parts)
    assert all(n > 0 for n in out.spent.parts.values())
    assert "window" not in out.spent.parts and "summary" not in out.spent.parts


def test_the_parts_of_a_prompt_are_counted_when_a_window_and_a_summary_are_sent():


    turns = [{"role": "user", "content": "who is Ada?"}, {"role": "assistant", "content": "A person."}]
    out = converse("and Bea?", GRAPH, saying(Reply(content="Ada.", raw={}, finish_reason="stop")), turns=turns, summary="Earlier they asked about Ada.")
    assert out.spent.parts.get("window", 0) > 0 and out.spent.parts.get("summary", 0) > 0
    # no timings from this fake: the peak falls back to the usage, which is absent, so 0
    assert out.spent.context_peak == 0
