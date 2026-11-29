"""A node that took a spare port, because another program held the default one, counts as having its network on."""

from __future__ import annotations

import pytest

from poolhouse import node_join


@pytest.mark.parametrize(("listen", "restart"), [
    ("127.0.0.1:7447", False), ("127.0.0.1:7461", False), ("127.0.0.1:7470", True), (None, True)])
def test_a_node_on_a_spare_port_is_not_restarted_for_it(monkeypatch, tmp_path, listen, restart):
    monkeypatch.setattr(node_join, "status", lambda state: {"listen": listen})
    assert node_join._wants_restart(tmp_path, node_join.DEFAULT_PORT) is restart


def test_a_port_the_caller_named_is_the_only_one_that_will_do(monkeypatch, tmp_path):
    monkeypatch.setattr(node_join, "status", lambda state: {"listen": "127.0.0.1:7461"})
    assert node_join._wants_restart(tmp_path, 7000) is True
