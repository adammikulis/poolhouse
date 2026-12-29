"""A commit helper for test repositories: write, add, commit."""
from __future__ import annotations

import os
import subprocess
from pathlib import Path


def commit(where: Path, name: str, text: str | None = None, *, no_verify: bool = False) -> str:
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
    def g(*a: str) -> str:
        return subprocess.run(["git", "-C", str(where), *a], check=True, text=True,
                              capture_output=True, env=env).stdout.strip()
    (where / name).parent.mkdir(parents=True, exist_ok=True)
    (where / name).write_text(text if text is not None else name)
    g("add", name)
    g("commit", "-q", "-m", name, *(["--no-verify"] if no_verify else []))
    return g("rev-parse", "HEAD")
