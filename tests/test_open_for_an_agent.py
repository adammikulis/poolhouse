"""`poolhouse open` run by an agent opens the page in the owner's browser and never prints or returns the sign-in ticket. A real
test daemon issues the ticket; the system's browser opener is the one thing replaced, so nothing opens on this machine."""

from __future__ import annotations

import subprocess
import sys
from types import SimpleNamespace

import pytest
from launch_support import redeem
from test_redteam_agent_page_ticket import machine, minted

from poolhouse.fleet import launch_open

__all__ = ["machine"]
pytestmark = pytest.mark.redteam


@pytest.fixture
def opened(machine, monkeypatch):
    """The addresses handed to the system's opener, with an agent's marker, a browser and a proxy of its own in the environment."""
    seen: list[str] = []
    monkeypatch.setenv("CLAUDECODE", "1")
    monkeypatch.setenv("BROWSER", "echo %s")
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:9")
    monkeypatch.setattr(launch_open, "default_root", lambda: machine.root)
    monkeypatch.setattr(launch_open.webbrowser, "open", lambda url: pytest.fail("BROWSER decides where this goes"))
    monkeypatch.setattr(launch_open, "OPENERS", {sys.platform: ("the-system-opener",)}, raising=False)
    system_opener(monkeypatch, lambda argv, **how: seen.append(argv[-1]))
    return seen


def system_opener(monkeypatch, run) -> None:
    """``run`` in place of the one process `poolhouse open` starts for an agent."""
    monkeypatch.setattr(launch_open, "subprocess", SimpleNamespace(run=run, SubprocessError=subprocess.SubprocessError), raising=False)


def test_an_agents_open_signs_the_owners_browser_in_and_tells_the_agent_only_the_bare_address(machine, opened, capsys):
    assert launch_open.main([]) == 0
    said = capsys.readouterr()
    assert machine.bare in said.out and "launch_ticket" not in said.out + said.err
    assert len(opened) == 1 and opened[0].startswith(machine.bare + "?launch_ticket=")
    assert redeem(machine, opened[0].split("=", 1)[1])[0] == 200


def test_an_agent_is_still_refused_the_address_in_print(machine, opened, capsys):
    assert launch_open.main(["--print"]) == 2
    said = capsys.readouterr()
    assert "refused to an agent" in said.out + said.err and not opened and minted(machine) == []


def test_a_browser_that_cannot_be_opened_is_reported_without_the_ticket(machine, opened, monkeypatch, capsys):
    def broken(*argv, **how):
        raise OSError(f"cannot open {argv}")

    system_opener(monkeypatch, broken)
    assert launch_open.main([]) == 2
    said = capsys.readouterr()
    assert "could not open the browser" in said.out + said.err and "launch_ticket" not in said.out + said.err
