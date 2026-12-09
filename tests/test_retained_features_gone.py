"""The unread retained-features inventory is gone, and nothing in the tree still cites it.

contracts/node/retained-features.json listed mostly paths of deleted code; no script, source or test read it,
so it was deleted together with every pin and sentence that named it. These two checks hold that outcome:
the first greps the whole tree for any of the three names the inventory went by, the second walks the
operation mapping's own structure, because a JSON key can carry a name the grep pattern never sees as text.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MAPPING = "contracts/node/operation-mapping.json"


def test_nothing_cites_the_retained_features_inventory():
    """No tracked file under contracts, src, scripts or tests names the inventory any more.

    `git grep` exits 1 when it finds nothing; this test file is excluded because it is the one place a
    name is written down on purpose.

    The patterns are specific to the retained-features inventory: the file name, and the JSON keys that
    named it or its evidence. We do not search for the bare word "retained_inventory" because that matches
    unrelated test function names in tests/test_source_capture.py.
    """
    done = subprocess.run(
        ["git", "grep", "-n", "-e", "retained-features", "-e", "whole_inventory", "-e", "retained_inventory_evidence",
         "--", "contracts", "src", "scripts", "tests", ":(exclude)tests/test_retained_features_gone.py"],
        cwd=ROOT, capture_output=True, text=True, check=False)
    assert done.returncode == 1, f"still cited (exit {done.returncode}):\n{done.stdout}"
    assert not done.stdout and not done.stderr, f"still cited: {done.stdout}{done.stderr}"


def test_the_operation_mapping_names_no_retained_inventory():
    """The mapping holds no `retained_inventory` key and no string naming the inventory or its whole inventory."""
    mapping = json.loads((ROOT / MAPPING).read_text(encoding="utf-8"))

    def walk(value, where):
        if isinstance(value, dict):
            for key, child in value.items():
                assert key != "retained_inventory", f"{where}: key {key!r}"
                assert "retained-features" not in key and "whole_inventory" not in key, f"{where}: key {key!r}"
                walk(child, f"{where}.{key}")
        elif isinstance(value, list):
            for index, child in enumerate(value):
                walk(child, f"{where}[{index}]")
        elif isinstance(value, str):
            assert "retained-features" not in value and "whole_inventory" not in value, f"{where}: {value!r}"

    walk(mapping, MAPPING)
