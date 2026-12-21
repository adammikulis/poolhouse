"""tests/test_fleet_request_fields.py — tests how a fleet route reads its JSON body.

Every test builds the real shape the module reads: a handler with real `.headers` (an `email.message.Message`, as
`http.server` makes) and a `.rfile`, from `types.SimpleNamespace` and `io.BytesIO`.
"""

import email.message
import io
import json
import types

import pytest

from poolhouse.fleet.request_fields import exact_body, field, object_body

BIG_BODY = 10_000_000
BIG_SELECTION = 64 * 1024


def context_with(body: bytes, length=None, *, declared=True):
    """A context whose Content-Length is the body's length unless the test says otherwise (or says it gives none)."""
    headers = email.message.Message()
    if declared:
        headers["Content-Length"] = str(len(body) if length is None else length)
    return types.SimpleNamespace(
        header=lambda name, default: headers.get(name, default),
        handler=types.SimpleNamespace(headers=headers, rfile=io.BytesIO(body)),
    )


def read_all(context):
    """Everything the handler's rfile still holds: proves what was read from it."""
    return context.handler.rfile.read()


def test_object_body_returns_the_parsed_object():
    context = context_with(b'{"a": 1, "b": [2]}')
    assert object_body(context) == {"a": 1, "b": [2]}


def test_object_body_of_empty_body_is_an_empty_object():
    assert object_body(context_with(b"")) == {}


def test_object_body_refuses_a_length_above_10_000_000():
    context = context_with(b"{}", length=BIG_BODY + 1)
    with pytest.raises(ValueError, match="at most 10 MB"):
        object_body(context)
    assert read_all(context) == b"{}", "the refusal happens before anything is read"


def test_object_body_refuses_a_negative_length():
    context = context_with(b"{}", length=-1)
    with pytest.raises(ValueError, match="at most 10 MB"):
        object_body(context)
    assert read_all(context) == b"{}", "the refusal happens before anything is read"


def test_object_body_of_exactly_10_000_000_bytes_is_read():
    body = b'{"k": "' + b"x" * (BIG_BODY - 9) + b'"}'
    assert len(body) == BIG_BODY
    value = object_body(context_with(body))
    assert len(value["k"]) == BIG_BODY - 9


def test_object_body_refuses_a_json_list():
    with pytest.raises(ValueError, match="must be a JSON object"):
        object_body(context_with(b"[1, 2]"))


def test_object_body_refuses_a_json_number():
    with pytest.raises(ValueError, match="must be a JSON object"):
        object_body(context_with(b"42"))


def test_object_body_refuses_a_json_string():
    with pytest.raises(ValueError, match="must be a JSON object"):
        object_body(context_with(b'"hello"'))


def test_object_body_of_body_that_is_not_json_raises_json_decode_error():
    with pytest.raises(json.JSONDecodeError):
        object_body(context_with(b"{nope"))


def test_object_body_reads_only_Content_Length_bytes_from_the_rfile():
    context = context_with(b'{"a": 1}', length=8)
    assert object_body(context) == {"a": 1}
    assert read_all(context) == b"", "exactly Content-Length bytes were taken from the rfile"


def test_object_body_refuses_a_body_that_ends_before_its_declared_length():
    with pytest.raises(ValueError, match="at most 10 MB"):
        object_body(context_with(b'{"a": 1}', length=12))


def test_field_of_the_right_type_returns_the_value():
    assert field({"n": 5}, "n", int) == 5
    assert field({"s": "hi"}, "s", str) == "hi"


def test_field_of_a_missing_key_returns_the_default():
    assert field({}, "name", str, "anon") == "anon"


def test_field_of_a_missing_key_raises_when_the_default_does_not_fit_the_kind():
    with pytest.raises(ValueError, match="name must be str"):
        field({}, "name", str, 7)


def test_field_of_a_missing_key_raises_when_there_is_no_default_and_the_kind_is_not_NoneType():
    with pytest.raises(ValueError, match="name must be str"):
        field({}, "name", str)


def test_field_of_a_missing_key_returns_None_when_the_kind_is_NoneType():
    assert field({}, "name", type(None)) is None


def test_field_refuses_True_for_int():
    with pytest.raises(ValueError, match="n must be int"):
        field({"n": True}, "n", int)


def test_field_refuses_1_for_bool():
    with pytest.raises(ValueError, match="n must be bool"):
        field({"n": 1}, "n", bool)


def test_exact_body_of_exactly_the_keys():
    assert exact_body(context_with(b'{"a": 1, "b": 2}'), ["a", "b"]) == {"a": 1, "b": 2}


def test_exact_body_of_an_empty_body_and_no_keys():
    assert exact_body(context_with(b""), []) == {}


def test_exact_body_with_the_optional_key_present():
    body = json.dumps({"a": 1, "opt": [1, 2]}).encode()
    assert exact_body(context_with(body), ["a"], optional=["opt"]) == {"a": 1, "opt": [1, 2]}


def test_exact_body_with_the_optional_key_absent():
    assert exact_body(context_with(b'{"a": 1}'), ["a"], optional=["opt"]) == {"a": 1}


def test_exact_body_refuses_a_missing_key():
    with pytest.raises(ValueError, match="Invalid selection fields"):
        exact_body(context_with(b'{"a": 1}'), ["a", "b"])


def test_exact_body_refuses_an_extra_key():
    with pytest.raises(ValueError, match="Invalid selection fields"):
        exact_body(context_with(b'{"a": 1, "c": 3}'), ["a", "b"])


def test_exact_body_refuses_a_body_that_is_not_an_object():
    with pytest.raises(ValueError, match="Invalid selection fields"):
        exact_body(context_with(b"[1, 2]"), ["a"])


def test_exact_body_refuses_a_length_above_65_536():
    context = context_with(b"{}", length=BIG_SELECTION + 1)
    with pytest.raises(ValueError, match="Invalid selection request size"):
        exact_body(context, ["a"])
    assert read_all(context) == b"{}", "the refusal happens before anything is read"


def test_exact_body_refuses_a_negative_length():
    context = context_with(b"{}", length=-1)
    with pytest.raises(ValueError, match="Invalid selection request size"):
        exact_body(context, ["a"])
    assert read_all(context) == b"{}", "the refusal happens before anything is read"


def test_exact_body_of_exactly_65_536_bytes_is_read():
    body = json.dumps({"a": "x" * (BIG_SELECTION - 9)}).encode()
    assert len(body) == BIG_SELECTION
    assert len(exact_body(context_with(body), ["a"])["a"]) == BIG_SELECTION - 9


def test_exact_body_refuses_a_key_given_twice():
    with pytest.raises(ValueError, match="duplicate JSON object field"):
        exact_body(context_with(b'{"a": 1, "a": 2}'), ["a"])


def test_exact_body_of_a_header_that_gives_no_Content_Length_reads_the_empty_object():
    assert exact_body(context_with(b"", declared=False), []) == {}


def test_exact_body_of_a_Content_Length_header_that_is_not_a_number_raises_value_error():
    context = context_with(b"", length="0x")
    with pytest.raises(ValueError):
        exact_body(context, [])


def test_object_body_of_a_missing_Content_Length_header_reads_the_empty_object():
    assert object_body(context_with(b"", declared=False)) == {}
