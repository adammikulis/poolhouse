"""The person's Jobs page: the board's jobs read and written through the person's session on the node."""

import json
from pathlib import Path

from poolhouse.board import client, person
from poolhouse.board.jobs import Jobs
from poolhouse.fleet.request_fields import object_body
from poolhouse.fleet.same_page import checked
from poolhouse.workspace import job_outcomes


def _create(jobs, body, project):
    spec = body.get('spec')
    if not isinstance(spec, dict):
        raise ValueError('a task specification is required')
    scope = spec.get('project', {})
    if project is not None:
        if not isinstance(scope, dict) or scope.get('key', project['key']) != project['key']:
            raise client.Denied('denied', 'the task belongs to another project')
        spec = {key: value for key, value in spec.items() if key != 'project'}
    made = jobs.submit({'origin': 'own', **spec})
    return {**made, 'project': project} if project is not None else made


def _post(session, body, project):
    jobs = Jobs(session)
    action = body.get('action', 'create')
    if action == 'create' and set(body) <= {'action', 'spec'}:
        return _create(jobs, body, project)
    if action == 'review' and set(body) == {'action', 'id', 'decision'}:
        return job_outcomes.session_review(session, body['id'], body['decision'])
    if action == 'credit' and set(body) == {'action', 'id'}:
        return {'credit': job_outcomes.session_credit(session, body['id'])}
    if action in ('resume', 'recover') and set(body) == {'action', 'id', 'reason'}:
        return getattr(jobs, action)(body['id'], body['reason'])
    raise ValueError('jobs accept create, independent review, resume or recovery requests')


def route(request, *, prefix="/ui/jobs", project=None, app=None) -> bool:
    """Answer one request of the Jobs page for the board of the app's folder ``app`` (`fleet.projects.AppFolder`; the
    working directory's project when none); it registers no project (`person.app_project`)."""
    if request.path != prefix:
        return False
    if request.method not in ('GET', 'POST'):
        request.send(405, {'error': 'jobs support GET and POST'})
        return True
    headers = {key.lower(): value for key, value in request.handler.headers.items()}
    refused = checked(request.method, headers, request.handler.server.server_address[1], writes=True)
    if refused:
        request.send(refused[0], json.loads(refused[2]))
        return True
    try:
        session = person.app_project(app.root, app.tree, app.joinable) if app else person.session(Path.cwd())
        if request.method == 'GET':
            ident = request.asked('id', '')
            result = Jobs(session).get(ident) if ident else Jobs(session).list()
        else:
            result = _post(session, object_body(request), project)
        request.send(200, result)
    except person.Unjoined:
        request.send(403, {'error': person.UNJOINED, 'person_setup_required': True})
    except client.Denied as error:
        request.send(403, {'error': str(error)})
    except (ValueError, UnicodeError, client.Invalid) as error:
        request.send(400, {'error': str(error)})
    except (OSError, RuntimeError, client.NodeError):
        request.send(503, {'error': 'task coordination is unavailable'})
    return True
