"""The phone's page in a browser: where it opens, and a QR code read from its camera by the phone's plugin, not the WebView."""

from __future__ import annotations

import base64
import contextlib
import json
import mimetypes
import sys
from pathlib import Path
from urllib.parse import urlsplit

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "app" / "android"), str(ROOT / "src"), str(ROOT / "scripts")]

import build  # noqa: E402

pytestmark = pytest.mark.slow

LINK = "poolhouse://link?v=1&pin=" + "a" * 43 + "&code=ABCDEFGHJK&at=10.0.2.2%3A54321&name=Sample%20computer"
MODULE, WIDTH, HEIGHT = 12, 1280, 960
#: CANNED: the phone's plugin, which no browser has. It records what the page asks and answers as the plugin would; `read_code`
#: answers with the link when the frame it was given holds dark pixels, and the test reads the frame itself.
PLUGIN = """
window.__calls = [];
const nodeOn = () => sessionStorage.getItem("node") !== "off";
const reach = window.fetch.bind(window);
window.fetch = (input, init) => nodeOn() || !new URL(input?.url ?? input, location.href).pathname.startsWith("/ui/")
  ? reach(input, init) : Promise.reject(new TypeError("canned: this phone's node is off"));
window.__TAURI__ = {core: {Channel: class {}, invoke: async (command, args) => {
  const name = command.split("|")[1];
  window.__calls.push([name, args]);
  if (name === "node_state") return {on: nodeOn()};
  if (name === "set_node") { sessionStorage.setItem("node", args.on ? "on" : "off"); return {on: args.on}; }
  if (name === "state") return location.search === "?stay"
    ? {linked: false, offer: {address: "10.0.2.2:54321", code: "ABCDEFGHJK"}} : {linked: false};
  if (name === "link" && args.address === "nowhere") throw {message: "canned: the computer could not be reached"};
  if (name === "link") return {computer: "Canned computer", words: "canned words"};
  if (name === "models") return {room: "canned", models: ["Canned model A", "Canned model B"].map((title) =>
    ({id: title, title, about: "Canned.", bytes: 2.6e9, verdict: "canned", stored: 0, downloadable: true, installed: false, chosen: false}))};
  if (name === "read_code" && window.__misses-- > 0) return {};
  if (name === "read_code") return atob(args.data).split("").some((c) => c.charCodeAt(0) < 64) ? {text: window.__link} : {};
  return {};
}}};
"""
#: The camera: a canvas with the page's own QR symbol of the link, redrawn so the stream keeps giving frames.
CAMERA = """([link, module, width, height]) => {
  window.__link = link;
  const symbol = window.fleetModel.qrSymbol(link), canvas = document.createElement("canvas");
  canvas.width = width; canvas.height = height;
  const pen = canvas.getContext("2d");
  const draw = () => {
    pen.fillStyle = "#fff"; pen.fillRect(0, 0, width, height); pen.fillStyle = "#000";
    const left = (width - symbol.length * module) / 2, top = (height - symbol.length * module) / 2;
    symbol.forEach((row, y) => row.forEach((dark, x) => { if (dark) pen.fillRect(left + x * module, top + y * module, module, module); }));
  };
  draw(); setInterval(draw, 100);
  navigator.mediaDevices.getUserMedia = async () => (window.__stream = canvas.captureStream(10));
  return symbol;
}"""


#: CANNED: the daemon on the phone, which a desktop browser has not. It answers what the shell needs to draw itself, refuses the rest.
DAEMON = {"ui/setup": {"needs_setup": False, "needs_sign_in": False, "in_pool": False, "group": ""},
          "ui/session": {"signed_in": True},
          "ui/settings": {"name": "This phone", "settings": {}, "resolved_theme": {"base": "dark"}}}


def serve(folder: Path):
    def handle(route) -> None:
        name = urlsplit(route.request.url).path.lstrip("/") or "index.html"
        file = folder / name
        if file.is_file():
            route.fulfill(body=file.read_bytes(), content_type=mimetypes.guess_type(name)[0] or "application/octet-stream")
        elif name.startswith("ui/"):
            known = DAEMON.get(name)
            route.fulfill(status=200 if known else 503, content_type="application/json",
                          body=json.dumps(known or {"ok": False, "error": "canned: not answered in this test"}))
        else:
            route.fulfill(status=404, body="not found")
    return handle


@contextlib.contextmanager
def phone(tmp_path, browser_owner):
    """The phone's page, built, at a phone's size with the plugin canned; yields ``(page, errors)``."""
    build.phone_page(tmp_path / "dist")
    with browser_owner.pages(viewport={"width": 412, "height": 915}) as page:
        errors: list[str] = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.add_init_script(PLUGIN)
        page.route("http://tauri.localhost/**", serve(tmp_path / "dist"))
        yield page, errors


@pytest.mark.parametrize("address, route", [("", "chat"), ("?stay", "pool")], ids=["opened", "a-link-opened"])
def test_the_phone_opens_on_chat_and_a_link_opened_from_outside_on_pool(tmp_path, browser_owner, address, route):
    with phone(tmp_path, browser_owner) as (page, errors):
        page.goto(f"http://tauri.localhost/{address}")
        page.wait_for_function(f"() => window.fleetModel?.route === '{route}'")
        if route == "pool":
            field = page.get_by_role("textbox", name="Address or link", exact=True)
            assert field.input_value() == "10.0.2.2:54321"
        assert not errors


def test_the_phones_models_are_on_screen_when_models_opens_from_a_scrolled_page(tmp_path, browser_owner):
    with phone(tmp_path, browser_owner) as (page, errors):
        page.goto("http://tauri.localhost/#pool")
        page.get_by_role("button", name="Scan the code", exact=True).wait_for()
        page.evaluate("window.scrollTo(0, document.documentElement.scrollHeight)")
        assert page.evaluate("window.scrollY") > 0, "the page before Models has nothing to scroll"
        page.get_by_role("navigation", name="Workspace pages").get_by_role("link", name="Models", exact=True).click()
        page.get_by_text("Canned model B", exact=True).wait_for()
        expected = page.get_by_role("heading", name="Models on this phone", exact=True)
        page.wait_for_timeout(1000)  # the computer's own view below goes on drawing after the phone's part
        assert expected.bounding_box()["y"] >= 0, "the phone's models are above the screen"
        assert not errors


def test_a_link_opened_from_outside_shows_the_phones_own_part(tmp_path, browser_owner):
    with phone(tmp_path, browser_owner) as (page, errors):
        page.goto("http://tauri.localhost/?stay")  # what the plugin loads for a poolhouse:// link
        heading = page.get_by_role("heading", name="Link a computer", exact=True)
        heading.wait_for()
        page.get_by_role("heading", name="Your pools", exact=True).wait_for()
        page.wait_for_timeout(1000)  # the browser scrolls to the view the address names once it is shown
        assert heading.bounding_box()["y"] >= 0, "the page scrolled past the phone's own part"
        assert not errors


def test_a_refusal_of_the_plugin_is_shown_in_its_words(tmp_path, browser_owner):
    with phone(tmp_path, browser_owner) as (page, errors):
        page.goto("http://tauri.localhost/#pool")
        page.get_by_role("textbox", name="Address or link", exact=True).fill("nowhere")
        page.get_by_role("button", name="Link", exact=True).click()
        said = page.get_by_role("region", name="Link a computer", exact=True).get_by_role("status")
        said.filter(has_text="canned").wait_for(timeout=10_000)
        assert said.inner_text() == "canned: the computer could not be reached"
        assert not errors


def test_scanning_on_the_phone_reads_the_frame_with_the_plugin_and_links(tmp_path, browser_owner):
    with phone(tmp_path, browser_owner) as (page, errors):
        page.goto("http://tauri.localhost/#pool")
        scan = page.get_by_role("button", name="Scan the code", exact=True)
        scan.wait_for()
        symbol = page.evaluate(CAMERA, [LINK, MODULE, WIDTH, HEIGHT])
        scan.click()
        page.wait_for_function("() => window.__calls.some(([name]) => name === 'link')")
        calls = page.evaluate("window.__calls")

        frames = [args for name, args in calls if name == "read_code"]
        assert frames, "the page read the code without the phone's plugin"
        frame = frames[-1]
        grey = base64.b64decode(frame["data"])
        assert (frame["width"], frame["height"]) == (1024, 768)  # the camera's 1280 x 960, at most 1024 across
        assert len(grey) == 1024 * 768
        scale = 1024 / WIDTH
        left, top = (WIDTH - len(symbol) * MODULE) / 2, (HEIGHT - len(symbol) * MODULE) / 2
        read = [[grey[int((top + (y + 0.5) * MODULE) * scale) * 1024 + int((left + (x + 0.5) * MODULE) * scale)] < 128
                 for x in range(len(symbol))] for y in range(len(symbol))]
        assert read == symbol, "the frame the plugin is given is not what the camera sees"
        assert [args for name, args in calls if name == "link"] == [{"offer": LINK}]
        assert page.evaluate("window.__stream.getTracks().every((t) => t.readyState === 'ended')"), "the camera was left on"
        assert not errors


def test_this_phones_node_turns_off_from_pool_and_on_again_with_nothing_answering(tmp_path, browser_owner):
    with phone(tmp_path, browser_owner) as (page, errors):
        page.goto("http://tauri.localhost/#pool")
        switch = page.get_by_role("region", name="This phone as a node", exact=True)
        switch.get_by_role("button", name="Turn off", exact=True).click()
        switch.get_by_text("Off. Nothing of Poolhouse runs", exact=False).wait_for()
        # The computer's screens have nobody to answer them; what only this phone does is still there.
        page.get_by_role("heading", name="Models on this phone", exact=True).wait_for()
        page.get_by_role("heading", name="Link a computer", exact=True).wait_for()
        switch.get_by_role("button", name="Turn on", exact=True).click()
        switch.get_by_role("button", name="Turn off", exact=True).wait_for()
        page.get_by_role("heading", name="Your pools", exact=True).wait_for()
        assert page.evaluate("sessionStorage.getItem('node')") == "on"
        assert not [error for error in errors if "node is off" not in error]  # the screens' own start fails while it is off


def test_a_code_the_camera_holds_still_is_looked_for_at_another_size_each_try(tmp_path, browser_owner):
    with phone(tmp_path, browser_owner) as (page, errors):
        page.goto("http://tauri.localhost/#pool")
        scan = page.get_by_role("button", name="Scan the code", exact=True)
        scan.wait_for()
        page.evaluate(CAMERA, [LINK, MODULE, WIDTH, HEIGHT])
        page.evaluate("window.__misses = 3")   # canned: three frames in which the plugin finds nothing
        scan.click()
        page.wait_for_function("() => window.__calls.some(([name]) => name === 'link')")
        widths = [args["width"] for name, args in page.evaluate("window.__calls") if name == "read_code"]
        assert widths == [1024, 870, 717, 1024], "a still picture that fails at one size fails at it for ever"
        assert not errors
