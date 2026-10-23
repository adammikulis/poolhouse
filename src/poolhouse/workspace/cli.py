"""Workspace command routing with native hooks available before the full command table loads."""
from __future__ import annotations

from poolhouse.command import Group
from poolhouse.workspace import codex_hook_cli

__all__ = ['COMMANDS', 'main']

COMMANDS = Group('poolhouse-workspace', 'Coordinate work on a board.', allow_abbrev=False)
COMMANDS.fallback = 'poolhouse.workspace.cli_commands:COMMANDS'
for _name, _help, _options, _handler in codex_hook_cli.TABLE:
    COMMANDS.add(_name, _handler, help=_help, options=_options)
main = COMMANDS.run


if __name__ == '__main__':
    raise SystemExit(main())
