"""A planted model metadata file never supplies invented dimensions."""
from __future__ import annotations

import json

import pytest

from poolhouse.decide import window
from poolhouse.decide.types import DecideError


@pytest.mark.parametrize("contents", ["{", "[]", "null", "true", '"config"', "0"])
def test_malformed_or_nonobject_model_metadata_is_refused_before_model_access(tmp_path, contents):
    (tmp_path / "config.json").write_text(contents)
    with pytest.raises(DecideError, match=r"config\.json"):
        window.of_directory(tmp_path)


@pytest.mark.parametrize("field", window.FIELDS)
@pytest.mark.parametrize("value", [None, False, True, 0, -1, "1024", [], {}])
def test_planted_dimension_types_cannot_become_model_capacity(tmp_path, field, value):
    config = dict.fromkeys(window.FIELDS, 1024)
    config[field] = value
    (tmp_path / "config.json").write_text(json.dumps({"text_config": config}))
    with pytest.raises(DecideError, match=f"no usable {field}"):
        window.of_directory(tmp_path)
