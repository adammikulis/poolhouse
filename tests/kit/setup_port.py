"""The port `setup.look` asks for this device's daemon on, for a test that calls it."""

from __future__ import annotations

import functools

import pytest

from poolhouse import setup
from tests.kit.ports import free_port


@pytest.fixture
def setup_asks_a_free_port(monkeypatch):
    """A real daemon may listen on the default port: the look asks a free one."""
    monkeypatch.setattr(setup, "_fleet_findings", functools.partial(setup._fleet_findings, port=free_port()))
