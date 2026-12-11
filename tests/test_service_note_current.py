import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TEXT = (ROOT / "docs" / "service.md").read_text(encoding="utf-8")


def test_every_python_file_the_service_note_names_is_in_the_tree():
    gone = []
    for number, line in enumerate(TEXT.splitlines(), 1):
        for token in re.findall(r"`([\w./-]+\.py)`", line):
            if not any((ROOT / base / token).is_file() for base in ("", "src/poolhouse")):
                gone.append(f"{number}: {token}")
    assert gone == []


def test_the_service_note_says_work_dimensions_landed():
    assert "unlanded" not in TEXT.lower()
    assert "133dd374" not in TEXT and "03d09c55" not in TEXT
    assert "on those commits" not in TEXT and "feat/board-history-pages" not in TEXT
    [row] = [line for line in TEXT.splitlines() if line.startswith("| Actor and model-runtime views |")]
    assert "workspace/work_dimensions.py" in row and "**Unlanded.**" not in row
    assert row.split("|")[3].strip().startswith("Yes.")
