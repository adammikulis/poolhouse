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

CODE = "poolhouse-test:" + "a" * 43 + "?at=10.0.2.2%3A54321&name=Sample%20computer"
MODULE, WIDTH, HEIGHT = 12, 1280, 960
#: CANNED: the phone's plugin, which no browser has. It records what the page asks and answers as the plugin would; `read_code`
#: answers with the code when the frame it was given holds dark pixels, and the test reads the frame itself.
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
  if (name === "models") return {room: "canned", models: ["Canned model A", "Canned model B"].map((title) =>
    ({id: title, title, about: "Canned.", bytes: 2.6e9, verdict: "canned", stored: 0, downloadable: true, installed: false, chosen: false}))};
  if (name === "read_code" && window.__misses-- > 0) return {};
  if (name === "read_code") return atob(args.data).split("").some((c) => c.charCodeAt(0) < 64) ? {text: window.__code} : {};
  return {};
}}};
"""
#: The camera: a canvas with the page's own QR symbol of a code, redrawn so the stream keeps giving frames.
CAMERA = """([code, module, width, height]) => {
  window.__code = code;
  const symbol = window.fleetModel.qrSymbol(code), canvas = document.createElement("canvas");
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


def test_the_phone_opens_on_chat(tmp_path, browser_owner):
    with phone(tmp_path, browser_owner) as (page, errors):
        page.goto("http://tauri.localhost/")
        page.wait_for_function("() => window.fleetModel?.route === 'chat'")
        assert not errors


def test_the_phones_models_are_on_screen_when_models_opens_from_a_scrolled_page(tmp_path, browser_owner):
    with phone(tmp_path, browser_owner) as (page, errors):
        page.goto("http://tauri.localhost/#pool")
        page.get_by_role("heading", name="Your pools", exact=True).wait_for()
        page.evaluate("window.scrollTo(0, document.documentElement.scrollHeight)")
        assert page.evaluate("window.scrollY") > 0, "the page before Models has nothing to scroll"
        page.get_by_role("navigation", name="Workspace pages").get_by_role("link", name="Models", exact=True).click()
        page.get_by_text("Canned model B", exact=True).wait_for()
        expected = page.get_by_role("heading", name="Models on this phone", exact=True)
        page.wait_for_timeout(1000)  # the computer's own view below goes on drawing after the phone's part
        assert expected.bounding_box()["y"] >= 0, "the phone's models are above the screen"
        assert not errors


def test_this_phones_node_turns_off_from_pool_and_on_again_with_nothing_answering(tmp_path, browser_owner):
    with phone(tmp_path, browser_owner) as (page, errors):
        page.goto("http://tauri.localhost/#pool")
        switch = page.get_by_role("region", name="This phone as a node", exact=True)
        switch.get_by_role("button", name="Turn off", exact=True).click()
        switch.get_by_text("Off. Nothing of Poolhouse runs", exact=False).wait_for()
        # The computer's screens have nobody to answer them; what only this phone does is still there.
        page.get_by_role("heading", name="Models on this phone", exact=True).wait_for()
        switch.get_by_role("button", name="Turn on", exact=True).click()
        switch.get_by_role("button", name="Turn off", exact=True).wait_for()
        page.get_by_role("heading", name="Your pools", exact=True).wait_for()
        assert page.evaluate("sessionStorage.getItem('node')") == "on"
        assert not [error for error in errors if "node is off" not in error]  # the screens' own start fails while it is off


#: One scanner's loop as the components write it, over the camera above, until the detector reads a code.
SCAN = """async () => {
  const video = document.createElement("video");
  video.muted = true;
  video.srcObject = await navigator.mediaDevices.getUserMedia({video: true});
  await video.play();
  const detector = new window.BarcodeDetector();
  for (;;) {
    const found = await detector.detect(video);
    if (found.length) return found[0].rawValue;
    await new Promise((resolve) => setTimeout(resolve, 100));
  }
}"""


def test_a_scanner_on_the_phone_reads_the_camera_with_the_plugin_at_another_size_each_try(tmp_path, browser_owner):
    with phone(tmp_path, browser_owner) as (page, errors):
        page.goto("http://tauri.localhost/#pool")
        page.get_by_role("heading", name="Your pools", exact=True).wait_for()
        symbol = page.evaluate(CAMERA, [CODE, MODULE, WIDTH, HEIGHT])
        page.evaluate("window.__misses = 3")   # canned: three frames in which the plugin finds nothing
        assert page.evaluate(SCAN) == CODE
        frames = [args for name, args in page.evaluate("window.__calls") if name == "read_code"]
        assert [args["width"] for args in frames] == [1024, 870, 717, 1024], "a still picture that fails at one size fails at it for ever"
        frame = frames[0]
        grey = base64.b64decode(frame["data"])
        assert (frame["width"], frame["height"]) == (1024, 768)  # the camera's 1280 x 960, at most 1024 across
        assert len(grey) == 1024 * 768
        scale = 1024 / WIDTH
        left, top = (WIDTH - len(symbol) * MODULE) / 2, (HEIGHT - len(symbol) * MODULE) / 2
        read = [[grey[int((top + (y + 0.5) * MODULE) * scale) * 1024 + int((left + (x + 0.5) * MODULE) * scale)] < 128
                 for x in range(len(symbol))] for y in range(len(symbol))]
        assert read == symbol, "the frame the plugin is given is not what the camera sees"
        assert not errors


def test_a_computers_answer_cannot_name_another_computer_to_sign_for(tmp_path, browser_owner):
    """CANNED: two computers' answers, as a hostile member could write one: its reply names another computer as the device."""
    asked, other = "a" * 64, "b" * 64
    posted = []

    def computers(route) -> None:
        if route.request.method == "GET":
            body = {"devices": [{"device": asked, "name": "Sample computer"}]}
        else:
            posted.append((urlsplit(route.request.url).path, route.request.post_data_json["op"]))
            body = {"device": other, "waitable": ["file_delete"], "actions": [], "approver": None, "approvals": []}
        route.fulfill(status=200, content_type="application/json", body=json.dumps(body))

    with phone(tmp_path, browser_owner) as (page, errors):
        page.route("http://tauri.localhost/ui/agent-devices**", computers)
        page.goto("http://tauri.localhost/#pool")
        approvals = page.get_by_role("region", name="Approvals", exact=True)
        approvals.get_by_text("Delete a shared file").click()
        approvals.get_by_role("button", name="Save what waits", exact=True).click()
        page.wait_for_function("() => window.__calls.some(([name]) => name === 'sign_choices')")
        signed = next(args for name, args in page.evaluate("window.__calls") if name == "sign_choices")
        assert signed["node"] == asked, "the phone would sign another computer's choices"
        page.wait_for_timeout(500)
        assert {path for path, _ in posted} == {f"/ui/agent-devices/{asked}"}, "the choices went to another computer"
        assert not errors
