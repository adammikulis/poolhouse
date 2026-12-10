"""A change the candidate builder imports from inside the built wheel selects the test that imports it from there, at any depth."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import affected

BUILDER_TEST = "tests/test_runtime_candidate_builder.py"


def toy(tmp_path: Path) -> Path:
    files = {"src/poolhouse/__init__.py": "",
             "src/poolhouse/fleet/__init__.py": "",
             "src/poolhouse/fleet/runtime_wheel.py": "from poolhouse import near\n",
             "src/poolhouse/near.py": "from poolhouse import middle\n",
             "src/poolhouse/middle.py": "from poolhouse import deep\n",
             "src/poolhouse/deep.py": "VALUE = 1\n",
             "src/poolhouse/unrelated.py": "VALUE = 2\n",
             "src/poolhouse/data/__init__.py": "",
             "src/poolhouse/data/list.json": "[]\n",
             "tests/__init__.py": "",
             "tests/test_runtime_candidate_builder.py": "def test_it():\n    assert True\n"}
    for name, text in files.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text, encoding="utf-8")
    return tmp_path


def test_a_module_three_imports_below_the_builder_selects_the_builder_test(tmp_path):
    assert BUILDER_TEST in affected.select(toy(tmp_path), ["src/poolhouse/deep.py"]).files


def test_a_packaged_data_file_selects_the_builder_test(tmp_path):
    assert BUILDER_TEST in affected.select(toy(tmp_path), ["src/poolhouse/data/list.json"]).files


def test_a_module_the_builder_does_not_import_selects_nothing(tmp_path):
    assert BUILDER_TEST not in affected.select(toy(tmp_path), ["src/poolhouse/unrelated.py"]).files
