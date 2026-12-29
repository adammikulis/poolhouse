"""Shared test helpers for board tests."""

from __future__ import annotations


def create_lead(workspace_node):
    """Create a lead member and return the workspace node."""
    workspace_node.lead = workspace_node.member("lead")
    return workspace_node
