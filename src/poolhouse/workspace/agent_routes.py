"""Maintained local-agent controls behind Fleet authentication, answered from the person's session on the node."""

from pathlib import Path

from poolhouse.board import person
from poolhouse.http import Malformed, read_body, write
from poolhouse.workspace import limits, localroute
from poolhouse.workspace.boardroute import Request


def route(request, *, root=None) -> bool:
    if not request.path.startswith('/ui/agents/'):
        return False
    if request.method not in ('GET', 'POST'):
        request.send(405, {'error': 'agent controls support GET and POST'})
        return True
    headers = {key.lower(): value for key, value in request.handler.headers.items()}
    raw = b''
    if request.method == 'POST':
        try:
            raw = read_body(request.handler, localroute.BODY_MAX)
        except Malformed as bad:
            request.send(bad.status, {'error': bad.message})
            return True
    call = Request(request.method, request.handler.path.replace('/ui/agents/', '/agents/', 1),
                   headers, request.handler.server.server_address[1], True)
    write(request.handler, localroute.respond(limits.root(), lambda: person.session(Path(root) if root else Path.cwd()), call, raw))
    return True
