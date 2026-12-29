"""What ad-hoc-fakes counts: a fake written in the suite, whether it is named in the open or kept to the file with a leading underscore."""

from __future__ import annotations

import pytest
from gates import ad_hoc_fakes

from tests.kit.found_helpers import found


@pytest.mark.parametrize("name", ["FakeProbe", "_FakeProbe", "__FakeProbe"])
def test_a_class_named_fake_is_counted_with_or_without_leading_underscores(tmp_path, name):
    assert found(tmp_path, f"class {name}:\n    pass\n", ad_hoc_fakes.find, subdir="tests", name="test_one.py") == [f"class {name}"]


def test_a_function_named_fake_is_counted(tmp_path):
    assert found(tmp_path, "def fake_probe():\n    pass\n", ad_hoc_fakes.find, subdir="tests", name="test_one.py") == ["def fake_probe"]


@pytest.mark.parametrize("source", ["class Probe:\n    pass\n", "class Unfaked:\n    pass\n", "class _Probe:\n    pass\n"])
def test_a_class_not_named_fake_is_not_counted(tmp_path, source):
    assert found(tmp_path, source, ad_hoc_fakes.find, subdir="tests", name="test_one.py") == []
