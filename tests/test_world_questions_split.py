from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from gates import long_functions, wide_signatures  # noqa: E402


def test_world_questions_has_no_function_over_80_statements_or_signature_over_8_parameters():
    found = [(str(f.path), f.line) for gate in (long_functions, wide_signatures) for f in gate.find(ROOT)
             if str(f.path).replace("\\", "/").endswith("world/questions.py")]
    assert found == []
