"""The hello and snippet commands of the workspace CLI."""

from __future__ import annotations

import argparse

from poolhouse.board.session import Session
from poolhouse.command import flag
from poolhouse.log import say
from poolhouse.workspace import onboard

__all__ = ["TABLE", "hello", "snippet"]


def hello(args: argparse.Namespace, s: Session) -> int:
    """Send the first message to an agent."""
    say(f"sent message {onboard.hello(s, args.name)['seq']} to {args.name}")
    return 0


def snippet(args: argparse.Namespace) -> int:
    """Print the paste block for an agent."""
    say(onboard.snippet(args.name), end="")
    return 0


TABLE = (
    ("hello", "send AGENT the first message ('workspace ready')", [flag("name")], hello),
)
