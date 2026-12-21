"""What a test of the rendered graph page starts from: an invented graph, the page opened in Chromium, and a paced answer stream.

`tests/conftest.py` imports the fixtures, so every test file may name them.
"""

from __future__ import annotations

import hashlib
import http.server
import json
import queue
import threading
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from poolhouse.graph import page as graph_page
from poolhouse.http import Server

VENDOR = Path(__file__).resolve().parent.parent / "support" / "vendor"


# the exact URLs graph.html loads, pinned so a CDN swap fails loudly
LIBS = {
    "https://cdnjs.cloudflare.com/ajax/libs/d3/7.9.0/d3.min.js": (
        "d3.min.js",
        "f2094bbf6141b359722c4fe454eb6c4b0f0e42cc10cc7af921fc158fceb86539"),
    "https://cdnjs.cloudflare.com/ajax/libs/topojson/3.0.2/topojson.min.js": (
        "topojson.min.js",
        "b47a003c6a0d761211dbc60797d0d62f37917ddc228241fb38205732b1d78683"),
    "https://cdn.jsdelivr.net/npm/3d-force-graph@1.80.0/dist/3d-force-graph.min.js": (
        "3d-force-graph.min.js",
        "d96e738edcca580edd524730c1c6b05ed2efce028c23ca95db1bf43033a72e42"),
}


EMPTY_WORLD = {"type": "Topology",
               "objects": {"land": {"type": "GeometryCollection", "geometries": []}},
               "arcs": []}


def sample_graph():
    """Four nodes, two edges, two quoted messages a day apart.

    Names from tests/known-fixtures.txt.
    """
    return {
        "nodes": [
            {"id": "person:ada", "label": "Ada Lovelace", "kind": "person", "mentions": 3,
             "attrs": {"member": True}, "messages": ["m1"]},
            {"id": "person:grace", "label": "Grace Hopper", "kind": "person", "mentions": 2,
             "attrs": {"member": True}, "messages": ["m2"]},
            {"id": "org:quenlow", "label": "Quenlow Robotics", "kind": "org", "mentions": 1,
             "attrs": {}, "messages": ["m2"]},
            {"id": "topic:iron", "label": "iron", "kind": "topic", "mentions": 2,
             "attrs": {}, "messages": ["m1"]},
        ],
        "edges": [
            {"source": "person:ada", "target": "topic:iron", "rel": "works_on",
             "weight": 2, "messages": ["m1"]},
            {"source": "person:grace", "target": "org:quenlow", "rel": "works_at",
             "weight": 1, "messages": ["m2"]},
        ],
        # "environment" holds "iron" mid-word; only the standalone "iron" is a link
        "messages": {"m1": {"text": "We talked about iron all day; the environment came up too.",
                            "ts": "1700000000", "channel": "#general", "sender": "Ada Lovelace"},
                     "m2": {"text": "I started at Quenlow Robotics this week.",
                            "ts": "1700086400", "channel": "#general", "sender": "Grace Hopper"}},
        "stats": {"messages": 2},
        "meta": {},
    }


def document(graph, *, served=False, kinds=None):
    """The rendered page as a browser-complete document."""
    body = graph_page.render(graph, title="A graph", world=EMPTY_WORLD, kinds=kinds)
    live = "<script>window.GRAPH_LIVE = true</script>" if served else ""
    return f'<!doctype html>\n<meta charset="utf-8">\n{live}{body}'


@pytest.fixture(scope="session")
def vendored():
    """The three libraries the page loads, on disk and matching their pins."""
    files = {}
    for url, (name, digest) in LIBS.items():
        path = VENDOR / name
        if not path.exists() or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            VENDOR.mkdir(parents=True, exist_ok=True)
            try:
                with urllib.request.urlopen(url, timeout=30) as r:
                    body = r.read()
            except OSError as exc:
                pytest.skip(f"cannot fetch {name}: {exc}")
            if hashlib.sha256(body).hexdigest() != digest:
                pytest.skip(f"{name} from the CDN does not match its pinned sha256")
            path.write_bytes(body)
        files[url] = path
    return files


@pytest.fixture()
def open_page(browser, vendored):
    """Opens the page in a fresh context; returns ``(page, errors)``."""
    contexts = []

    def _open(graph=None, *, view="2d", served=False, ask_reply=None, ask_stream=None,
              stream_from=None, thread=None, review=None, kinds=None, ask_model=None,
              origin="http://graph.test/"):
        html = document(graph if graph is not None else sample_graph(), served=served,
                        kinds=kinds)
        ctx = browser.new_context(viewport={"width": 1400, "height": 900})
        contexts.append(ctx)
        ctx.add_init_script(
            f"try {{ localStorage.setItem('graph-view', '{view}') }} catch (e) {{}}")

        def route(r):
            url = r.request.url
            if url in vendored:
                r.fulfill(path=str(vendored[url]), content_type="application/javascript")
            elif url == origin:
                r.fulfill(body=html, content_type="text/html")
            elif url == origin + "ask/model" and ask_model is not None:
                r.fulfill(body=json.dumps(ask_model), content_type="application/json")
            elif url == origin + "ask" and r.request.method == "POST" \
                    and ask_reply is not None:
                r.fulfill(body=json.dumps(ask_reply), content_type="application/json")
            elif url == origin + "ask/stream" and r.request.method == "POST" \
                    and ask_stream is not None:
                r.fulfill(body=ask_stream, content_type="text/event-stream")
            elif url == origin + "ask/stream" and r.request.method == "POST" \
                    and stream_from is not None:
                # a fulfilled body lands whole; a paced stream shows the page mid-answer
                r.continue_(url=stream_from)
            elif url.startswith(origin + "thread/") and thread is not None:
                r.fulfill(body=json.dumps(thread), content_type="application/json")
            elif url == origin + "review" and review is not None:
                r.fulfill(body=json.dumps({"ok": True, "problems": []}
                                          if r.request.method == "POST" else review),
                          content_type="application/json")
            elif urlsplit(url).hostname == "fonts.googleapis.com":
                r.fulfill(body="", content_type="text/css")
            else:
                r.abort()

        ctx.route("**/*", route)
        page = ctx.new_page()
        page.set_default_timeout(10_000)
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("console", lambda m: errors.append(m.text)
                if m.type == "error" and "Failed to load resource" not in m.text else None)
        page.goto(origin, timeout=60_000)
        return page, errors

    yield _open
    for ctx in contexts:
        ctx.close()


def settle(page):
    page.wait_for_selector(".graph-wrap:not(.settling)")


def box_at_rest(page, js, arg, tries=60, ms=250):
    """The box ``js`` reads, once two reads running put it on the same pixel.

    A layout that keeps reheating never reaches `data-layout="rest"`, and a box read before
    a click at a point is stale the moment the node moves again. The force layout's alpha
    decays without reaching zero, so the box is compared rounded: a click lands on a pixel.
    """
    def where(box):
        return None if box is None else {k: round(v) for k, v in box.items()}

    was = None
    for _ in range(tries):
        box = page.evaluate(js, arg)
        if box is not None and where(box) == was:
            return box
        was = where(box)
        page.wait_for_timeout(ms)
    raise AssertionError("the node never stopped moving")


def at_rest(page):
    """Waits until the force layout has stopped moving the nodes."""
    # `settling` comes off on a 1500ms timer while the simulation is still running, so it
    # says the labels may show, not that a node holds still under a click
    page.wait_for_selector('.graph-wrap[data-layout="rest"]', timeout=60_000)


class PacedStream:
    """A real local ``/ask/stream`` that lets one event out per ``release()``.

    The page reads the stream as it arrives, so what it shows between events is only
    visible when the events are held back; a fulfilled body arrives whole.
    """

    def __init__(self, events):
        self.gate = queue.Queue()
        frames = [f"data: {json.dumps(e)}\n\n".encode() for e in events]
        gate = self.gate

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                for chunk in frames:
                    gate.get()
                    self.wfile.write(chunk)
                    self.wfile.flush()

            def log_message(self, *args):
                pass

        self.server = Server(("127.0.0.1", 0), Handler)
        # the page must be opened on this origin: Chromium refuses a public-looking page
        # (graph.test) a fetch into loopback, so the stream and the page share one
        self.origin = f"http://127.0.0.1:{self.server.server_address[1]}/"
        self.url = self.origin + "ask/stream"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def release(self):
        self.gate.put(None)

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def ask(page, question):
    """Type ``question`` in the ask box and send it, the way a reader does."""
    page.fill("#q", question)
    page.press("#q", "Enter")


def needs_webgl(page):
    if not page.evaluate("!!document.createElement('canvas').getContext('webgl2')"):
        pytest.skip("no WebGL2 in this Chromium")
