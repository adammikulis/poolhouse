"""Tests for poolhouse.workspace.agent_filter: resolve, mentions and narrow."""

from __future__ import annotations

from typing import Any

import pytest

from poolhouse.errors import Denied
from poolhouse.workspace.agent_filter import mentions, narrow, resolve


class Inbox:
    """A small object with a rows attribute, for testing narrow()."""

    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self.rows = rows


class Plain:
    """A small object without a rows attribute, for testing narrow()."""

    def __init__(self, value: Any) -> None:
        self.value = value


def test_resolve_exact_name_wins_even_when_it_is_also_a_prefix_of_another_name():
    names = ["alpha", "alpha-beta", "alpha-gamma"]
    assert resolve(names, "alpha") == "alpha"


def test_resolve_unique_prefix_resolves_to_the_one_name_it_names():
    names = ["alpha", "beta", "gamma"]
    assert resolve(names, "gam") == "gamma"


def test_resolve_prefix_that_fits_several_names_raises_denied_naming_the_candidates_sorted_and_at_most_ten():
    names = [f"agent-{n:02d}" for n in range(15)]
    with pytest.raises(Denied) as caught:
        resolve(names, "agent-")
    message = str(caught.value)
    assert "agent-" in message and "fits several" in message
    assert "agent-00" in message and "agent-09" in message
    assert "agent-10" not in message
    assert message.index("agent-00") < message.index("agent-01")


def test_resolve_prefix_that_fits_no_name_raises_denied_saying_so():
    names = ["alpha", "beta", "gamma"]
    with pytest.raises(Denied) as caught:
        resolve(names, "xyz")
    assert str(caught.value) == "no agent is called 'xyz' or starts with it"


def test_resolve_counts_a_duplicate_name_once():
    names = ["alpha", "alpha", "beta"]
    assert resolve(names, "alp") == "alpha"
    assert resolve(names, "alpha") == "alpha"


def test_resolve_empty_text_with_several_names_is_refused_as_fitting_several():
    names = ["alpha", "beta", "gamma"]
    with pytest.raises(Denied) as caught:
        resolve(names, "")
    message = str(caught.value)
    assert "''" in message and "fits several" in message
    assert "alpha" in message and "beta" in message and "gamma" in message


def test_mentions_a_whole_string_value_matches_the_name():
    assert mentions("alpha", "alpha") is True


def test_mentions_a_string_that_only_contains_the_name_does_not_match():
    assert mentions("alpha-beta", "alpha") is False
    assert mentions("prefix-alpha", "alpha") is False


def test_mentions_finds_the_name_inside_nested_dicts_lists_and_tuples():
    record = {"owner": "beta", "items": [{"deep": "alpha"}, ("x", "alpha")], "tags": ["gamma"]}
    assert mentions(record, "alpha") is True
    assert mentions(record, "beta") is True
    assert mentions(record, "gamma") is True
    assert mentions(record, "delta") is False


def test_mentions_a_number_or_none_value_never_matches_a_name():
    assert mentions(42, "42") is False
    assert mentions(None, "None") is False
    assert mentions({"count": 7, "empty": None}, "7") is False


def test_narrow_a_list_keeps_only_the_rows_that_mention_the_name():
    rows = [{"agent": "alpha", "n": 1}, {"agent": "beta"}, {"agent": "alpha", "note": "alpha"}]
    assert narrow(rows, "alpha") == [{"agent": "alpha", "n": 1}, {"agent": "alpha", "note": "alpha"}]


def test_narrow_a_dict_keeps_each_non_empty_list_of_dicts_narrowed_and_every_other_value_as_it_is():
    record = {"tasks": [{"agent": "alpha"}, {"agent": "beta"}], "tags": ["alpha", "beta"],
              "empty": [], "count": 5, "note": {"agent": "beta"}}
    assert narrow(record, "alpha") == {"tasks": [{"agent": "alpha"}], "tags": ["alpha", "beta"],
                                       "empty": [], "count": 5, "note": {"agent": "beta"}}


def test_narrow_an_object_with_rows_attribute_is_narrowed_through_its_rows():
    rows = [{"agent": "alpha"}, {"agent": "beta"}]
    assert narrow(Inbox(list(rows)), "alpha") == [{"agent": "alpha"}]


def test_narrow_an_object_without_a_rows_attribute_is_returned_as_it_is():
    plain = Plain({"agent": "alpha"})
    assert narrow(plain, "alpha") is plain
