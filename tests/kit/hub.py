"""What the `poolhouse.hub` tests share."""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _fresh_draft_notes():
    """The per-process cache of README notes starts empty in every test; the pipeline
    refuses every host unless a test serves a hub of its own."""
    import poolhouse.hub as hub

    hub._DRAFT_NOTES.clear()
    yield
