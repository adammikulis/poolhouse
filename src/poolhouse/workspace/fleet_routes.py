"""The person's Board behind the Fleet UI authorization guard, answered from the person's session on the node."""

import json
from pathlib import Path

from poolhouse.board import client, person
from poolhouse.fleet.same_page import checked
from poolhouse.http import Malformed, read_body, write
from poolhouse.workspace import boardroute


def _connect(request, session, audit):
    """The person joining: their session on the project's board, which takes an app project the node does not hold yet.
    It is the only thing a page can ask for here."""
    if request.method != 'POST':
        request.send(405, {'error': 'joining requires POST'})
        return
    try:
        body = json.loads(read_body(request.handler, 1024))
    except Malformed as bad:
        raise ValueError(f'joining requires a bounded JSON object: {bad.message}') from bad
    if not isinstance(body, dict) or body:
        raise ValueError('joining accepts an empty JSON object')
    name = session(join=True).name
    if audit:
        audit(name)
    request.send(200, {'connected': True, 'name': name})


def route(request, *, app=None, prefix="/ui/board/", audit=None) -> bool:
    """Answer one request of the Board page for the board of the app's folder ``app`` (`fleet.projects.AppFolder`; the
    working directory's project when none); only ``connect`` registers such a project, and ``audit(name)`` is told when the
    person's session is registered."""
    if not request.path.startswith(prefix):
        return False

    def theirs(join=False):
        if app is None:
            return person.session(Path.cwd())
        return person.app_project(app.root, app.tree, app.joinable, join=join)

    headers = {key.lower(): value for key, value in request.handler.headers.items()}
    if request.path == prefix + "connect":
        refused = checked(request.method, headers, request.handler.server.server_address[1], writes=True)
        if refused:
            request.send(403, {'error': 'the person request must come from this page'})
            return True
        try:
            _connect(request, theirs, audit)
        except (ValueError, UnicodeError) as error:
            request.send(400, {'error': str(error)})
        except client.Denied as error:
            request.send(403, {'error': str(error)})
        except (client.NodeError, OSError) as error:
            request.send(503, {'error': str(error)})
        return True
    raw = b""
    if request.method == "POST":
        try:
            raw = read_body(request.handler, boardroute.POST_MAX)
        except Malformed as bad:
            request.send(bad.status, {"error": bad.message})
            return True
    call = boardroute.Request(
        request.method, request.handler.path.replace(prefix, "/board/", 1),
        headers, request.handler.server.server_address[1], True, raw)
    write(request.handler, boardroute.respond(theirs, call))
    return True
