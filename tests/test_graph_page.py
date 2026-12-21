"""The rendered graph page, driven in headless Chromium: loading, answers, review and history.

Each test drives the page the way a person does -- load it, click the buttons, select a
node, ask a question -- and each one is matched with a one-line edit to graph.html that
makes it fail. The match is named in the test's docstring.

Everything skips when Playwright, Chromium, or the vendored libraries are unavailable.
The graph under test is invented; no test reads any data file.
"""

from __future__ import annotations

import json

import pytest
from extras import optional

from tests.kit.page import PacedStream, ask, at_rest, sample_graph, settle

pw = optional("playwright.sync_api")

#: Every test here launches headless Chromium and drives a real page. Nothing in
#: the module is under a second, so the whole of it is what `-m "not slow"` drops.
pytest_plugins = ["extras"]
pytestmark = [pytest.mark.slow, pytest.mark.needs("playwright.sync_api", reason="poolhouse[scrape]")]


def test_the_page_loads_clean(open_page):
    """The counts, the libraries, the closed panel, the placeholder — with no errors."""
    page, errors = open_page()
    page.wait_for_selector("#stats b")
    stats = page.locator("#stats span").all_inner_texts()
    assert "4 nodes" in stats
    assert "2 links" in stats
    assert page.evaluate("[typeof d3, typeof topojson, typeof ForceGraph3D]") \
        == ["object", "object", "function"]
    assert page.get_attribute("#display-btn", "aria-expanded") == "false"
    assert page.locator(".menu.display-open").count() == 0
    assert page.locator("#detail .placeholder h3").text_content() \
        == "What is here, and how it joins up"
    assert errors == []


def test_quote_links_respect_word_boundaries(open_page):
    """Fails when the linkify RegExp flags go from 'giu' to 'gi'."""
    page, errors = open_page()
    settle(page)
    page.locator("#graph g.node", has_text="Ada Lovelace").first.press("Enter")
    page.wait_for_selector("#detail blockquote.msg")
    assert page.locator('#detail button.ref[data-id="topic:iron"]').count() == 1
    assert errors == []


def test_an_answer_lights_only_what_it_names(open_page):
    """Fails when the u flag is dropped from the word-splitting regex in words().

    A model that does not call ``show`` leaves the prose as the only witness to what its
    answer was about. Lighting everything the tools touched instead lit the topic a question
    about people was found through, and left the people dark.
    """
    reply = {"content": "Ada Lovelace kept coming back to it.",
             "ids": ["person:ada", "topic:iron", "org:quenlow"], "why": ""}
    page, errors = open_page(served=True, ask_reply=reply)
    page.wait_for_selector("#stats b")
    ask(page, "who kept coming back to iron?")
    pw.expect(page.locator("#detail h3")).to_have_text("In this answer · 1")
    assert page.locator('#detail .links button[data-id="person:ada"]').count() == 1
    assert page.locator('#detail .links button[data-id="org:quenlow"]').count() == 0
    assert errors == []


def test_show_beats_everything_else_the_tools_touched(open_page):
    """What lights up is what the model says its answer is about, not its working."""
    reply = {"content": "They both keep at it.",
             "ids": ["topic:iron"], "read": ["topic:iron"],
             "show": ["person:ada", "org:quenlow"], "why": ""}
    page, errors = open_page(served=True, ask_reply=reply)
    page.wait_for_selector("#stats b")
    ask(page, "who keeps at iron?")
    pw.expect(page.locator("#detail h3")).to_have_text("In this answer · 2")
    assert page.locator('#detail .links button[data-id="person:ada"]').count() == 1
    assert errors == []


def test_hidden_beats_any_display_rule(open_page):
    """Fails when .detail gains a display rule and .detail[hidden] loses its own."""
    page, errors = open_page()
    page.wait_for_selector("#detail")
    shown = page.eval_on_selector(
        "#detail",
        "el => { el.hidden = true; const d = getComputedStyle(el).display;"
        " el.hidden = false; return d; }")
    assert shown == "none"
    assert errors == []


def test_a_second_ask_carries_only_what_was_gathered(open_page):
    """Fails when the highlighted array is dropped, or when it is filled from the last answer.

    An answer's own nodes are not a standing selection: carrying them into the next
    question drags its strangers along. Only a deliberate pick or selection travels.
    """
    reply = {"content": "Ada Lovelace works on iron.",
             "ids": ["person:ada", "topic:iron"], "why": ""}
    page, errors = open_page(served=True, ask_reply=reply)
    page.wait_for_selector("#stats b")
    page.fill("#q", "who works on iron?")
    with page.expect_request("**/ask") as first:
        page.press("#q", "Enter")
    pw.expect(page.locator("#detail h3")).to_have_text("In this answer \u00b7 2")
    page.fill("#q", "and the org?")
    with page.expect_request("**/ask") as second:
        page.press("#q", "Enter")
    assert "highlighted" not in json.loads(first.value.post_data)
    # the answer lit two nodes, and neither was gathered by hand
    assert "highlighted" not in json.loads(second.value.post_data)
    # gathering one deliberately does travel
    at_rest(page)
    assert page.evaluate("[...graphModel.picked]") == []
    assert page.evaluate("graphModel.selected") is None
    page.locator("#graph g.node", has_text="Ada Lovelace").first.click(modifiers=["Shift"])
    page.fill("#q", "what about them?")
    with page.expect_request("**/ask") as third:
        page.press("#q", "Enter")
    assert json.loads(third.value.post_data)["highlighted"] == ["person:ada"]
    assert errors == []


def test_history_replays_the_messages_in_order(open_page):
    """Fails when the chronological sort in buildHistory runs newest-first."""
    page, errors = open_page()
    settle(page)
    assert page.locator(".tools #history").count() == 1
    page.evaluate("window.__historyClock = 3000")
    page.click("#history")
    assert page.text_content("#history") == "■ stop"
    assert page.get_attribute("#history", "aria-pressed") == "true"
    # the first pulse lights exactly one edge: the older message's — works_on, index 0
    first = page.wait_for_function(
        "() => { const lit = [...document.querySelectorAll('#graph .link')]"
        ".flatMap((l, i) => (l.classList.contains('lit') ? [i] : []));"
        " return lit.length === 1 ? lit[0] + 1 : false; }"
    ).json_value() - 1
    assert first == 0
    page.wait_for_selector("#graph circle.orb-core", state="attached")
    page.wait_for_function(
        "() => document.querySelectorAll('#graph .node.lit').length === 2")
    caption = page.text_content("#history-when")
    assert caption and "Ada" not in caption and "iron" not in caption
    page.click("#history")
    assert page.locator("#graph circle.orb-core, #graph circle.orb-halo").count() == 0
    assert page.locator("#graph .link.lit").count() == 0
    assert page.locator("#graph .node.lit").count() == 0
    assert page.text_content("#history") == "▶ history"
    assert page.get_attribute("#history", "aria-pressed") == "false"
    assert page.is_hidden("#history-when")
    assert errors == []


def test_a_finished_history_run_leaves_nothing_behind(open_page):
    """Fails when the closing stopHistory timer is dropped from playHistory."""
    page, errors = open_page()
    settle(page)
    page.evaluate("window.__historyClock = 400")
    page.click("#history")
    assert page.get_attribute("#history", "aria-pressed") == "true"
    page.wait_for_function(
        "() => document.getElementById('history').getAttribute('aria-pressed') === 'false'")
    assert page.locator("#graph circle.orb-core, #graph circle.orb-halo").count() == 0
    assert page.locator("#graph .link.lit").count() == 0
    assert page.locator("#graph .node.lit").count() == 0
    assert page.text_content("#history") == "▶ history"
    assert page.is_hidden("#history-when")
    assert errors == []


REVIEW = [
    {"id": "r1", "index": 1, "at": "2026-01-02T09:00:00Z", "kind": "Fix my information",
     "attested": True, "claimed": "person:ada", "claimedLabel": "Ada Lovelace",
     "concerns": [], "text": "I do not work on iron any more",
     "targets": [{"key": "node:topic:iron", "label": "iron"}],
     "edits": [{"op": "remove_edge", "target": "person:ada", "other": "topic:iron",
                "name": "works_on", "reason": "asked to", "problems": []}],
     "status": "proposed"},
    {"id": "r2", "index": 2, "at": "2026-01-03T09:00:00Z", "kind": "Remove something",
     "attested": False, "claimed": "", "claimedLabel": "Grace Hopper",
     "concerns": ["not attested as their own information"],
     "text": "take that org out", "targets": [],
     "edits": [{"op": "remove_node", "target": "org:quenlow", "reason": "asked",
                "problems": ["the entry 'org:quenlow' is not in the graph"]}],
     "status": "accepted"},
]


def test_the_review_panel_lists_what_the_server_sent(open_page):
    """Fails when the loadReview() call at the bottom of the review block is deleted."""
    page, errors = open_page(served=True, review=REVIEW, origin="http://127.0.0.1/")
    page.wait_for_selector("#review-box:not([hidden])", state="attached")
    page.eval_on_selector("#ask-box", "el => { el.open = true }")
    # an addressed request has left the list; the count is what still waits
    assert page.text_content("#review-count") == "1"
    page.eval_on_selector("#review-box", "el => { el.open = true }")
    reqs = page.locator("#review-list .req")
    assert reqs.count() == 1
    first = reqs.nth(0).inner_text()
    assert "2026-01-02 09:00" in first and "Fix my information" in first
    assert "attested" in first and "NOT ATTESTED" not in first
    assert "from: Ada Lovelace" in first
    assert "unjoin person:ada -works_on-> topic:iron — asked to" in first
    assert reqs.nth(0).locator('button[data-act="accept"]').count() == 1
    assert reqs.nth(0).locator('button[data-act="refuse"]').count() == 1
    # the addressed one is a toggle away, so Undo stays reachable
    toggle = page.locator("#review-done")
    assert "1 addressed" in toggle.inner_text()
    toggle.click()
    reqs = page.locator("#review-list .req")
    assert reqs.count() == 2
    second = reqs.nth(1).inner_text()
    assert "NOT ATTESTED" in second
    assert "not attested as their own information" in second
    assert "the graph says: the entry 'org:quenlow' is not in the graph" in second
    assert reqs.nth(1).locator('button[data-act="undo"]').count() == 1
    assert "Refresh graph" in page.text_content("#review-box .review-note")
    assert errors == []


def test_accepting_posts_the_id_and_refetches_the_list(open_page):
    """Fails when the POST body in paintReview loses its action field."""
    page, errors = open_page(served=True, review=REVIEW, origin="http://127.0.0.1/")
    page.wait_for_selector("#review-box:not([hidden])", state="attached")
    page.eval_on_selector("#ask-box", "el => { el.open = true }")
    page.eval_on_selector("#review-box", "el => { el.open = true }")
    with page.expect_request(
            lambda r: r.url == "http://127.0.0.1/review" and r.method == "POST") as posted, \
         page.expect_request(
            lambda r: r.url == "http://127.0.0.1/review" and r.method == "GET") as refetched:
        page.click('#review-list button[data-act="accept"]')
    assert json.loads(posted.value.post_data) == {"id": "r1", "action": "accept"}
    assert refetched.value is not None
    page.wait_for_selector("#review-list .req")
    assert errors == []


def test_a_page_not_on_loopback_never_shows_review(open_page):
    """Fails when the review block stops standing behind the loopback gate."""
    page, errors = open_page(served=True, review=REVIEW)
    page.wait_for_selector("#stats b")
    page.wait_for_timeout(500)
    assert page.locator("#review-box").is_hidden()
    assert page.locator("#review-list .req").count() == 0
    assert errors == []


def test_what_was_read_lights_up_not_everything_found(open_page):
    """A broad search must not flood the graph: read+path light, found alone is a fallback."""
    reply = {"content": "Ada works on iron.", "ids": ["person:ada", "topic:iron", "org:quenlow"],
             "read": ["person:ada"], "path": [], "found": ["topic:iron", "org:quenlow"], "why": ""}
    page, errors = open_page(served=True, ask_reply=reply)
    page.wait_for_selector("#stats b")
    ask(page, "who works on iron?")
    pw.expect(page.locator("#detail h3")).to_have_text("In this answer · 1")
    assert page.input_value("#q") == ""
    assert errors == []


def test_a_streamed_answer_fills_the_thinking_then_the_bubble(open_page):
    """Fails when the SSE loop in askStream stops feeding events into the bubble."""
    events = [
        {"event": "thinking", "text": "find who works iron. "},
        {"event": "tool", "name": "look_up", "detail": "'iron'"},
        {"event": "tool_result", "name": "look_up", "count": 2},
        {"event": "answer", "text": "Ada Lovelace "},
        {"event": "answer", "text": "works on iron."},
        {"event": "done", "content": "Ada Lovelace works on iron.",
         "ids": ["person:ada", "topic:iron"], "read": ["person:ada"], "path": [],
         "found": ["topic:iron"], "why": "looked up 'iron'"},
    ]
    body = "".join(f"data: {json.dumps(e)}\n\n" for e in events)
    page, errors = open_page(served=True, ask_stream=body)
    page.wait_for_selector("#stats b")
    ask(page, "who works on iron?")
    # the answer names Ada and iron, and both are what it is about; before this it lit
    # whatever look_at had been given, which is the working rather than the answer
    pw.expect(page.locator("#detail h3")).to_have_text("In this answer · 2")
    trace = page.locator("#qturns .t .think .trace").text_content()
    assert "find who works iron." in trace
    assert "look_up 'iron'" in trace and "2 back" in trace
    assert page.locator("#qturns .t .said").inner_text() == "Ada Lovelace works on iron."
    # the trace folds away once the answer has landed
    assert page.get_attribute("#qturns .t .think", "open") is None
    assert "2 lit up" in page.text_content("#qturns .t .how summary")  # folded into the answer
    assert errors == []


def test_a_show_call_streamed_into_the_answer_is_never_printed(open_page):
    events = [
        {"event": "answer", "text": "Ada Lovelace works on iron. "},
        {"event": "answer", "text": 'show {"ids": ["person'},
        {"event": "answer", "text": ':ada"]}'},
        {"event": "done", "content": "Ada Lovelace works on iron.", "show": ["person:ada"],
         "ids": ["person:ada"], "read": [], "path": [], "found": [], "why": ""},
    ]
    paced = PacedStream(events)
    try:
        page, errors = open_page(served=True, stream_from=paced.url, origin=paced.origin)
        page.wait_for_selector("#stats b")
        ask(page, "who works on iron?")
        said = page.locator("#qturns .t .said")
        paced.release()
        pw.expect(said).to_have_text("Ada Lovelace works on iron.")
        for _ in range(2):
            paced.release()
            page.wait_for_timeout(150)
            assert "show" not in said.inner_text() and "{" not in said.inner_text()
        paced.release()
        pw.expect(page.locator("#detail h3")).to_have_text("In this answer · 1")
        assert said.inner_text() == "Ada Lovelace works on iron."
        assert errors == []
    finally:
        paced.close()


def test_the_line_above_the_trace_says_what_is_happening_now(open_page):
    """Fails when feed() in askStream stops writing the summary.now line on each event."""
    events = [
        {"event": "tool", "name": "look_up", "detail": "'robotics'"},
        {"event": "tool_result", "name": "look_up", "count": 4},
        {"event": "tool", "name": "look_at", "detail": "2 ids"},
        {"event": "tool_result", "name": "look_at", "count": 2},
        {"event": "answer", "text": "Grace Hopper "},
        {"event": "answer", "text": "is at Quenlow Robotics."},
        {"event": "done", "content": "Grace Hopper is at Quenlow Robotics.",
         "ids": ["person:grace", "org:quenlow"], "read": ["person:grace", "org:quenlow"],
         "show": ["person:grace", "org:quenlow"], "path": [], "found": [],
         "why": "looked up 'robotics'; read 2 entries"},
    ]
    paced = PacedStream(events)
    try:
        page, errors = open_page(served=True, stream_from=paced.url, origin=paced.origin)
        page.wait_for_selector("#stats b")
        ask(page, "who is at the robotics company?")
        now = page.locator("#qturns .t .think summary.now")
        # nothing has arrived: the line says so, and it is the fold's own summary, so it
        # reads the same whether the trace is open or folded away
        pw.expect(now).to_have_text("thinking")
        paced.release()
        pw.expect(now).to_have_text("looking up 'robotics'")
        paced.release()
        pw.expect(now).to_have_text("looking up 'robotics' → 4 back")
        paced.release()
        pw.expect(now).to_have_text("reading 2 entries")
        paced.release()
        pw.expect(now).to_have_text("reading 2 entries → 2 back")
        paced.release()
        pw.expect(now).to_have_text("answering")
        paced.release()
        pw.expect(now).to_have_text("answering")
        paced.release()
        pw.expect(now).to_have_text("looked up 1, read 2 entries")
        pw.expect(page.locator("#detail h3")).to_have_text("In this answer · 2")
        # the raw trace underneath is untouched: the same step lines as before the live line
        assert page.locator("#qturns .t .think .step").all_text_contents() == [
            "▸ look_up 'robotics'", "  → 4 back", "▸ look_at 2 ids", "  → 2 back"]
        assert page.locator("#qturns .t .said").inner_text() == "Grace Hopper is at Quenlow Robotics."
        assert errors == []
    finally:
        paced.close()


def test_a_reopened_answer_gets_its_tally_back(open_page):
    """Fails when reopen() stops handing a remembered turn's steps to thoughtOver()."""
    kept = {"thread": "c1", "turns": [
        {"role": "user", "text": "who is at the robotics company?"},
        {"role": "assistant", "text": "Grace Hopper is at Quenlow Robotics.",
         "steps": ["looked up 'robotics'", "read 1 entry"]},
    ]}
    page, errors = open_page(served=True, thread=kept)
    page.wait_for_selector("#stats b")
    pw.expect(page.locator("#qturns .t .think summary.now")).to_have_text(
        "looked up 'robotics', read 1 entry")
    # the steps fold away underneath as a trace would, and the words stay the spoken part
    assert page.get_attribute("#qturns .t .think", "open") is None
    assert page.locator("#qturns .t .think .step").all_text_contents() == [
        "▸ looked up 'robotics'", "▸ read 1 entry"]
    assert page.locator("#qturns .t .said").inner_text() == "Grace Hopper is at Quenlow Robotics."
    # the question was asked, not answered: no trace on it
    assert page.locator("#qturns .t.mine .think").count() == 0
    assert errors == []


def test_the_history_chip_is_there_only_when_a_link_carries_a_message(open_page):
    """A graph read from messages can be played through; one whose links carry none has no
    run to start, and the chip that would start it is not on the toolbar. Fails when the
    chip is drawn whatever the links carry."""
    page, errors = open_page()
    settle(page)
    assert page.is_visible(".tools #history")
    assert errors == []

    quiet = sample_graph()
    quiet["messages"] = {}
    for edge in quiet["edges"]:
        edge["messages"] = []
    page, errors = open_page(quiet)
    settle(page)
    assert page.locator(".tools #history").count() == 1
    assert page.is_hidden(".tools #history")
    assert page.is_hidden("#history-when")
    assert errors == []


def test_the_pane_says_which_model_answers_and_what_it_spent(open_page):
    """`ask-trace` reads `/ask/model` for the name over the box, folds the answer's own
    `spent` into the line above the trace, and writes the conversation's `session` under the
    heading.

    Fails when the cost readout is left off the tally, and when the session total never
    reaches the line under the heading.
    """
    spent = {"seconds": 2.5, "calls": 3, "read_tokens": 900, "cached_tokens": 100,
             "completion_tokens": 40, "context_peak": 12000}
    session = {"answers": 2, "seconds": 5, "calls": 4, "read_tokens": 1800,
               "cached_tokens": 200, "completion_tokens": 70}
    events = [
        {"event": "tool", "name": "look_up", "detail": "'iron'"},
        {"event": "answer", "text": "Ada Lovelace works on iron."},
        {"event": "done", "content": "Ada Lovelace works on iron.",
         "ids": ["person:ada"], "show": ["person:ada"], "why": "looked up 'iron'",
         "model": "atlas-4-mini-UD-IQ4_XS.gguf", "spent": spent, "session": session},
    ]
    body = "".join(f"data: {json.dumps(e)}\n\n" for e in events)
    page, errors = open_page(served=True, ask_stream=body,
                             ask_model={"model": "atlas-4-mini-UD-IQ4_XS.gguf",
                                        "slot_context": 32000})
    page.wait_for_selector("#stats b")
    pw.expect(page.locator("#askpane-title")).to_have_text("Ask atlas-4-mini (IQ4_XS)")

    ask(page, "who works on iron?")
    now = page.locator("#qturns .t .think summary.now")
    pw.expect(now).to_contain_text("looked up 1")
    pw.expect(now).to_contain_text("answered by atlas-4-mini (IQ4_XS)")
    pw.expect(now).to_contain_text("3 calls")
    pw.expect(now).to_contain_text("read 900, cached 100")
    pw.expect(now).to_contain_text("context 12k of 32k")

    said = page.locator("#askpane-session")
    pw.expect(said).to_contain_text("this session: 2 answers")
    pw.expect(said).to_contain_text("read 1800, cached 200, wrote 70")
    assert errors == []
