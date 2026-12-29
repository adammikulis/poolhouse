"""Tests of src/poolhouse/workspace/agent_filter.py: the --for-agent filter that narrows
board and scratch reads to one agent's records.

Three functions:
- resolve(names, text): turn a typed name or prefix into one agent name or raise Denied
- mentions(value, name): whether name appears as a whole value anywhere inside a record
- narrow(result, name): cut every list of records to the ones that name the agent

Each test asserts a specific behaviour and uses real values only.
"""

import pytest

from poolhouse.errors import Denied
from poolhouse.workspace.agent_filter import narrow, mentions, resolve


class AgentList:
    """A simple object with a rows attribute for testing narrow."""
    def __init__(self, rows):
        self.rows = rows


def test_resolve_exact_name_wins_even_when_it_is_also_prefix_of_another():
    """An exact match should return the exact name, not a longer prefix match."""
    names = ["agent", "agent-one", "agent-two"]
    result = resolve(names, "agent")
    assert result == "agent"


def test_resolve_unique_prefix_resolves_to_full_name():
    """When only one name starts with the prefix, that name should be returned."""
    names = ["alpha", "beta", "gamma"]
    result = resolve(names, "al")
    assert result == "alpha"


def test_resolve_prefix_that_fits_several_raises_denied_with_candidates():
    """When multiple names match a prefix, Denied should be raised with all candidates."""
    names = ["agent-one", "agent-two", "agent-three"]
    with pytest.raises(Denied) as exc_info:
        resolve(names, "agent-")
    message = str(exc_info.value)
    # Should mention all three candidates
    assert "agent-one" in message
    assert "agent-two" in message
    assert "agent-three" in message


def test_resolve_prefix_that_fits_none_raises_denied_saying_so():
    """When no name starts with the prefix, Denied should be raised with a clear message."""
    names = ["alpha", "beta", "gamma"]
    with pytest.raises(Denied) as exc_info:
        resolve(names, "xyz")
    message = str(exc_info.value)
    assert "xyz" in message


def test_resolve_duplicates_in_names_count_once():
    """Duplicate entries in names should not affect the resolution."""
    names = ["alpha", "alpha", "alpha", "beta"]
    result = resolve(names, "alpha")
    assert result == "alpha"


def test_resolve_empty_text_with_several_names_refused_as_fitting_several():
    """An empty prefix matches all names, so should be refused as fitting several."""
    names = ["agent-one", "agent-two"]
    with pytest.raises(Denied) as exc_info:
        resolve(names, "")
    message = str(exc_info.value)
    assert "agent-one" in message
    assert "agent-two" in message


def test_mentions_whole_string_match():
    """A name should match only when it's the whole string value."""
    assert mentions("agent-one", "agent-one") is True
    assert mentions("agent-one", "agent") is False


def test_mentions_no_match_on_substring():
    """A name should not match as a substring of a larger string."""
    assert mentions("agent-one-extra", "agent") is False
    assert mentions("agent-one-extra", "agent-one-extra") is True


def test_mentions_found_inside_nested_dicts():
    """The function should recursively search within dictionary values."""
    record = {"name": "agent-one", "metadata": {"type": "worker"}}
    assert mentions(record, "agent-one") is True
    assert mentions(record, "agent") is False


def test_mentions_found_inside_lists():
    """The function should search within list elements."""
    record = ["agent-one", "other"]
    assert mentions(record, "agent-one") is True
    assert mentions(record, "agent") is False


def test_mentions_found_inside_tuples():
    """The function should search within tuple elements."""
    record = ("agent-one", "other")
    assert mentions(record, "agent-one") is True
    assert mentions(record, "agent") is False


def test_mentions_number_or_none_never_matches():
    """Numbers and None should never match as agent names."""
    assert mentions(42, "agent-one") is False
    assert mentions(None, "agent-one") is False
    assert mentions(42, "42") is False


def test_narrow_list_keeps_only_rows_that_mention_the_name():
    """When given a list, narrow should keep only items that mention the name."""
    records = [
        {"name": "agent-one", "status": "active"},
        {"name": "agent-two", "status": "active"},
        {"name": "agent-one", "status": "inactive"},
    ]
    result = narrow(records, "agent-one")
    assert len(result) == 2
    assert all(record["name"] == "agent-one" for record in result)


def test_narrow_dict_narrows_lists_of_dicts_under_keys():
    """When given a dict, narrow should narrow list values that contain dicts."""
    result = narrow(
        {
            "claims": [
                {"id": "claim-1", "agent": "agent-one"},
                {"id": "claim-2", "agent": "agent-two"},
            ],
            "count": 3,
        },
        "agent-one"
    )
    assert len(result["claims"]) == 1
    assert result["claims"][0]["agent"] == "agent-one"
    assert result["count"] == 3  # Non-list value unchanged


def test_narrow_dict_leaves_non_dict_lists_unchanged():
    """Lists containing strings (not dicts) should be left unchanged."""
    result = narrow(
        {
            "tags": ["tag1", "tag2"],
            "claims": [{"id": "claim-1", "agent": "agent-one"}],
        },
        "agent-one"
    )
    assert result["tags"] == ["tag1", "tag2"]
    assert len(result["claims"]) == 1


def test_narrow_dict_leaves_empty_lists_unchanged():
    """Empty lists should be left unchanged."""
    result = narrow(
        {
            "claims": [],
            "tags": ["tag1"],
        },
        "agent-one"
    )
    assert result["claims"] == []
    assert result["tags"] == ["tag1"]


def test_narrow_dict_leaves_numbers_unchanged():
    """Non-list, non-dict values should be left unchanged."""
    result = narrow(
        {
            "count": 5,
            "claims": [{"id": "claim-1", "agent": "agent-one"}],
        },
        "agent-one"
    )
    assert result["count"] == 5
    assert len(result["claims"]) == 1


def test_narrow_object_with_rows_attribute_narrows_through_rows():
    """When given an object with a rows attribute, narrow should use those rows."""
    obj = AgentList([
        {"name": "agent-one", "status": "active"},
        {"name": "agent-two", "status": "active"},
    ])
    result = narrow(obj, "agent-one")
    # Should return a list of narrowed rows, not the original object
    assert isinstance(result, list)
    assert len(result) == 1
    assert result[0]["name"] == "agent-one"


def test_resolve_candidates_capped_at_ten():
    """When more than 10 names match, only the first 10 should be mentioned."""
    # Create 15 names with a common prefix
    names = [f"agent-{i:02d}" for i in range(15)]
    with pytest.raises(Denied) as exc_info:
        resolve(names, "agent-")
    message = str(exc_info.value)
    # Count how many "agent-" appear as part of the candidate names (not the prefix itself)
    # The format is: "agent-" fits several agents; give more of the name: agent-00, agent-01, ...
    # Split after the colon to get just the candidate list
    parts = message.split(": ")
    assert len(parts) >= 2
    candidate_part = parts[-1]
    candidates = [c.strip() for c in candidate_part.split(",")]
    assert len(candidates) == 10


def test_mentions_nested_list_inside_dict():
    """Deep nesting should be searched through."""
    record = {"data": {"items": ["agent-one", "other"]}}
    assert mentions(record, "agent-one") is True


def test_narrow_dict_does_not_recurse_into_nested_dicts():
    """narrow only handles top-level dict keys, not nested dicts."""
    result = narrow(
        {
            "outer": {
                "claims": [
                    {"id": "claim-1", "agent": "agent-one"},
                    {"id": "claim-2", "agent": "agent-two"},
                ]
            }
        },
        "agent-one"
    )
    # The nested dict is returned unchanged because narrow doesn't recurse
    assert "outer" in result
    assert isinstance(result["outer"], dict)
    assert len(result["outer"]["claims"]) == 2


def test_narrow_object_without_rows_attribute_returned_as_is():
    """When given an object without a rows attribute, it should be returned unchanged."""
    # Use a simple class that doesn't have rows
    class PlainObject:
        pass
    
    obj = PlainObject()
    result = narrow(obj, "agent-one")
    assert result is obj