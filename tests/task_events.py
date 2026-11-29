"""Submit task events with the run returned to the worker."""

from poolhouse.workspace import testruns


def submit(work, ident, run, value):
    testruns.submit(work, ident, run, 'submit-' + run, value)
    return work.get(ident)['proposal']


def block(work, ident, run, reason):
    return work.event({'task': ident, 'run': run, 'event_id': 'block-' + run, 'operation': 'block',
                       'payload': {'reason': reason, 'kind': 'infrastructure'}, 'evidence': {'entries': []}})
