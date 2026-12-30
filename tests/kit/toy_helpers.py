"""Writing a small project tree for a test to read."""

from pathlib import Path


def build_toy_repo(tmp_path: Path, files: dict[str, str]) -> Path:
    """Write ``files`` (relative path to text) under ``tmp_path`` and return it."""
    for rel, text in files.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return tmp_path
