"""The person's UI daemon in front of a real node: its Tasks route, and the person's session on the board."""

from __future__ import annotations

import email.message
import io
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from launch_support import signed

from poolhouse import node_launch
from poolhouse.board import person, place, session as board_session
from poolhouse.fleet import extension_routes
from poolhouse.fleet.board_routes import BoardRoutes
from poolhouse.fleet.routes import Base
from poolhouse.fleet.session import Sessions
from poolhouse.workspace import job_routes
from tests.kit.daemon import Serving

PROJECT = "a" * 32
OTHER = "b" * 32


def install_tasks_extension(monkeypatch) -> None:
    """Register the ``tasks`` UI extension the way the installed package does, for a page that asks for a project's tasks."""
    entry = SimpleNamespace(name="jobs", load=lambda: job_routes.route)
    monkeypatch.setattr(extension_routes, "entry_points", lambda **kw: [entry])


@pytest.fixture
def tasks_ui(workspace_node, monkeypatch, tmp_path):
    """A signed-in daemon serving ``/ui/jobs`` for the node's board, and the node: ``(server, node)``."""
    monkeypatch.setattr(node_launch, "default_state", lambda: workspace_node.state)
    install_tasks_extension(monkeypatch)
    server = signed(Serving(tmp_path))
    try:
        yield server, workspace_node
    finally:
        server.close()


def person_session(node):
    """The person's session on the node's board, as the daemon holds it."""
    return person.session(Path.cwd(), node.client)


class Page(BoardRoutes, Base):
    """One request to the project routes of the UI, answered into ``handler``."""

    def send(self, status, payload, extra=None):
        self.handler.send_response(status)
        self.handler.wfile.write(json.dumps(payload).encode())


def member_on(node, root, name):
    """A session of its own on the board of the project at ``root``, as an agent would register: its typed session."""
    board = place.resolve(node.client, Path(root))
    made = board_session.register(node.client, board, board_session.Native("claude-sonnet-5-5", "claude-code", name))
    return board_session.Session(node.client, board, made.token, made.name)


def _repo(where: Path) -> Path:
    where.mkdir()
    subprocess.run(["git", "init", "-q", str(where)], check=True)
    return where


@pytest.fixture
def project_tasks(workspace_node, monkeypatch, tmp_path):
    """A signed-in person, two projects (two git checkouts the node holds, so two boards) and ``call(path, project=,
    method=, body=)`` to the project task route; ``(call, node, projects)``."""
    monkeypatch.setattr(node_launch, "default_state", lambda: workspace_node.state)
    monkeypatch.delenv("POOLHOUSE_BOARD")
    projects = {ident: SimpleNamespace(name=name, root=str(_repo(tmp_path / name)))
                for ident, name in ((PROJECT, "experiment"), (OTHER, "other"))}
    for project in projects.values():   # a launch registers its project with the node; looking one up never does
        place.add(workspace_node.client, Path(project.root))
    registry = SimpleNamespace(machine="local", get=lambda ident: projects[ident])
    sessions = Sessions()
    session = sessions.open("fixture-person", "launch-ticket")
    cookie_value = f"poolhouse_ui={session.sid}"
    ui = SimpleNamespace(sessions=sessions, projects=registry, record=lambda *a, **k: None,
                         authed=lambda cookie: cookie == cookie_value,
                         credentialed=lambda cookie: cookie == cookie_value and session.credentialed,
                         host_ok=lambda host: host == "127.0.0.1:8770")

    def call(suffix="jobs", *, project=PROJECT, method="GET", body=None, **options):
        raw = options.get("raw", json.dumps(body).encode() if body is not None else b"")
        sent = {"Host": "127.0.0.1:8770", "Cookie": options.get("cookie", cookie_value),
                "Origin": options.get("origin", "http://127.0.0.1:8770"), "Content-Type": "application/json",
                "Content-Length": str(len(raw)), **options.get("headers", {})}
        headers = email.message.Message()   # what `http.server` hands a handler: a message, not a dict
        for name, value in sent.items():
            headers[name] = value
        codes = []
        handler = SimpleNamespace(path=options.get("path", f"/ui/projects/{project}/{suffix}"), command=method,
                                  client_address=(options.get("ip", "127.0.0.1"), 1000), headers=headers,
                                  rfile=io.BytesIO(raw), wfile=io.BytesIO(),
                                  server=SimpleNamespace(server_address=("127.0.0.1", 8770)),
                                  send_response=codes.append, send_header=lambda *args: None,
                                  end_headers=lambda: None)
        assert Page(ui, handler).route()
        return codes[0], json.loads(handler.wfile.getvalue())

    call.ui = ui   # a test that wants the app's real project registry puts it here
    return call, workspace_node, projects
