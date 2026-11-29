"""Open this machine's page with a one-shot sign-in ticket the running daemon issued."""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import webbrowser
from pathlib import Path

from poolhouse.caller import AgentRefused, marked, record, refuse_agent
from poolhouse.command import Group, flag
from poolhouse.http import Options, ServerError, request_json
from poolhouse.log import say, warn
from poolhouse.sandbox.confinement import confined

from . import launch_secret
from .launch_secret import HEADER, LaunchError
from .runtime_paths import default_root

__all__ = ["main", "page_url", "ticket_url"]

TIMEOUT_S = 5.0
OPENERS = {"darwin": ("/usr/bin/open",), "win32": (r"C:\Windows\System32\rundll32.exe", "url.dll,FileProtocolHandler")}
"""The system's own opener of an address on each platform, by its full path, so that no `PATH` or `BROWSER` stands in for it."""


def ticket_url(root: Path | None = None) -> str:
    """The page URL carrying a fresh ticket from the daemon recorded under ``root``.

    Every launcher and command asks for its ticket here, so the refusal is here: `AgentRefused` for an
    agent or a confined process, before the launch secret is read; `LaunchError` when no daemon answers."""
    refuse_agent("open the poolhouse page", "the page's sign-in ticket makes the holder the owner of this device's Poolhouse")
    return _issue(root)


def _issue(root: Path | None) -> str:
    """The page URL carrying a ticket the daemon has just issued; nothing here asks who is running."""
    record = launch_secret.read(root or default_root())
    port = int(record["port"])
    if not 0 < port < 65536:
        raise LaunchError("the recorded daemon has no port")
    try:
        got = request_json(f"http://127.0.0.1:{port}/ui/launch/ticket", payload={}, method="POST", options=Options(headers={"X-Poolhouse-UI": "1", HEADER: str(record["secret"])}, timeout=TIMEOUT_S))
    except ServerError as error:
        raise LaunchError(f"the daemon on port {port} refused a launch ticket: {error}") from error
    if not isinstance(got, dict) or not isinstance(got.get("ticket"), str):
        raise LaunchError(f"the daemon on port {port} did not issue a ticket")
    return f"http://127.0.0.1:{port}/ui/?launch_ticket={got['ticket']}"


def page_url(port: int, root: Path | None = None) -> str:
    """The URL a window for the daemon on ``port`` opens: carrying a ticket when one is issued,
    else (no daemon issues one, or `ticket_url` refuses this process) the bare page."""
    bare = f"http://127.0.0.1:{port}/ui/"
    try:
        url = ticket_url(root)
    except (AgentRefused, LaunchError):
        return bare
    return url if url.startswith(bare + "?") else bare


def _open_in_owners_browser() -> str:
    """Open the signed-in page for an agent and return the bare address: the ticket goes only to the system's own opener, never to
    `BROWSER`, a proxy, the output or an error."""
    for name in [name for name in os.environ if name.lower().endswith("_proxy")]:
        del os.environ[name]
    url = _issue(None)
    try:
        subprocess.run([*OPENERS[sys.platform], url], capture_output=True, check=True, timeout=TIMEOUT_S)
    except (OSError, subprocess.SubprocessError) as error:
        raise LaunchError(f"the system could not open the browser ({type(error).__name__})") from None
    record("ran", action="open the poolhouse page in the owner's browser")
    return url.partition("?")[0]


def _open(args: argparse.Namespace) -> int:
    """Open this machine's running Poolhouse page with a one-use sign-in ticket."""
    try:
        if marked() and not confined() and not args.print and sys.platform in OPENERS:
            say(_open_in_owners_browser())
            return 0
        url = ticket_url()
    except (AgentRefused, LaunchError) as exc:
        warn(f"error: {exc}")
        return 2
    if args.print:
        say(url)
    else:
        webbrowser.open(url)
        say(url.partition("?")[0])
    return 0


COMMAND = Group("poolhouse open", "Open this machine's running Poolhouse page with a one-use sign-in ticket.",
                run=_open, options=[flag("--print", action="store_true",
                                         help="print the one-use address instead of opening a browser")])
main = COMMAND.run
