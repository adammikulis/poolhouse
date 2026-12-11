"""Tests for src/poolhouse/fleet/request_fields.py."""

from __future__ import annotations

import io
import json
import types
from typing import Any

import pytest

from poolhouse.fleet.request_fields import exact_body, field, object_body


def context_with(body: bytes, length=None) -> Any:
    """Build a context object with .header() and .handler.rfile for testing."""
    if length is None:
        length = len(body)
    rfile = io.BytesIO(body)
    return types.SimpleNamespace(
        header=lambda name, default=None: str(length) if name == "Content-Length" else default,
        handler=types.SimpleNamespace(rfile=rfile),
    )


def test_object_body_returns_json_object_when_body_is_valid():
    """object_body returns the parsed JSON object when the body is valid JSON."""
    body = b'{"key": "value", "number": 42}'
    ctx = context_with(body)
    result = object_body(ctx)
    assert result == {"key": "value", "number": 42}


def test_object_body_returns_empty_dict_when_body_is_empty():
    """object_body returns an empty dict when the body is empty."""
    ctx = context_with(b"")
    result = object_body(ctx)
    assert result == {}


def test_object_body_raises_when_length_exceeds_limit():
    """object_body raises ValueError when Content-Length exceeds 10,000,000."""
    ctx = context_with(b'{"key": "value"}', length=10_000_001)
    with pytest.raises(ValueError, match="Request body must be at most 10 MB"):
        object_body(ctx)


def test_object_body_raises_when_length_is_negative():
    """object_body raises ValueError when Content-Length is negative."""
    ctx = context_with(b'{"key": "value"}', length=-1)
    with pytest.raises(ValueError, match="Request body must be at most 10 MB"):
        object_body(ctx)


def test_object_body_raises_when_body_is_list():
    """object_body raises ValueError when the body is a JSON array (list)."""
    body = b'[1, 2, 3]'
    ctx = context_with(body)
    with pytest.raises(ValueError, match="Request body must be a JSON object"):
        object_body(ctx)


def test_object_body_raises_when_body_is_number():
    """object_body raises ValueError when the body is a JSON number."""
    body = b'42'
    ctx = context_with(body)
    with pytest.raises(ValueError, match="Request body must be a JSON object"):
        object_body(ctx)


def test_object_body_raises_when_body_is_string():
    """object_body raises ValueError when the body is a JSON string."""
    body = b'"hello"'
    ctx = context_with(body)
    with pytest.raises(ValueError, match="Request body must be a JSON object"):
        object_body(ctx)


def test_object_body_raises_json_decode_error_when_body_is_invalid_json():
    """object_body raises json.JSONDecodeError when the body is not valid JSON."""
    body = b'{"key": value}'
    ctx = context_with(body)
    with pytest.raises(json.JSONDecodeError):
        object_body(ctx)


def test_field_returns_value_when_type_matches():
    """field returns the value when its type matches the expected kind."""
    request = {"name": "test", "count": 42}
    result = field(request, "name", str)
    assert result == "test"
    result = field(request, "count", int)
    assert result == 42


def test_field_returns_default_when_key_is_missing_and_default_matches_type():
    """field returns the default when the key is missing and the default matches the expected type."""
    request = {"other": "value"}
    result = field(request, "missing", str, default="fallback")
    assert result == "fallback"


def test_field_raises_when_key_is_missing_and_default_is_none_but_kind_is_not_notype():
    """field raises ValueError when the key is missing, default is None, and the kind is not NoneType."""
    request = {"other": "value"}
    with pytest.raises(ValueError, match="missing must be str"):
        field(request, "missing", str, default=None)


def test_field_raises_when_value_is_bool_but_kind_is_int():
    """field raises ValueError when the value is a bool but the expected kind is int."""
    request = {"flag": True}
    with pytest.raises(ValueError, match="flag must be int"):
        field(request, "flag", int)


def test_field_raises_when_value_is_int_but_kind_is_bool():
    """field raises ValueError when the value is an int but the expected kind is bool."""
    request = {"value": 1}
    with pytest.raises(ValueError, match="value must be bool"):
        field(request, "value", bool)


def test_field_raises_when_key_is_missing_and_default_is_none_and_kind_is_notype():
    """field does not raise when the key is missing, default is None, and the kind is NoneType."""
    request = {"other": "value"}
    result = field(request, "missing", type(None), default=None)
    assert result is None


def test_exact_body_returns_body_when_keys_are_exact():
    """exact_body returns the body when it has exactly the required keys."""
    body = b'{"a": 1, "b": 2}'
    ctx = context_with(body)
    result = exact_body(ctx, ["a", "b"])
    assert result == {"a": 1, "b": 2}


def test_exact_body_returns_body_when_optional_key_is_present():
    """exact_body returns the body when an optional key is present."""
    body = b'{"a": 1, "opt": 3}'
    ctx = context_with(body)
    result = exact_body(ctx, ["a"], optional=["opt"])
    assert result == {"a": 1, "opt": 3}


def test_exact_body_returns_body_when_optional_key_is_absent():
    """exact_body returns the body when an optional key is absent."""
    body = b'{"a": 1}'
    ctx = context_with(body)
    result = exact_body(ctx, ["a"], optional=["opt"])
    assert result == {"a": 1}


def test_exact_body_raises_when_required_key_is_missing():
    """exact_body raises ValueError when a required key is missing."""
    body = b'{"a": 1}'
    ctx = context_with(body)
    with pytest.raises(ValueError, match="Invalid selection fields"):
        exact_body(ctx, ["a", "b"])


def test_exact_body_raises_when_extra_key_is_present():
    """exact_body raises ValueError when an extra key is present."""
    body = b'{"a": 1, "extra": 2}'
    ctx = context_with(body)
    with pytest.raises(ValueError, match="Invalid selection fields"):
        exact_body(ctx, ["a"])


def test_exact_body_raises_when_body_is_not_object():
    """exact_body raises ValueError when the body is not a JSON object."""
    body = b'[1, 2, 3]'
    ctx = context_with(body)
    with pytest.raises(ValueError, match="Invalid selection fields"):
        exact_body(ctx, ["a"])


def test_exact_body_raises_when_length_exceeds_limit():
    """exact_body raises ValueError when Content-Length exceeds 65,536."""
    body = b'{"a": 1}'
    ctx = context_with(body, length=65_537)
    with pytest.raises(ValueError, match="Invalid selection request size"):
        exact_body(ctx, ["a"])


def test_exact_body_raises_when_key_is_duplicated():
    """exact_body raises ValueError when a key is duplicated in the JSON object."""
    body = b'{"a": 1, "a": 2}'
    ctx = context_with(body)
    with pytest.raises(ValueError, match="duplicate JSON object field"):
        exact_body(ctx, ["a"])