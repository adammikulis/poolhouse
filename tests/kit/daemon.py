"""A real daemon on a real loopback socket, for the tests that drive the web interface or the routes behind it.

`Serving` starts one (a job runner, the interface, a TLS listener and a simulated remote-client listener) under a test's own temporary
folder; the `serving` and `serving_factory` fixtures in `tests/conftest.py` start and close it for a test.
"""

from __future__ import annotations

import contextlib
import http.client
import json
import threading

import pytest
from launch_support import arm, board_requests_over, disarm, short_board_waits

from poolhouse.api import pool as pool_actions
from poolhouse.fleet import tls
from poolhouse.fleet.api import Daemon, make_handler
from poolhouse.fleet.daemon import load_or_create_token
from poolhouse.fleet.framing import LimitedServer
from poolhouse.fleet.jobs import JobRunner
from poolhouse.fleet.onboard.routes import unverified_context
from poolhouse.fleet.remote import Member
from poolhouse.fleet.ui import UI
from poolhouse.http import Server
from tests.kit.ports import free_port
from tests.remote_client_support import REMOTE_ADDRESS, RemoteClientServer


def _maybe_json(raw: bytes) -> dict:
    """Routes under /ui serve both JSON and a web page; the page is not a failure."""
    try:
        return json.loads(raw or b"{}")
    except ValueError:
        return {"raw": raw.decode(errors="replace")}





@pytest.fixture(autouse=True)
def no_release_lookup(monkeypatch):
    """The settings view asks the daemon for the newest release; a test does not ask GitHub."""
    from poolhouse.fleet import releases

    def offline(*args, **kwargs):
        raise releases.UpdateError("no network in tests")

    monkeypatch.setattr(releases, "check", offline)


@contextlib.contextmanager
def member_daemon(runner, files, token, *args, **options):
    """A `Daemon` on a loopback port over ``runner``, and a `Member` client of it; the runner and the server are shut down at the end."""
    port = free_port()
    httpd = Server(("127.0.0.1", port), make_handler(Daemon(runner, files, token, *args, **options)))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        yield Member(f"http://127.0.0.1:{port}", token)
    finally:
        runner.shutdown()
        httpd.shutdown()
        httpd.server_close()


class Serving:
    """A daemon with local and simulated-remote loopback listeners."""

    def __init__(self, tmp_path, name="studio", setup_token="", schedule=None, secure=True,  # noqa: PLR0913 - one daemon's options
                 pool=None, service_identity=None):
        self.schedule = schedule
        self.secure = secure
        root = tmp_path / "traind"
        self.files = root / "files"
        self.files.mkdir(parents=True)
        token = load_or_create_token(root)
        self.runner = JobRunner(root, self.files)
        self.port = free_port()
        # its own port: the default is the installed daemon's, which a page here would otherwise ask
        self.ui = UI(name=name, setup_token=setup_token, gated=False, pool=pool, member_port=self.port)
        self.ui.runner = self.runner
        self.ui.pool_actions = pool_actions  # what `poolhouse-traind` hands the daemon
        self.ui.settings = self.initial_settings()
        self.ui.settings_path = tmp_path / "settings.json"
        self.ui.settings.save(self.ui.settings_path)
        self.ui.report = lambda: {"cpus": 8, "accelerator": False}
        self.rows = arm(self)
        self.closed = False
        short_board_waits()
        identity = tls.identity(tmp_path / "tls", name) if secure else None
        context = tls.server_context(identity) if identity else None
        self.httpd = LimitedServer(
            ("127.0.0.1", self.port), tls=context,
            handler=make_handler(Daemon(self.runner, self.files, token, name, ui=self.ui, members=pool, service_identity=service_identity,
                         schedule=schedule, ui_from_lan=True,
                         schedule_path=(root / "availability.json") if schedule else None)))
        self.lan_httpd = None
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    @staticmethod
    def initial_settings():
        """Ordinary UI journeys start from an installation whose notice was acknowledged."""
        from poolhouse.fleet.settings import Settings
        return Settings()

    def ticket_session(self, **options):
        """Sign in the way the Poolhouse window does: spend a launch ticket this daemon minted."""
        ticket, _ = self.ui.sessions.mint_ticket("launch-secret")
        return self.call("/ui/session", method="POST", body={"ticket": ticket}, **options)

    def call(self, path, *, method="GET", body=None, **options):
        host = options.pop("host", "127.0.0.1")
        headers = options.pop("headers", None)
        ui_header = options.pop("ui_header", True)
        cookie = options.pop("cookie", "")
        if options:
            raise TypeError(f"Unknown request options: {', '.join(options)}")
        if host != "127.0.0.1" and self.lan_httpd is None:
            if self.httpd.tls is None:
                LimitedServer((REMOTE_ADDRESS, 0), self.httpd.RequestHandlerClass)
            self.lan_httpd = RemoteClientServer(self.httpd.RequestHandlerClass, tls=self.httpd.tls)
            threading.Thread(target=self.lan_httpd.serve_forever, daemon=True).start()
        data = json.dumps(body).encode() if body is not None else None
        sent = {"Content-Type": "application/json"}
        if ui_header:
            sent["X-Poolhouse-UI"] = "1"
        if cookie:
            sent["Cookie"] = cookie
        sent.update(headers or {})
        port = self.port if host == "127.0.0.1" else self.lan_httpd.server_port
        sent.setdefault("Host", f"{host}:{port}")
        conn = (http.client.HTTPConnection("127.0.0.1", port, timeout=10)
                if host == "127.0.0.1" or not self.secure
                else http.client.HTTPSConnection("127.0.0.1", port, timeout=10, context=unverified_context()))
        try:
            conn.request(method, path, body=data, headers=sent)
            r = conn.getresponse()
            return r.status, _maybe_json(r.read()), dict(r.getheaders())
        finally:
            conn.close()

    def close(self):
        if self.closed:
            return
        self.closed = True
        disarm(self)
        self.runner.shutdown()
        self.httpd.shutdown()
        self.httpd.server_close()
        if self.lan_httpd:
            self.lan_httpd.shutdown()
            self.lan_httpd.server_close()
        board_requests_over()
