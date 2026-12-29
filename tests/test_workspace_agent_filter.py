"""Tests of src/poolhouse/workspace/agent_filter.py: what `--for-agent NAME` does to a read result."""

from __future__ import annotations

import pytest

from poolhouse.errors import Denied
from poolhouse.workspace.agent_filter import mentions, narrow, resolve


class BoardRead:
    """What a command returns: its records under `rows`, as a client hands them back."""

    def __init__(self, rows: list[dict[str, object]]) -> None:
        self.rows = rows


def test_resolve_returns_an_exact_name_even_when_it_also_starts_another():
    assert resolve(["alpha", "alpha-two"], "alpha") == "alpha"


def test_resolve_returns_the_one_name_a_unique_prefix_starts():
    assert resolve(["alpha", "beta"], "alph") == "alpha"


def test_resolve_names_the_candidates_when_a_prefix_fits_several():
    with pytest.raises(Denied, match="fits several agents"):
        resolve(["alpha", "beta", "alphabet"], "al")


def test_resolve_says_so_when_a_text_starts_no_name():
    with pytest.raises(Denied, match="no agent is called"):
        resolve(["alpha", "beta"], "gamma")


def test_resolve_counts_a_duplicate_name_once():
    assert resolve(["alpha", "alpha"], "alpha") == "alpha"


def test_resolve_refuses_an_empty_text_as_the_prefix_of_every_name():
    with pytest.raises(Denied, match="fits several agents"):
        resolve(["alpha", "beta"], "")


def test_resolve_returns_a_unique_prefix_of_a_name_given_once():
    assert resolve(["alpha", "alpha"], "alph") == "alpha"


def test_mentions_is_true_only_for_a_string_equal_to_the_name():
    assert mentions("alpha", "alpha") is True
    assert mentions("alpha", "alph") is False


def test_mentions_is_true_when_the_name_is_a_whole_value_inside_a_dict():
    assert mentions({"owner": "alpha", "kind": "branch"}, "alpha") is True


def test_mentions_is_false_when_the_name_is_a_part_of_a_string():
    assert mentions({"owner": "alphabet"}, "alpha") is False


def test_mentions_finds_a_name_inside_nested_dicts_lists_and_tuples():
    assert mentions({"rows": [{"owner": "alpha"}]}, "alpha") is True
    assert mentions({"rows": [["beta", "alpha"]]}, "alpha") is True
    assert mentions({"rows": [("owner", "alpha")]}, "alpha") is True


def test_mentions_is_false_for_a_number_and_for_none():
    assert mentions(7, "7") is False
    assert mentions(None, "alpha") is False


def test_mentions_is_false_when_the_name_is_a_key_of_a_dict():
    assert mentions({"alpha": "branch"}, "alpha") is False


def test_narrow_keeps_the_rows_of_a_list_that_mention_the_name():
    rows = [{"owner": "alpha"}, {"owner": "beta"}, {"owner": "alphabet"}]
    assert narrow(rows, "alpha") == [{"owner": "alpha"}]


def test_narrow_cuts_every_list_of_dicts_under_a_key_and_leaves_the_rest():
    result = {"claims": [{"owner": "alpha"}, {"owner": "beta"}], "tags": ["alpha"], "empty": [], "count": 2}
    assert narrow(result, "alpha") == {"claims": [{"owner": "alpha"}], "tags": ["alpha"], "empty": [], "count": 2}


def test_narrow_keeps_an_empty_list_of_dicts_and_a_list_of_strings_as_they_are():
    result = {"claims": [], "tags": ["alpha"]}
    assert narrow(result, "alpha") == {"claims": [], "tags": ["alpha"]}


def test_narrow_cuts_the_rows_of_an_object_that_holds_them():
    read = BoardRead([{"owner": "alpha"}, {"owner": "beta"}])
    assert narrow(read, "alpha") == [{"owner": "alpha"}]


def test_narrow_returns_an_object_that_holds_no_rows_as_it_is():
    read = object()
    assert narrow(read, "alpha") is read


def test_narrow_leaves_a_number_as_it_is():
    assert narrow(7, "alpha") == 7
