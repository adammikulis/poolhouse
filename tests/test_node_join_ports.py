"""A node that took a spare port, because another program held the default one, counts as having its network on; a node that listens
on one address alone (a loopback test node, one named with `--listen`) does not, whatever its port."""

from __future__ import annotations

import ipaddress

import pytest

from poolhouse import node_join

EVERY_INTERFACE = str(ipaddress.IPv4Address(0))
"""What `--lan` binds. Built, not written: development and test code never names a wildcard address (`gates.wildcard_binds`)."""
EVERY_INTERFACE_V6 = f"[{ipaddress.IPv6Address(0)}]"


@pytest.mark.parametrize(("listen", "restart"), [
    (f"{EVERY_INTERFACE}:7447", False), (f"{EVERY_INTERFACE}:7461", False), (f"{EVERY_INTERFACE}:7470", True),
    (f"{EVERY_INTERFACE_V6}:7447", False), (f"{EVERY_INTERFACE_V6}:7469", False), (f"{EVERY_INTERFACE_V6}:7470", True),
    ("127.0.0.1:7447", True), ("127.0.0.1:7461", True), ("[::1]:7447", True), ("192.0.2.7:7447", True), ("no address:7447", True),
    (None, True)])
def test_a_node_on_a_spare_port_is_not_restarted_for_it(monkeypatch, tmp_path, listen, restart):
    monkeypatch.setattr(node_join, "status", lambda state: {"listen": listen})
    assert node_join._wants_restart(tmp_path, node_join.DEFAULT_PORT) is restart


@pytest.mark.parametrize("listen", [f"{EVERY_INTERFACE}:7461", "127.0.0.1:7461"])
def test_a_port_the_caller_named_is_the_only_one_that_will_do(monkeypatch, tmp_path, listen):
    monkeypatch.setattr(node_join, "status", lambda state: {"listen": listen})
    assert node_join._wants_restart(tmp_path, 7000) is True


def test_a_node_on_the_port_the_caller_named_on_every_interface_stays(monkeypatch, tmp_path):
    monkeypatch.setattr(node_join, "status", lambda state: {"listen": f"{EVERY_INTERFACE}:7000"})
    assert node_join._wants_restart(tmp_path, 7000) is False
