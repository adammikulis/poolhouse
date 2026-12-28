"""How a command declares itself: shared options, subcommands, and the parser they build.

``SHARED`` holds the options more than one command takes -- ``--port``, ``--model``,
``--json``, ``--yes``, ``--out``, ``--context``, ``--timeout``, ``--parallel``,
``--dry-run``. `option` takes one by name and changes what this command needs changed;
`flag` declares one of a command's own, and a `Command` whose options are a callable has
them built each time a parser is. `Borrowed` is a subcommand whose parser a function
elsewhere adds. A `Group` collects them and answers as ``main``.
"""

from __future__ import annotations

import argparse
import os
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

from poolhouse.log import warn
from poolhouse.redact.secrets import env_secrets, redact

__all__ = ["PREFIX", "SHARED", "TOOLS", "Borrowed", "Command", "Group", "Option", "Options", "Refused", "flag",
           "option"]

PREFIX = "poolhouse-"
TOOLS: dict[str, str] = {
    "pool": "poolhouse.pool_cli:main",
    "serve": "poolhouse.serve.cli:main",
    "models": "poolhouse.serve.models_cli:run",
    "setup": "poolhouse.setup:main",
    "doctor": "poolhouse.doctor:main",
    "chat": "poolhouse.chat:main",
    "security": "poolhouse.net.cli:command",
    "memory": "poolhouse.memory.cli:main",
    "reputation": "poolhouse.reputation.cli:main",
    "log": "poolhouse.activity.cli:main",
    "decide": "poolhouse.decide_cli:main",
    "speech": "poolhouse.speech.cli:main",
    "store": "poolhouse.graph.store_cli:main",
    "graph": "poolhouse.graph.serve:main",
    "audit": "poolhouse.redact.audit:main",
}
"""The routed commands that work on this device's models, data and pool; the app's tools page offers them as jobs."""


class Refused(Exception):
    """A command that will not act, and the lines saying why; the first is the error."""

    def __init__(self, *lines: str) -> None:
        super().__init__(lines[0] if lines else "")
        self.lines = tuple(lines)


@dataclass(frozen=True, slots=True)
class Option:
    """One ``add_argument`` call, held until a parser asks for it."""

    flags: tuple[str, ...]
    kwargs: dict[str, Any] = field(default_factory=dict)

    def but(self, **changes: Any) -> Option:
        """The same option with the named keywords changed."""
        return Option(self.flags, {**self.kwargs, **changes})

    def add_to(self, parser: argparse.ArgumentParser) -> None:
        parser.add_argument(*self.flags, **self.kwargs)


SHARED: dict[str, Option] = {
    "port": Option(("--port",), {"type": int, "help": "the port to use"}),
    "model": Option(("--model",), {"default": "", "help": "which model"}),
    "json": Option(("--json",), {"action": "store_true",
                                 "help": "print one JSON object instead of the listing"}),
    "yes": Option(("--yes",), {"action": "store_true", "help": "do not ask before acting"}),
    "out": Option(("--out",), {"default": "", "help": "where to write it"}),
    "context": Option(("--context",), {"type": int, "help": "tokens of context"}),
    "timeout": Option(("--timeout",), {"type": float, "default": None,
                                       "help": "seconds to wait"}),
    "parallel": Option(("--parallel",), {"type": int, "help": "how many at once"}),
    "dry-run": Option(("--dry-run",), {"action": "store_true", "dest": "dry_run",
                                       "help": "print the plan and do nothing"}),
}
"""The options declared once here, taken by name with `option`."""


def option(name: str, **changes: Any) -> Option:
    """The shared option ``name``, with anything named here changed."""
    shared = SHARED[name]
    return shared.but(**changes) if changes else shared


def flag(*flags: str, **kwargs: Any) -> Option:
    """An option or positional of one command's own."""
    return Option(tuple(flags), dict(kwargs))


Options = Sequence[Option] | Callable[[], Sequence[Option]]
"""A command's options, or a function that builds them each time a parser is built -- for a
default read off the machine rather than written down."""


def options_of(options: Options) -> tuple[Option, ...]:
    """``options`` as a tuple, calling it first when it is a function."""
    return tuple(options() if callable(options) else options)


@dataclass(frozen=True, slots=True)
class Command:
    """One subcommand: what it is called, its one line of help, its options, its handler."""

    name: str
    help: str
    run: Callable[[argparse.Namespace], int | None]
    options: Options = ()
    kwargs: dict[str, Any] = field(default_factory=dict)
    hidden: bool = False


@dataclass(frozen=True, slots=True)
class Borrowed:
    """A subcommand whose parser a function elsewhere adds to the subparsers.

    ``add`` is given the subparsers and returns the parser it added; ``options`` are put on
    it afterwards, and ``run`` is its handler.
    """

    add: Callable[[Any], argparse.ArgumentParser]
    run: Callable[[argparse.Namespace], int | None]
    options: Options = ()


class Group:
    """The commands one console script answers to, and the parser they build.

    With subcommands registered it builds ``prog sub [options]``; with ``run`` given and
    none registered it is a single command whose options sit at the top. ``main`` is
    `run`.
    """

    def __init__(self, prog: str, description: str, *,
                 options: Sequence[Option] = (),
                 run: Callable[[argparse.Namespace], int | None] | None = None,
                 errors: tuple[type[Exception], ...] = (),
                 **kwargs: Any) -> None:
        if (not isinstance(errors, tuple)
                or any(not isinstance(error, type) or not issubclass(error, Exception) for error in errors)):
            raise TypeError("command errors must be a tuple of Exception classes")
        self.errors = errors
        self.prog = prog
        self.description = description
        self.options = tuple(options)
        self.handler = run
        self.kwargs = kwargs
        self.commands: list[Command | Borrowed] = []

    def command(self, name: str, *, help: str, options: Options = (), hidden: bool = False,
                **kwargs: Any) -> Callable[[Callable[..., int | None]], Callable[..., int | None]]:
        """Register the decorated function as the subcommand ``name``."""
        def take(fn: Callable[..., int | None]) -> Callable[..., int | None]:
            self.add(name, fn, help=help, options=options, hidden=hidden, **kwargs)
            return fn

        return take

    def add(self, name: str, fn: Callable[..., int | None], *, help: str,
            options: Options = (), hidden: bool = False, **kwargs: Any) -> None:
        """Register a handler written elsewhere as the subcommand ``name``. A ``hidden`` one is what Poolhouse starts itself: it
        parses as any other and is in no listing."""
        self.commands.append(Command(name, help, fn, options, dict(kwargs), hidden))

    def borrow(self, add: Callable[[Any], argparse.ArgumentParser],
               fn: Callable[..., int | None], *, options: Options = ()) -> None:
        """Register a subcommand whose parser ``add`` puts on the subparsers itself."""
        self.commands.append(Borrowed(add, fn, options))

    def parser(self) -> argparse.ArgumentParser:
        """The parser these commands build."""
        prog = self.prog
        if prog.startswith("poolhouse-"):
            prog = "poolhouse " + prog[len("poolhouse-"):].replace("-", " ")
        elif prog == "poolhouse.device_setup":
            prog = "poolhouse device setup"
        ap = argparse.ArgumentParser(prog=prog, description=self.description,
                                     **self.kwargs)
        for one in self.options:
            one.add_to(ap)
        if self.commands:
            sub = ap.add_subparsers(dest="cmd", required=True)
            for command in self.commands:
                child = (command.add(sub) if isinstance(command, Borrowed)
                         else sub.add_parser(command.name, **({} if command.hidden else {"help": command.help}),
                                             **command.kwargs))
                for one in options_of(command.options):
                    one.add_to(child)
                child.set_defaults(run=command.run)
            unlisted = {c.name for c in self.commands if isinstance(c, Command) and c.hidden}
            if unlisted:
                sub.metavar = "{" + ",".join(name for name in sub.choices if name not in unlisted) + "}"
        return ap

    def run(self, argv: Sequence[str] | None = None) -> int:
        """Parse ``argv`` and run the command it names; returns its exit code."""
        args = self.parser().parse_args(None if argv is None else list(argv))
        handler = getattr(args, "run", None) or self.handler
        if handler is None:
            raise SystemExit(2)
        try:
            result = handler(args)
        except self.errors as error:
            warn("error: " + redact(str(error), env_secrets(os.environ))[0])
            return 2
        return int(result or 0)
