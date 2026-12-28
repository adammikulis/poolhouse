"""The look and the turns of a model chat: composer at the bottom, code copy, edit and regenerate."""
from __future__ import annotations

import importlib.util
import json
import os
import sys
from pathlib import Path

import pytest
from person_kit import install_tasks_extension

from poolhouse.fleet.conversations import Conversations
from poolhouse.testing.canned import CANNED_HEADER, CANNED_HEADER_VALUE, canned_stream_reply, marked
from tests.kit.daemon import Serving

pytestmark = pytest.mark.slow


@pytest.fixture
def chat_browser(tmp_path, browser_owner, monkeypatch):
    """An isolated daemon and page. No founded node: that fixture is POSIX-only, and nothing here needs one."""
    monkeypatch.setenv("POOLHOUSE_HOME", str(tmp_path / "home"))
    install_tasks_extension(monkeypatch)
    served = Serving(tmp_path)
    try:
        served.ui.settings.setup_done = True
        served.ui.root = tmp_path
        served.ui.conversations = Conversations(tmp_path / "chats")
        with browser_owner.pages() as page:
            page.route("**/ui/chat", lambda route: route.fulfill(json={"models": [{"model": "model-a", "local": True}]}))
            yield served, page
    finally:
        served.close()


REPLY = "Brake **before** the line.\n\n```python\nprint('hi')\n```\n\n- one\n- two"


def shot(page, name):
    """Save a screenshot for a person to read, when a folder for them is named."""
    folder = os.environ.get("POOLHOUSE_CHAT_SHOTS")
    if folder:
        page.screenshot(path=str(Path(folder) / f"{name}.png"))


def seeded(served, page, width, height):
    page.set_viewport_size({"width": width, "height": height})
    saved = served.ui.conversations.start(model="model-a", title="Braking")
    served.ui.conversations.append(saved.id, "user", "Explain emergency braking")
    served.ui.conversations.append(saved.id, "assistant", REPLY)
    page.goto(f"http://127.0.0.1:{served.port}/ui#chat")
    page.locator("chat-view #chat-pickrow").wait_for(state="visible")
    return saved


def open_saved(page, width):
    if width < 760:
        page.locator("#conversation-mobile-nav").click()
        shot(page, f"drawer-{width}")
    page.get_by_role("link", name="Braking", exact=True).click()


@pytest.mark.parametrize(("width", "height"), [(390, 844), (1440, 900)])
def test_composer_stays_at_the_bottom_and_nothing_overflows(chat_browser, width, height):
    from playwright.sync_api import expect
    served, page = chat_browser
    seeded(served, page, width, height)
    composer = page.locator("chat-view #chat-askrow")
    shot(page, f"empty-{width}")
    for state in ("empty", "conversation"):
        box = composer.bounding_box()
        assert height * 0.7 < box["y"] and box["y"] + box["height"] <= height, state
        assert box["x"] >= 0 and box["x"] + box["width"] <= width, state
        assert page.evaluate("document.documentElement.scrollWidth") <= width, state
        if state == "empty":
            open_saved(page, width)
            expect(page.locator("chat-view .code-block")).to_have_count(1)
            expect(page.get_by_role("button", name="Copy code")).to_be_visible()
            expect(page.locator("chat-view .chats")).to_be_visible(visible=width >= 760)
            shot(page, f"conversation-{width}")
    page.locator("chat-view #chat-model-button").click()
    expect(page.locator("#chat-model-list")).to_contain_text("on this device")
    shot(page, f"models-{width}")


def test_edit_and_regenerate_replace_the_last_turn(chat_browser):
    from playwright.sync_api import expect
    served, page = chat_browser
    sent = []

    def model(route):
        if route.request.method == "GET":
            route.fulfill(json={"models": [{"model": "model-a", "local": True}]})
            return
        request = json.loads(route.request.post_data)
        sent.append([one["content"] for one in request["messages"]])
        cid, answer = request["conversation"], f"Answer {len(sent)}"
        served.ui.conversations.append(cid, "user", request["messages"][-1]["content"])
        served.ui.conversations.append(cid, "assistant", marked(answer))
        route.fulfill(content_type="text/event-stream", headers={CANNED_HEADER: CANNED_HEADER_VALUE},
                      body=canned_stream_reply([{"content": answer}])[1])

    page.unroute("**/ui/chat")
    page.route("**/ui/chat", model)
    saved = seeded(served, page, 1440, 900)
    open_saved(page, 1440)
    stored = lambda: [one.content for one in served.ui.conversations.get(saved.id).messages]  # noqa: E731
    page.get_by_role("button", name="Regenerate").click()
    expect(page.locator("chat-view #chat-messages")).to_contain_text(marked("Answer 1"))
    assert sent[-1] == ["Explain emergency braking"]
    assert stored() == ["Explain emergency braking", marked("Answer 1")]
    page.get_by_role("button", name="Edit", exact=True).click()
    composer = page.get_by_role("textbox", name="Message", exact=True)
    expect(composer).to_have_value("Explain emergency braking")
    composer.fill("Explain regenerative braking")
    composer.press("Enter")
    expect(page.locator("chat-view #chat-messages")).to_contain_text(marked("Answer 2"))
    assert stored() == ["Explain regenerative braking", marked("Answer 2")]
    expect(page.locator("chat-view .msg")).to_have_count(2)


BRIDGE = """
window.asked = [];
let chosen = 'small';
window.__TAURI__ = {core: {Channel: class {}, invoke: async (command, args) => {
  const name = command.split('|')[1];
  window.asked.push([name, args.id || null]);
  if (name === 'models') return {room: '', models: ['small', 'large'].map(id => ({id, title: `Model ${id}`, about: '',
    bytes: 1e9, installed: true, chosen: id === chosen, stored: 1e9, verdict: '', download: null}))};
  if (name === 'use_model') { chosen = args.id; return {}; }
  if (name === 'chat') { args.channel.onmessage({text: '[CANNED RESPONSE, NOT A MODEL] Phone answer'}); return {}; }
  return {};
}}};
"""


def test_phone_chat_has_a_model_selector_and_a_composer_at_the_bottom(tmp_path, browser_owner):
    """The phone build's own page, served as the app serves it, with the native bridge stood in for."""
    from playwright.sync_api import expect
    spec = importlib.util.spec_from_file_location(
        "android_build", Path(__file__).parent.parent / "app" / "android" / "build.py")
    build = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(Path(spec.origin).parent))
    try:
        spec.loader.exec_module(build)
        build.phone_page(tmp_path / "page")
    finally:
        sys.path.remove(str(Path(spec.origin).parent))

    def serve(route):
        path = route.request.url.split("tauri.localhost/", 1)[1].split("#")[0].split("?")[0] or "index.html"
        found = tmp_path / "page" / path
        if not found.is_file():
            route.fulfill(status=404)
            return
        kind = {".js": "text/javascript", ".css": "text/css", ".html": "text/html", ".svg": "image/svg+xml"}
        route.fulfill(body=found.read_bytes(), content_type=f"{kind.get(found.suffix, 'text/plain')}; charset=utf-8")

    with browser_owner.pages() as page:
        page.set_viewport_size({"width": 390, "height": 844})
        page.add_init_script(BRIDGE)
        page.route("http://tauri.localhost/**", serve)
        page.goto("http://tauri.localhost/#chat")
        chat = page.locator(".phone-chat")
        picker = chat.get_by_label("Model")
        expect(picker).to_have_value("small")
        expect(picker.locator("option")).to_have_text(["Model small · on this phone", "Model large · on this phone"])
        expect(page.get_by_text("Chat with Model small")).to_have_count(0)
        picker.select_option("large")
        page.wait_for_function("() => window.asked.some(([n, id]) => n === 'use_model' && id === 'large')")
        composer = chat.locator("form")
        box = composer.bounding_box()
        assert box["y"] > 844 * 0.7 and box["y"] + box["height"] <= 844
        assert page.evaluate("document.documentElement.scrollWidth") <= 390
        chat.get_by_role("textbox", name="Message").fill("Hello")
        chat.get_by_role("textbox", name="Message").press("Enter")
        expect(chat.locator(".turn.assistant")).to_contain_text("Phone answer")
        expect(chat.locator(".turn.user")).to_have_text("Hello")
        shot(page, "phone-390")
