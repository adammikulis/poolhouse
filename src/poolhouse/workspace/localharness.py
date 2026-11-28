"""Which harness drives a local agent: poolhouse's loop for chat agents and Pi for coding."""

from __future__ import annotations

__all__ = ["OWN", "PI", "RUNNER"]

OWN = "poolhouse-agent"
PI = "pi"
RUNNER = "poolhouse.workspace.localcoding"
