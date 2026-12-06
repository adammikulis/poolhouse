"""Where a served model's gathered lookup table is: its size, read off the GGUF header; how much of it the server maps from
the file; and how much of it is in memory now. Each of the last two is measured (`prefault`) or said to be unmeasured, never
worked out from how the server was started."""

from __future__ import annotations

import struct
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

import psutil

from poolhouse.serve import prefault
from poolhouse.serve.tensors import tensors_by_shard
from poolhouse.units import human_bytes

__all__ = ["Table", "lines", "measure"]


@dataclass(frozen=True, slots=True)
class Table:
    """A lookup table's bytes in the model file, those the server maps from it and those in memory now; None where that was not
    measured, with why beside it."""

    bytes: int
    mapped: int | None = None
    resident: int | None = None
    mapped_unmeasured: str = ""
    resident_unmeasured: str = ""


def _within(runs: Iterable[tuple[int, int]], start: int, end: int) -> int:
    """The bytes of ``[start, end)`` that the ``runs`` cover, counted once where they overlap."""
    covered, reached = 0, start
    for low, high in sorted(runs):
        low, high = max(low, reached), min(high, end)
        if high > low:
            covered, reached = covered + high - low, high
    return covered


def _mapped(pid: int | None, held: list[tuple[Path, int, int]]) -> int:
    """The bytes of the ranges ``held`` that ``pid``, or a process under it (a sandbox's server), maps from their files."""
    if not pid:
        raise OSError("no server process is on record")
    try:
        parent = psutil.Process(pid)
        pids = [pid, *(child.pid for child in parent.children(recursive=True))]
    except psutil.Error as why:
        raise OSError(f"the server process cannot be looked at: {why}") from why
    runs = {path: [run for one in pids for run in prefault.mapped_runs(one, path)] for path in {path for path, _, _ in held}}
    return sum(_within(runs[path], start, end) for path, start, end in held)


def _resident(held: list[tuple[Path, int, int]]) -> int:
    """The bytes of the ranges ``held`` whose pages are in memory now."""
    return sum(high - low for path, start, end in held for low, high in prefault.resident_runs(path, start, end))


def measure(model: str | Path, pid: int | None) -> Table | None:
    """What is measured of the lookup table of ``model`` as the server ``pid`` serves it; None when its header names none or
    cannot be read here."""
    try:
        held = [(path, one.offset, one.offset + one.bytes)
                for path, tensors in tensors_by_shard(model) for one in tensors if one.role == "table"]
    except (OSError, ValueError, struct.error):
        return None
    if not (size := sum(end - start for _, start, end in held)):
        return None
    found: dict[str, int | str] = {}
    try:
        found["mapped"] = _mapped(pid, held)
    except OSError as why:
        found["mapped_unmeasured"] = why.strerror or str(why)
    try:
        found["resident"] = _resident(held)
    except OSError as why:
        found["resident_unmeasured"] = why.strerror or str(why)
    return Table(size, **found)  # type: ignore[arg-type]


def lines(table: Table | None) -> list[str]:
    """What `status` says of ``table``; nothing for a model with none."""
    if table is None:
        return []

    def said(got: int | None, why: str) -> str:
        return f"unmeasured: {why}" if got is None else f"{human_bytes(got)} of it ({int(got * 1000 / table.bytes) / 10:.1f}%)"

    return [f"  table    {human_bytes(table.bytes)} lookup table in the model file",
            f"           mapped from disk by the server: {said(table.mapped, table.mapped_unmeasured)}",
            f"           in memory now: {said(table.resident, table.resident_unmeasured)}"]
