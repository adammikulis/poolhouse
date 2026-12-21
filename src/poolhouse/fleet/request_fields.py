"""Typed JSON request fields for workspace and simulation routes."""

import json

from poolhouse.http import Malformed, read_body
from poolhouse.json_objects import unique_object


def object_body(context):
    try:
        raw = read_body(context.handler, 10_000_000)
    except Malformed as bad:
        raise ValueError("Request body must be at most 10 MB") from bad
    value = json.loads(raw or b"{}")
    if not isinstance(value, dict):
        raise ValueError("Request body must be a JSON object")
    return value


def field(request, name, kind, default=None):
    value = request.get(name, default)
    if type(value) is not kind:
        raise ValueError(f"{name} must be {kind.__name__}")
    return value


def exact_body(context, keys, *, optional=()):
    try:
        raw = read_body(context.handler, 64 * 1024)
    except Malformed as bad:
        raise ValueError('Invalid selection request size') from bad
    body = json.loads(raw or b'{}', object_pairs_hook=unique_object)
    if (not isinstance(body, dict) or not set(keys) <= set(body)
            or set(body) - set(keys) - set(optional)):
        raise ValueError('Invalid selection fields')
    return body
