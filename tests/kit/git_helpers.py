"""A unified git test helper for the repository's test files."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path


def git(where: Path, *args: str, identity: dict[str, str] | None = None, output: bool = False, cwd: Path | None = None) -> str | None:
    """Run git in ``where`` (or ``cwd`` if provided) with the given arguments.
    
    Args:
        where: The repository path.
        *args: Git arguments (without the leading 'git').
        identity: Either CLI flags (e.g. {'user.name': 't', 'user.email': 't@example.com'}) or 
                  environment variables (e.g. {'GIT_AUTHOR_NAME': 't', 'GIT_AUTHOR_EMAIL': 't@example.org'}).
                  If None, no identity is set.
        output: If True, return the stripped stdout; otherwise return None.
        cwd: Optional working directory override (if provided, used instead of ``where`` for subprocess cwd).
    
    Returns:
        The stripped stdout if output=True, otherwise None.
    """
    argv = ["git", "-C", str(where)]
    
    env = os.environ.copy()
    
    if identity:
        # Determine if this is CLI flags or env vars
        if any(k.startswith("GIT_") for k in identity):
            # Environment variables
            env.update(identity)
        else:
            # CLI flags
            for key, value in identity.items():
                argv.extend(["-c", f"{key}={value}"])
    
    argv.extend(args)
    
    run_cwd = cwd if cwd is not None else where
    
    done = subprocess.run(argv, check=True, capture_output=True, text=True, env=env, cwd=run_cwd)
    
    return done.stdout.strip() if output else None