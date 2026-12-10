from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from gates import long_functions  # noqa: E402


def test_imported_is_not_over_80_statements():
    found = [(str(f.path), f.line) for f in long_functions.find(ROOT)
             if str(f.path).replace("\\", "/").endswith("ingest/imports.py")]
    assert found == []
