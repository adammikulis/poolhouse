"""The pytest options every ``scripts/test`` run shares."""

from __future__ import annotations

UNUSED_PLUGINS = ("-p", "no:langsmith_plugin")
"""Installed pytest plugins no test uses; each costs every pytest process, the controller and every worker, an import."""


def with_workers(command: list[str], workers: int) -> list[str]:
    """A command copy with its worker placeholders materialized."""
    return [part.replace('{workers}', str(workers)) for part in command]
