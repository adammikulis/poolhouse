"""SDK chat endpoint authority, alias and cancellation contracts."""

import asyncio
import json

import httpx2
import pytest
from test_fleet_ui_founded import (  # noqa: F401  (fixtures: a real daemon reads this test's own node)
    alone,
    unfounded_node,
)

from poolhouse.client.sdk import FleetTransport, local_client
from poolhouse.fleet.chat import Target, reply_text
from poolhouse.fleet.sdk_chat import stream
from poolhouse.testing.canned import (
    CANNED_MARKER,
    CANNED_MODEL_ID,
    Canned,
    CannedServer,
    canned_stream_reply,
    marked,
)

pytest_plugins = ("testfarm_kit",)  # the `node_binary` fixture


@pytest.mark.redteam
def test_sdk_cannot_change_selected_member_endpoint(monkeypatch):
    touched = []
    monkeypatch.setattr("poolhouse.client.sdk.open_stream", lambda *a, **k: touched.append(a))
    transport = FleetTransport("http://127.0.0.1:4567/infer/v1/chat/completions", "secret")
    request = httpx2.Request("POST", "https://api.openai.com/v1/chat/completions", json={})
    with pytest.raises(ValueError, match="selected model endpoint"):
        asyncio.run(transport.handle_async_request(request))
    assert touched == []


def test_sdk_explicit_member_prefix_and_no_environment_credentials(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "environment-key")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://unselected.invalid")
    client = local_client(Target("display", "http://127.0.0.1:4567/infer/v1/chat/completions"),
                          "server-alias")
    assert str(client.base_url) == "http://127.0.0.1:4567/infer/v1/"
    assert client.api_key != "environment-key"
    assert client.max_retries == 0
    asyncio.run(client.close())


def test_sdk_stream_alias_and_consumer_cancellation_closes_response(monkeypatch):
    from poolhouse.client import sdk

    opened = []
    original = sdk.open_stream

    def recording(*args, **kwargs):
        response = original(*args, **kwargs)
        opened.append(response)
        return response

    monkeypatch.setattr(sdk, "open_stream", recording)
    fake = CannedServer(Canned(pieces=("first", "second"), gap=0.05))
    try:
        target = Target("display", f"http://127.0.0.1:{fake.port}/v1/chat/completions",
                        alias="server-alias")
        pieces = stream(target, {"model": target.alias, "max_output_tokens":32000, "messages": [{"role": "user", "content": "hi"}]})
        assert reply_text(next(pieces)) == f"{CANNED_MARKER} ", "the marker is the first piece"
        assert reply_text(next(pieces)) == "first"
        pieces.close()
        assert opened and opened[0].closed
        request = json.loads(fake.requests[-1][2])
        assert request["model"] == "server-alias"
        assert request["max_tokens"] == 32000
        assert request["stream"] is True
    finally:
        fake.close()


@pytest.fixture
def sdk_playwright():
    # Close the browser event loop before this module's direct SDK tests.
    browser_api = pytest.importorskip("playwright.sync_api", reason="poolhouse[scrape]")

    with browser_api.sync_playwright() as playwright:
        yield playwright


@pytest.mark.slow
def test_browser_sends_sdk_chat_and_reloads_saved_answer(alone, tmp_path, sdk_playwright):  # noqa: F811
    from playwright.sync_api import expect

    from poolhouse.fleet.conversations import Conversations
    from poolhouse.fleet.serving import Serving as ModelsServing
    from tests.kit.daemon import Serving

    fake = CannedServer(Canned(served_path="qwen-sdk.gguf", pieces=("A live ", "SDK answer"), gap=2.0))
    served = Serving(tmp_path)
    served.ui.settings.setup_done = True
    served.ui.settings.context = 8192            # a saved choice: the output slider's top is the context
    served.ui.root = tmp_path
    served.ui.serving = ModelsServing(tmp_path / "models.json")
    served.ui.serving.register(fake.port, ["qwen-sdk.gguf"])
    served.ui.conversations = Conversations(tmp_path / "chats")
    browser = sdk_playwright.chromium.launch(headless=True)
    try:
        page = browser.new_page()
        page.goto(f"http://127.0.0.1:{served.port}/ui#chat")
        page.click('#conversation-details')
        page.get_by_role('slider', name='Maximum output tokens', exact=True).press('End')
        page.get_by_role('slider', name='Maximum output tokens', exact=True).press('ArrowLeft')
        expect(page.get_by_role('slider', name='Maximum output tokens', exact=True)).to_have_attribute('aria-valuetext', '4,096 tokens')
        page.get_by_role("textbox", name="Message", exact=True).fill("Say hello")
        page.get_by_role("textbox", name="Message", exact=True).press("Enter")
        expect(page.locator("chat-view #chat-messages")).to_contain_text("A live ")
        assert "SDK answer" not in page.locator("chat-view #chat-messages").inner_text()
        expect(page.locator("chat-view #chat-messages")).to_contain_text(marked("A live SDK answer"))
        expect(page.locator("chat-view #chat-cancel")).to_be_hidden()
        page.reload()
        expect(page.locator("chat-view #chat-messages")).to_contain_text(marked("A live SDK answer"))
        request = fake.sent_to("/v1/chat/completions")[0]
        assert request["model"] == CANNED_MODEL_ID, "the request names the model the server reports"
        assert request["max_tokens"] == 4096 and request["stream"] is True
    finally:
        browser.close()
        served.close()
        fake.close()


def test_disconnect_cancels_while_upstream_is_waiting_for_next_token():
    import socket
    import time

    fake = CannedServer(Canned(pieces=("first", "late"), gap=10))
    browser, handler = socket.socketpair()
    pieces = stream(Target("qwen", f"http://127.0.0.1:{fake.port}/v1/chat/completions"),
                    {"model": "qwen", "messages": [{"role": "user", "content": "hi"}]},
                    connection=handler)
    try:
        assert reply_text(next(pieces)) == f"{CANNED_MARKER} "
        browser.close()
        began = time.monotonic()
        assert list(pieces) == []
        assert time.monotonic() - began < 1
    finally:
        pieces.close()
        browser.close()
        handler.close()
        fake.close()


def test_sdk_preserves_reasoning_alongside_the_answer():
    from poolhouse.fleet.chat import reply_parts

    fake = CannedServer(Canned())
    fake.frames = lambda body: [canned_stream_reply([{"reasoning_content": "Consider the evidence."},
                                                     {"content": "The answer."}])[1]]
    try:
        target = Target("qwen", f"http://127.0.0.1:{fake.port}/v1/chat/completions")
        reply = b"".join(stream(target, {"model": "qwen", "messages": [{"role": "user", "content": "hi"}]}))
        assert reply_parts(reply) == (marked("The answer."), "Consider the evidence.")
    finally:
        fake.close()


@pytest.mark.slow
def test_output_tokens_selected_while_the_chat_page_loads_are_kept(tmp_path, sdk_playwright):
    from playwright.sync_api import expect

    from tests.kit.daemon import Serving

    served = Serving(tmp_path)
    served.ui.settings.setup_done = True
    served.ui.settings.context = 8192            # a saved choice: the output slider's top is the context
    held = []
    browser = sdk_playwright.chromium.launch(headless=True)
    try:
        page = browser.new_page()
        page.route("**/ui/models", lambda route: route.continue_() if held else held.append(route))
        page.goto(f"http://127.0.0.1:{served.port}/ui#chat")
        page.click('#conversation-details')
        page.get_by_role('slider', name='Maximum output tokens', exact=True).press('End')
        page.get_by_role('slider', name='Maximum output tokens', exact=True).press('ArrowLeft')
        held[0].continue_()
        page.wait_for_load_state("networkidle")
        expect(page.get_by_role('slider', name='Maximum output tokens', exact=True)).to_have_attribute('aria-valuetext', '4,096 tokens')
    finally:
        browser.close()
        served.close()
