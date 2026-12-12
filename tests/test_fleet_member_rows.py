"""Tests of src/poolhouse/fleet/member_rows.py: what a screen does with the rows of `roster.describe`."""

from __future__ import annotations

import pytest

from poolhouse.fleet.member_rows import named_apart, sweep_argv


def test_named_apart_gives_two_devices_of_one_name_the_four_character_prefix_that_tells_them_apart():
    rows = [{"name": "studio", "machine": "aaaa1111"}, {"name": "studio", "machine": "bbbb2222"}]
    result = named_apart(rows)
    assert [row["name"] for row in result] == ["studio#aaaa", "studio#bbbb"]


def test_named_apart_widens_past_four_to_the_shortest_prefix_that_separates_all_of_them():
    rows = [{"name": "studio", "machine": "aaaa1111"}, {"name": "studio", "machine": "aaaa2222"}, {"name": "studio", "machine": "aaaaa3333"}]
    result = named_apart(rows)
    assert [row["name"] for row in result] == ["studio#aaaa1", "studio#aaaa2", "studio#aaaaa"]


def test_named_apart_leaves_a_name_used_once_untouched():
    rows = [{"name": "studio", "machine": "abcd1234"}, {"name": "garage", "machine": "wxyz5678"}]
    assert named_apart(rows) == rows
    assert [row["name"] for row in rows] == ["studio", "garage"]


def test_named_apart_gives_an_empty_machine_id_the_question_mark():
    rows = [{"name": "studio", "machine": "abcd1234"}, {"name": "studio", "machine": ""}]
    named_apart(rows)
    assert [row["name"] for row in rows] == ["studio#abcd", "studio#?"]


def test_named_apart_gives_a_missing_machine_id_the_question_mark():
    rows = [{"name": "studio", "machine": "abcd1234"}, {"name": "studio"}]
    named_apart(rows)
    assert [row["name"] for row in rows] == ["studio#abcd", "studio#?"]


def test_named_apart_gives_an_id_shorter_than_the_width_the_whole_id_it_has():
    rows = [{"name": "studio", "machine": "abcd"}, {"name": "studio", "machine": "abc"}]
    named_apart(rows)
    assert [row["name"] for row in rows] == ["studio#abcd", "studio#abc"]


def test_named_apart_returns_the_same_list_changed_in_place():
    rows = [{"name": "studio", "machine": "aaaa1111"}, {"name": "studio", "machine": "aaaa2222"}]
    result = named_apart(rows)
    assert result is rows
    assert rows[0]["machine"] == "aaaa1111" and rows[1]["machine"] == "aaaa2222"


def test_named_apart_groups_by_name_and_leaves_two_names_of_one_machine_apart():
    rows = [{"name": "studio", "machine": "m1"}, {"name": "studio", "machine": "m2"},
            {"name": "garage", "machine": "m1"}, {"name": "garage", "machine": "m2"}]
    named_apart(rows)
    assert [row["name"] for row in rows] == ["studio#m1", "studio#m2", "garage#m1", "garage#m2"]


def test_sweep_argv_with_no_models_raises_value_error():
    with pytest.raises(ValueError):
        sweep_argv([])


def test_sweep_argv_with_models_alone_builds_the_fleet_sweep_line():
    assert sweep_argv(["model-one", "model-two"]) == ["sweep", "--fleet", "--serve", "model-one", "--serve", "model-two"]


def test_sweep_argv_joins_members_with_a_comma():
    assert sweep_argv(["model-one"], members=["box-a", "box-b"]) == \
        ["sweep", "--fleet", "--serve", "model-one", "--members", "box-a,box-b"]


def test_sweep_argv_adds_sample_and_label_only_when_they_are_set():
    assert "--sample" not in sweep_argv(["model-one"], sample=0, label="")
    assert sweep_argv(["model-one"], sample=8, label="evening") == \
        ["sweep", "--fleet", "--serve", "model-one", "--sample", "8", "--label", "evening"]


def test_sweep_argv_puts_extra_last_with_each_item_made_a_string():
    assert sweep_argv(["model-one"], extra=[2, "three"]) == ["sweep", "--fleet", "--serve", "model-one", "2", "three"]


def test_sweep_argv_keeps_detach_off_the_line():
    assert "--detach" not in sweep_argv(["model-one"])
    assert "--detach" not in sweep_argv(["model-one"], members=["box-a"], sample=4, label="evening", extra=["--serve", "model-two"])


def test_sweep_argv_makes_every_model_a_string():
    assert sweep_argv([7]) == ["sweep", "--fleet", "--serve", "7"]
