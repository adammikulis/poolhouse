"""Shared grant helper for sentinel test files."""

from __future__ import annotations

from poolhouse.sentinel import permit


def grant(action, subject):
    """Mint a permit for the given action and subject."""
    return permit.mint(action, subject, env={})