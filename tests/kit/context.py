"""A context named for stand-in model files with no header, and the fit records pointed away from the shipped ones. `conftest.py` imports the fixtures."""

from __future__ import annotations

import json
import types

import pytest


def commands_use(monkeypatch, manager_for):
    """Every `poolhouse-serve` command that asks for a manager is handed ``manager_for``'s."""
    for module in ("freeing", "lease_cli", "lifecycle_cli", "public"):
        monkeypatch.setattr(f"poolhouse.serve.{module}.manager_for", manager_for)


@pytest.fixture
def named_context(monkeypatch):
    """Serve every spec that names no context at 4096, in the places that would fit one.

    For tests whose model is a stand-in file with no header: they are about a flag, a lease or
    a profile, not about the context, which `tests/test_serve_largest_fit.py` covers on real
    headers. Nothing outside the test module that asks for this fixture changes."""
    from dataclasses import replace

    from poolhouse.serve import broker_leasing, lifecycle_cli, public

    def named(spec, machine=None):
        return (spec if spec.context else replace(spec, context=4096)), ""

    for module in (broker_leasing, lifecycle_cli, public):
        monkeypatch.setattr(module, "fitted", named)


@pytest.fixture
def bench_context_named(monkeypatch):
    """A bench run with no ``--context`` serves 32768 a slot, for stand-in model files with no header.

    The benchmark's default is the fit (`bench/fitcontext.py`, covered on real headers by
    `tests/test_bench_context_levels.py`); a test of sweeps, labels or the serving seam does not
    want to build a header to get past it."""
    from poolhouse.bench import fitcontext

    real = fitcontext.total_for

    def named(args, model, *, kv, default=0, headed=False):
        given = getattr(args, "context", 0)
        if getattr(given, "fit", False):
            return real(args, model, kv=kv, default=default, headed=headed)
        return int(given or 0) or default or 32768 * max(1, int(getattr(args, "parallel", 1) or 1)), ""

    monkeypatch.setattr(fitcontext, "total_for", named)


@pytest.fixture
def fit_files(tmp_path, monkeypatch):
    """Point both halves of the fit source of truth at ``tmp_path``, and fill them.

    ``package_file`` is a function for exactly this reason; the machine's own half moves
    with ``$POOLHOUSE_FIT_FILE``. Without both, a test would read the measurements this
    repository ships and a ``--measure`` test would write into it. Call it with the records
    the shipped half should hold, ``mine=`` for the machine's own half, and ``room=`` to fix
    what ``hub.room`` answers so no test depends on the machine it runs on.
    """
    from poolhouse.serve import fit as fit_mod

    def point(records=(), *, mine=(), room: int | None = None):
        shipped = tmp_path / "ssot" / "fit.json"
        shipped.parent.mkdir(parents=True, exist_ok=True)
        shipped.write_text(json.dumps([f.as_dict() for f in records], indent=2),
                           encoding="utf-8")
        local = tmp_path / "local" / "fit.json"
        if mine:
            local.parent.mkdir(parents=True, exist_ok=True)
            local.write_text(json.dumps([f.as_dict() for f in mine]), encoding="utf-8")
        monkeypatch.setattr(fit_mod, "package_file", lambda: shipped)
        monkeypatch.setattr(fit_mod, "writable_file", lambda: shipped)
        monkeypatch.setenv("POOLHOUSE_FIT_FILE", str(local))
        if room is not None:
            monkeypatch.setattr("poolhouse.hub.room", lambda: room)
        return types.SimpleNamespace(shipped=shipped, mine=local)

    return point
