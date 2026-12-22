"""The fit records of one test, a machine of a chosen size, and the figures `fit --plot` draws.

A plugin (``pytest_plugins = ["tests.kit.fit_fixtures"]``), so no test module imports a fixture by name.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.kit.fit import GIB


@pytest.fixture
def shipped(fit_files) -> Path:
    """Both halves of the source of truth pointed at an empty directory (`fit_files` in ``tests/kit/context.py``); the shipped half."""
    return fit_files().shipped


@pytest.fixture
def room(monkeypatch):
    """``room(24)``: this machine holds 24 GiB."""
    def of(gib: int) -> None:
        monkeypatch.setattr("poolhouse.hub.room", lambda: gib * GIB)
    return of


@pytest.fixture
def plt():
    """pyplot, where matplotlib can draw; every figure a test made is closed afterwards."""
    pytest.importorskip("matplotlib", reason="poolhouse[plot] draws this")
    import matplotlib.pyplot

    yield matplotlib.pyplot
    matplotlib.pyplot.close("all")


@pytest.fixture
def drawn(plt, monkeypatch) -> list:
    """Every ``(figure, axes)`` `subplots` made, so a test reads the figure itself rather than the file."""
    made: list = []
    real = plt.subplots
    monkeypatch.setattr(plt, "subplots", lambda *a, **kw: made.append(real(*a, **kw)) or made[-1])
    return made
