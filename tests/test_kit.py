"""The shared test kit: a free port, a wait that names what never happened, and a daemon that is closed when its test ends."""

from __future__ import annotations

import socket

import pytest

from tests.kit.ports import free_port
from tests.kit.waiting import wait_until


def test_a_free_tcp_port_can_be_bound_and_a_free_udp_port_too():
    with socket.socket() as tcp:
        tcp.bind(("127.0.0.1", free_port()))
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp:
        udp.bind(("127.0.0.1", free_port(socket.SOCK_DGRAM)))


def test_wait_until_returns_the_first_truthy_answer():
    answers = iter([0, "", None, "ready"])
    assert wait_until(lambda: next(answers), timeout=5, interval=0.001) == "ready"


def test_wait_until_names_what_never_happened_and_how_long_it_waited():
    with pytest.raises(AssertionError, match=r"timed out after 0\.05s waiting until the child said hello"):
        wait_until(lambda: False, timeout=0.05, interval=0.01, what="the child said hello")


def test_wait_until_reads_a_description_given_as_a_function_when_it_fails():
    state = {"n": 0}

    def tick():
        state["n"] += 1
        return False

    with pytest.raises(AssertionError, match=r"waiting until state \d+"):
        wait_until(tick, timeout=0.05, interval=0.01, what=lambda: f"state {state['n']}")


def test_the_serving_fixture_is_a_live_daemon_that_is_closed_with_its_test(serving):
    status, _body, _headers = serving.call("/ui/")
    assert status == 200 and not serving.closed


def test_the_serving_factory_closes_every_daemon_it_made(serving_factory, tmp_path):
    first, second = serving_factory(), serving_factory(tmp_path / "other", secure=False)
    assert first.port != second.port and not (first.closed or second.closed)
