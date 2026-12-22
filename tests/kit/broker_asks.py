"""`poolhouse serve up` as far as asking the broker: what it asked for is kept, and nothing is started."""

from __future__ import annotations

from types import SimpleNamespace

from poolhouse.serve import holding, lifecycle_cli


def asked_of_broker(monkeypatch, *, leave: bool = False) -> list:
    """Every spec `up` asked the broker for, in order. The answer is a ready hold, or (``leave``) the command is left there
    instead of holding anything."""
    seen: list = []

    def up(spec, *, manager, **kw):
        seen.append(spec)
        if leave:
            raise SystemExit(0)
        return holding.Hold(id="lease", shape="s", model=str(spec.model), context=spec.context,
                            parallel=spec.parallel, status="ready", port=spec.port or 1,
                            base_url=f"http://127.0.0.1:{spec.port or 1}", adopted=True)

    monkeypatch.setattr(holding, "up", up)
    return seen


def no_manager(monkeypatch) -> None:
    """`up` builds no server manager of its own."""
    manager = SimpleNamespace(backend=SimpleNamespace(binary=None))
    monkeypatch.setattr(lifecycle_cli, "manager_for", lambda *a, **k: manager)
