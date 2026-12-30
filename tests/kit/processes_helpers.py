"""Shared process-tracking helpers for tests."""

from __future__ import annotations

import subprocess


def new_process_list() -> tuple[list[subprocess.Popen], callable]:
    """Return a list to collect processes in and a cleanup function that kills them all."""
    made: list[subprocess.Popen] = []
    
    def cleanup():
        for proc in made:
            proc.kill()
            proc.wait()
    
    return made, cleanup
