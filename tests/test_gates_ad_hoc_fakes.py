"""What ad-hoc-fakes counts: a fake written in the suite, whether it is named in the open or kept to the file with a leading underscore."""

from __future__ import annotations

from pathlib import Path

import pytest
from gates import ad_hoc_fakes


def _found(tmp_path: Path, source: str) -> list[str]:
    where = tmp_path / "tests" / "test_one.py"
    where.parent.mkdir(parents=True, exist_ok=True)
    where.write_text(source, encoding="utf-8")
    return [f.detail for f in ad_hoc_fakes.find(tmp_path)]


@pytest.mark.parametrize("name", ["FakeProbe", "_FakeProbe", "__FakeProbe"])
def test_a_class_named_fake_is_counted_with_or_without_leading_underscores(tmp_path, name):
    assert _found(tmp_path, f"class {name}:\n    pass\n") == [f"class {name}"]


def test_a_function_named_fake_is_counted(tmp_path):
    assert _found(tmp_path, "def fake_probe():\n    pass\n") == ["def fake_probe"]


@pytest.mark.parametrize("source", ["class Probe:\n    pass\n", "class Unfaked:\n    pass\n", "class _Probe:\n    pass\n"])
def test_a_class_not_named_fake_is_not_counted(tmp_path, source):
    assert _found(tmp_path, source) == []
