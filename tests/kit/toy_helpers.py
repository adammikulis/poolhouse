"""Helpers for building test fixture repositories."""

from pathlib import Path


def build_toy_repo(tmp_path: Path, files: dict[str, str]) -> Path:
    """Create a test repository by writing files to tmp_path.
    
    Args:
        tmp_path: The temporary directory to build the repository in
        files: A dict mapping relative file paths to their content
        
    Returns:
        The tmp_path directory
    """
    for rel, text in files.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return tmp_path
