"""What a tool hands back: pictures, rich hits, a whole neighbourhood, a reach and the summary."""

from __future__ import annotations

import json
import struct
import zlib

import pytest

from poolhouse.asking import Asking
from poolhouse.client.tokens import estimate_tokens
from poolhouse.graph.conversation import converse, converse_stream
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
    RICH_SENTENCE,
    SEARCHING,
    SUMMARY_PROMPTS,
    TERSE,
    TOOL_PROMPTS,
    TOOLS,
    prompts_for,
    routing_prompts,
)
from poolhouse.graph.route import rank
from poolhouse.testing import ScriptedModel
from poolhouse.testing.embedding import bag_of_words_embedder
from tests.kit.graph_ask import (
    GRAPH,
    SayingModel,
    call,
    names,
    turns,
)


def _tiny_png() -> bytes:
    """A one-pixel PNG, built by hand so the test owns its own fixture."""

    def chunk(tag: bytes, data: bytes) -> bytes:
        return (struct.pack(">I", len(data)) + tag + data
                + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))

    header = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)          # 1x1, 8-bit RGB
    pixel = zlib.compress(b"\x00\x00\x00\x00")                    # filter byte + one pixel
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", pixel) + chunk(b"IEND", b"")


def _picture_tool(images):
    def look(args):
        return {"url": str(args.get("url") or ""), "title": "Tinsley Works", "text": "a kiln",
                "_images": images}

    return ({"type": "function", "function": {
        "name": "web_look",
        "description": "Fetch a page and what it looks like.",
        "parameters": {"type": "object", "properties": {"url": {"type": "string"}},
                       "required": ["url"]}}}, look)


def test_pictures_a_tool_brings_back_are_shown_in_a_message_of_their_own():
    """A tool result cannot carry an image through llama.cpp, so the pictures come out of
    the result before it is encoded and follow it as a user message the vision model can
    see. The encoder must never meet the bytes."""


    pytest.importorskip("PIL", reason="poolhouse[vision]")
    model = ScriptedModel([call("web_look", url="https://example.invalid/kiln")])
    events = []
    out = converse_stream("what does the page show?", GRAPH, model, on_event=events.append,
                          tools=[*tools_for(GRAPH), _picture_tool([_tiny_png()])])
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


def test_a_picture_that_cannot_be_prepared_is_said_not_sent():
    """A model told to look at nothing answers about nothing, confidently."""
    model = ScriptedModel([call("web_look", url="https://example.invalid/kiln")])
    out = converse("what does the page show?", GRAPH, model,
                   tools=[*tools_for(GRAPH), _picture_tool([b"not a picture at all"])])
    assert out.steps[0] == "used web_look"
    assert out.steps[1].startswith("web_look returned 1 image and none could be shown: ")
    turn = model.seen[-1]
    tool_at = next(i for i, m in enumerate(turn) if m.get("role") == "tool")
    assert "_images" not in turn[tool_at]["content"]
    assert not any(isinstance(m.get("content"), list) for m in turn), "nothing was shown"
    # an empty list of pictures is not a picture, and is simply dropped
    plain = ScriptedModel([call("web_look", url="https://example.invalid/kiln")])
    converse("?", GRAPH, plain, tools=[*tools_for(GRAPH), _picture_tool([])])
    assert not any(isinstance(m.get("content"), list) for m in plain.seen[-1])


def test_bytes_anywhere_else_in_a_tool_result_never_reach_the_encoder():
    def leaks(args):
        return {"raw": b"\x00\x01\x02", "note": "fine"}

    schema = {"type": "function", "function": {
        "name": "leaky", "description": "returns bytes",
        "parameters": {"type": "object", "properties": {}, "required": []}}}
    model = ScriptedModel([call("leaky")])
    out = converse("?", GRAPH, model, tools=[*tools_for(GRAPH), (schema, leaks)])
    assert out.steps == ["used leaky"]
    tool_turn = next(m for m in model.seen[-1] if m.get("role") == "tool")
    assert '"<3 bytes>"' in tool_turn["content"]


def test_the_web_tools_are_searches_and_go_away_with_the_others():
    """`web_search`, `web_read` and `web_look` look for something, so the last turn -- the one
    that exists to end the searching -- refuses them with the rest. Measured before this: the
    last turn ran 'web_search' and 'web_read' while refusing 'look_up'.
    Mutation: drop the web names from SEARCHING."""

    assert {"web_search", "web_read", "web_look"} <= SEARCHING
    assert "show" not in SEARCHING


def _staffing_graph(people=10):
    """A topic with more people joined to it than a rich hit carries, plus one person joined
    to nothing and one place, so the cap, the order and the kinds can each be checked."""
    nodes = [{"id": "topic:welding", "kind": "topic", "label": "welding", "mentions": 20,
              "attrs": {}, "messages": []},
             {"id": "place:ambleford", "kind": "place", "label": "Ambleford", "mentions": 5,
              "attrs": {}, "messages": []},
             {"id": "org:tinsley", "kind": "org", "label": "Tinsley Works", "mentions": 2,
              "attrs": {}, "messages": []},
             {"id": "person:loner", "kind": "person", "label": "Orla Quist", "mentions": 9,
              "attrs": {}, "messages": []}]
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
    """The comparability guarantee: the answer cache fingerprints the tool descriptions, so
    with rich off look_up is invisible -- the same schema object under the loose asking
    (tight=False, the control), word for word the same under the tight default, which
    touches show alone, and the same keys in the JSON the model reads."""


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
    """The app's finder returns plain rows; the wrapper adds what it can read from the graph
    and leaves out what it would only be guessing at."""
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


# -- look_around and reach: one fat call for a model that reads faster than it writes -------
#
# Measured 2026-09-02 on Qwen3.8-Flash-Next: 89-95% recall, 5-9 tool calls a question at
# about 2k new tokens each, a result read back at ~390 tok/s and an answer written at ~35.
# Half the wall clock was reading, so the cheaper question is fewer, fatter calls -- which
# is what these two are. E4B and E2B have the opposite profile and are left on the default,
# which is why `reach` is None unless a caller asks.

AROUND_GRAPH = {
    "nodes": [
        {"id": "topic:ceramics", "kind": "topic", "label": "ceramics", "mentions": 9,
         "attrs": {}, "messages": ["m1"]},
        {"id": "person:wren", "kind": "person", "label": "Wren Halloway", "mentions": 5,
         "attrs": {"role": "potter", "location": "Ambleford"}, "messages": ["m2"]},
        {"id": "person:hollis", "kind": "person", "label": "Hollis Fen", "mentions": 2,
         "attrs": {}, "messages": ["m3"]},
        {"id": "org:tinsley", "kind": "org", "label": "Tinsley Kilnworks", "mentions": 1,
         "attrs": {"type": "company"}, "messages": []},
    ],
    "edges": [
        {"source": "person:wren", "target": "topic:ceramics", "rel": "fires", "weight": 2},
        {"source": "person:hollis", "target": "topic:ceramics", "rel": "teaches", "weight": 9},
        {"source": "person:wren", "target": "org:tinsley", "rel": "works_at", "weight": 1},
    ],
    "messages": {"m1": {"text": "the studio kiln cracked again"},
                 "m2": {"text": "I fire the kiln most mornings."},
                 "m3": {"text": "I teach the Tuesday class."}},
}


def test_look_around_reads_a_whole_neighbourhood_in_one_call():
    """The five calls it replaces: a look_up finds the topic, and everyone on it comes back
    with the relation, their kind, their id and a line of their own words -- so a staffing
    question never spends a call per neighbour."""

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
    """A budget is a reading budget. Four entries entire answer a question that twelve with
    their quotes cut out do not, so what a budget drops is entries, never words -- and the
    most-mentioned go first. Without one nothing is packed at all: what a caller asked for
    is what it gets, byte for byte as it always was."""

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
    """The cap was a guess at what a result may cost. A model whose context is cheap wants
    every organisation there is, so a budget replaces the cap rather than joining it."""

    many = {"nodes": [{"id": f"org:o{i}", "kind": "org", "label": f"Org {i}", "mentions": i}
                      for i in range(60)],
            "edges": [], "messages": {}}
    assert len(list_kind(many, "org")["entries"]) == LISTED
    assert list_kind(many, "org")["total"] == 60
    wide = list_kind(many, "org", budget=4000)
    assert len(wide["entries"]) == 60, "a budget that fits them all reads them all"
    narrow = list_kind(many, "org", budget=40)
    assert 0 < len(narrow["entries"]) < LISTED and narrow["total"] == 60
    assert narrow["entries"][0]["mentions"] == 59, "the tail is cut, not the order"


def test_a_reach_cuts_a_tool_message_by_tokens_and_none_cuts_by_characters():
    """The flat 6000 characters is what every run so far measured, so it is what a
    conversation with no reach still gets."""

    long = "the kiln cracked again. " * 2000
    assert cut(long, None) == long[:CUT]
    assert cut("short", None) == "short"
    trimmed = cut(long, 200)
    assert estimate_tokens(trimmed) <= 200 and len(trimmed) < len(long)
    assert cut("short", 200) == "short", "under the budget nothing is touched"


def test_converse_offers_look_around_and_a_reach_reaches_its_result():
    """The plumbing: `reach` is a conversation's, so it has to arrive at the tools and at
    the cut on the tool message. Mutation: pass it to `tools_for` and not to `cut`, and a
    caller's own fat tool result is still trimmed at 6000 characters."""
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
    streamed = converse_stream(
        "who?", AROUND_GRAPH, ScriptedModel([call("look_around", ids=["topic:ceramics"])]),
        on_event=lambda e: None, asking=Asking(reach=8000))
    assert streamed.read == ["topic:ceramics"]


def test_look_around_is_a_search_and_is_refused_on_the_last_turn():
    """A model that may still look around will look around instead of answering, which is
    the failure the last turn exists to end: the call is refused, not run."""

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
    """Tight drops a name no tool ever returned. What look_around read out *is* returned --
    the whole point of one fat call -- so a model may write about a neighbour and select it
    without a look_at of its own. Mutation: leave look_around out of `note(out.found, ...)`
    and the right answer is dropped as a guess."""
    model = SayingModel([call("look_around", ids=["topic:ceramics"], hops=2),
                         call("show", ids=["person:hollis", "org:tinsley"])],
                        "Hollis Fen teaches the class and Wren Halloway fires for "
                        "Tinsley Kilnworks.")
    out = converse("who could help with a cracked kiln?", AROUND_GRAPH, model)
    # `org:tinsley` is two hops out: nothing was read that it is joined to, so the only
    # thing that makes it known is that look_around read it out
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
    model = ScriptedModel([call("summarise"),
                           call("show", ids=["person:ada", "topic:compilers"])])
    out = converse("what is this community about?", GRAPH, model, asking=Asking(summary=True))
    assert out.steps.count("read the graph at a glance") == 1
    assert out.show == ["person:ada", "topic:compilers"]
    # what the summary read out counts as found, so it may be selected without a look_at
    assert set(out.found) == {"person:ada", "person:bea", "topic:compilers", "org:pellard"}
    assert not out.read
    told = model.told()
    assert "This graph holds 4 entries" in told


def test_a_broad_question_routes_to_the_summary_only_where_it_is_offered():
    """The examples are `graph.route`'s, and they are added only when the tool is: a broad
    question routed to something the model was never given is a question with no tool."""

    embedder = bag_of_words_embedder(
        *routing_prompts(summary=True).values(),
        ["what is this community about", "what does this group actually do",
         "who fixes machines"])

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
