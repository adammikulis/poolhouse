"""Shared Mac machine memory helper for tests."""

from __future__ import annotations

from poolhouse.hub.probe import GIB, MachineMemory


def mac(total_gib: int) -> MachineMemory:
    """Apple silicon: one pool, of which the GPU may wire three quarters (macOS's default)."""
    return MachineMemory(total_gib * GIB, total_gib * GIB // 2, True, total_gib * GIB * 3 // 4, (), "Darwin")
