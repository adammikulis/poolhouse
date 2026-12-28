"""The Claude Agent SDK on a model this machine serves -- the harness, inside poolhouse.

The SDK (`claude-agent-sdk`, in every full install through the ``claude`` extra) drives the same Claude Code binary
`poolhouse.claude` launches, and reads the same environment, so this is the same lease and
the same wiring with a Python face: :func:`session` leases the model in the settings it scored best with
and yields a :class:`Harness` whose :meth:`Harness.ask` runs one agentic task and returns
what it said and what it spent, and whose :meth:`Harness.stream` hands the SDK's messages
through as they come. Every result's usage lands in a `Spent`-shaped record so the page,
the bench and an agent run are read the same way.

    from poolhouse.harness import session

    with session("Qwen3.8-Flash-Next-UD-Q4_K_XL-00001-of-00004.gguf") as agent:
        answer = agent.ask("Read README.md and say what this repository is for.")
        print(answer.text, answer.spent)
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import time
import uuid
from collections.abc import AsyncIterator, Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from poolhouse import harnessing, hub, inplace, provision
from poolhouse.board import session as board_session
from poolhouse.board.client import Client, NodeError
from poolhouse.claude import DEFAULT_PORT, DEFAULT_SLOTS, alias_of, environment
from poolhouse.guard import start
from poolhouse.guard.hooks import sdk_guard, sdk_hooks
from poolhouse.log import say, warn
from poolhouse.workspace.localprofile import parse_ctx

__all__ = ["Answer", "Harness", "Usage", "environment", "main", "session"]

HARNESS = "claude-code"
"""The actual executor used by this SDK integration, independently of the served model."""


def confined_bash() -> dict[str, Any]:
    """Claude Code's own sandbox for the Bash tool: on, no command may opt out of it, nothing
    runs unconfined when it cannot start, and every command still passes the guard's rails."""
    return {"enabled": True, "failIfUnavailable": True, "allowUnsandboxedCommands": False,
            "autoAllowBashIfSandboxed": False, "network": {"allowedDomains": []}}


def sdk() -> Any:
    """The SDK module. Every full install carries it; one that lacks it installs it the first time it is used."""
    try:
        return provision.module("claude_agent_sdk", "claude")
    except ImportError as why:
        raise ImportError(
            "this poolhouse install is defective: it lacks the Claude Agent SDK (claude-agent-sdk, which bundles the "
            f"Claude Code binary) that every full install carries, and it could not be installed: {why}") from why


@dataclass
class Usage:
    """What one agentic task spent, in the shape `Spent` reads: tokens read, written and
    served from cache, turns, seconds. Cost is zero on a served model and is not pretended."""

    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_creation_tokens: int = 0
    turns: int = 0
    seconds: float = 0.0
    session_id: str = ""
    subtype: str = ""
    model: str = ""
    harness: str = ""
    reasoning_tokens: int | None = None
    """Of the output, the reasoning, and the tool calls that ended in an error; None where the harness did not say."""
    failed_tool_calls: int | None = None

    def said(self) -> str:
        attribution = (f"model {self.model or 'unknown'}; harness {self.harness or 'unknown'}; "
                       f"session {self.session_id or 'unknown'}; ") if self.model or self.harness else ""
        return (f"{attribution}{self.turns} turn(s) in {self.seconds:.1f}s; {self.input_tokens} read "
                f"({self.cache_read_tokens} from cache), {self.output_tokens} written")


@dataclass
class Answer:
    text: str
    spent: Usage
    messages: list[Any] = field(default_factory=list)
    is_error: bool = False
    why: str = ""
    """Why a run that is an error ended, when the harness said."""
    tried: bool = False
    """Whether the run called a tool that changes files."""
    refused_writes: tuple[Any, ...] = ()
    """For an agent that edits, the writes it was refused (`agent_job_refusals.Refused`)."""
    wrote: bool = False
    """For an agent, whether any writing call went through."""
    review: Any = None
    """For an agent whose work was self-checked, what that came to (`agent_job_review.Outcome`); None for one that was not."""
    ended: str = ""
    """Why an agent's pass was ended for going nowhere before its session was asked where it was: ``text`` is then what it said, of work that
    may be unfinished."""


class Harness:
    """One served model with SDK options and guarded tools for any number of tasks."""

    def __init__(self, base_url: str, alias: str, *, offline: bool = True,
                 options: Mapping[str, Any] | None = None, guard: Sequence[Any] | None = None) -> None:
        self.base_url = base_url
        self.alias = alias
        self.env = environment(base_url, alias, offline=offline, base={})
        self.options = dict(options or {})
        self.guard = list(guard) if guard is not None else sdk_guard()

    def configured(self, task: str = "", **over: Any) -> Any:
        """A `ClaudeAgentOptions` for this model: the environment that points every call
        at the server, the served alias as the model, and whatever the caller adds."""
        merged = {**self.options, **over}
        ours = sdk_hooks(start(self.guard, task=task))
        theirs = dict(merged.get("hooks") or {})
        hooks = {event: [*ours.get(event, []), *theirs.get(event, [])]
                 for event in {*ours, *theirs}}
        return sdk().ClaudeAgentOptions(model=self.alias, **{
            **merged, "hooks": hooks,
            "sandbox": merged.get("sandbox") or confined_bash(),
            "env": _child_environment(self.env, dict(merged.get("env") or {}))})

    async def stream(self, prompt: str, **over: Any) -> AsyncIterator[Any]:
        """The SDK's messages for ``prompt``, as they arrive."""
        async for message in sdk().query(prompt=prompt, options=self.configured(prompt, **over)):
            yield message

    async def ask_async(self, prompt: str, **over: Any) -> Answer:
        began = time.time()
        texts: list[str] = []
        kept: list[Any] = []
        usage = Usage(model=self.alias, harness=HARNESS)
        why = ""
        try:
            async for message in self.stream(prompt, **over):
                kept.append(message)
                name = type(message).__name__
                if name == "AssistantMessage":
                    for block in getattr(message, "content", []) or []:
                        text = getattr(block, "text", None)
                        if isinstance(text, str):
                            texts.append(text)
                elif name == "ResultMessage":
                    usage = _usage_of(message, model=self.alias, harness=HARNESS)
                    if getattr(message, "result", None) and not texts:
                        texts.append(str(message.result))
        except sdk().ResultError as ended:   # the run ended with an error result (a turn limit, say): what had arrived is the answer's
            why = f"{type(ended).__name__}: {ended.subtype or ''} {ended}".strip()
        usage.seconds = round(time.time() - began, 2)
        _record_session(usage, over.get("cwd") or self.options.get("cwd"))
        return Answer(text="\n".join(texts).strip(), spent=usage, messages=kept, why=why,
                      is_error=bool(why) or (bool(getattr(kept[-1], "is_error", False)) if kept else False))

    def ask(self, prompt: str, **over: Any) -> Answer:
        """One agentic task, start to finish, and what it spent."""
        return asyncio.run(self.ask_async(prompt, **over))


def _child_environment(leased: Mapping[str, str], extra: Mapping[str, str]) -> dict[str, str]:
    """SDK env merges over the parent: explicitly clear inherited actor selectors and cloud credentials.

    A foreground SDK subprocess is a new Claude Code session, not the caller's Codex/Claude/OpenCode identity.
    Its served model endpoint also remains the leased endpoint when callers add ordinary environment values.
    """
    return {**extra, **leased, **dict.fromkeys(inplace.IDENTITY, ""), "ANTHROPIC_API_KEY": ""}


def _record_session(usage: Usage, cwd: Any = None) -> None:
    """Record only the native session the SDK actually returned, under this caller's authenticated session.

    Attribution cannot make an otherwise standalone SDK/model invocation require a project or a node.
    A run with no board session to record under (no node, project or session) keeps its metadata in the result and says
    nothing; only a caller that has a session is told its record failed. No caller identity is handed to the SDK child.
    """
    try:
        uuid.UUID(usage.session_id)
    except ValueError:
        return
    where = Path(cwd) if cwd else Path.cwd()
    try:
        parent = board_session.connect(cwd=where, client=Client(autostart=False))
    except (NodeError, OSError, ValueError):
        return
    try:
        if board_session.find(usage.harness, usage.session_id, cwd=where, client=parent.client):
            return  # a resumed or concurrent native session retains its existing lifecycle and identity
        child = parent.register(board_session.Native(usage.model, usage.harness, usage.session_id, inherit_model=False))
        if child.created:
            parent.retire(child.name)
    except (NodeError, OSError, ValueError) as error:
        warn(f"SDK session metadata could not be recorded: {error}")


def _usage_of(message: Any, *, model: str = "", harness: str = "") -> Usage:
    raw = getattr(message, "usage", None) or {}
    get = (lambda k: raw.get(k)) if isinstance(raw, Mapping) else (lambda k: getattr(raw, k, None))
    return Usage(input_tokens=int(get("input_tokens") or 0),
                 output_tokens=int(get("output_tokens") or 0),
                 cache_read_tokens=int(get("cache_read_input_tokens") or 0),
                 cache_creation_tokens=int(get("cache_creation_input_tokens") or 0),
                 turns=int(getattr(message, "num_turns", 0) or 0),
                 seconds=float(getattr(message, "duration_ms", 0) or 0) / 1000.0,
                 session_id=str(getattr(message, "session_id", "") or ""),
                 subtype=str(getattr(message, "subtype", "") or ""), model=model, harness=harness)


@contextmanager
def session(model: str, *, want: harnessing.Want | None = None, offline: bool = True,
            say: Callable[[str], None] = lambda _line: None, **options: Any) -> Iterator[Harness]:
    """Lease ``model`` in the settings it scored best with and yield a :class:`Harness` on it; the server
    goes when the block ends. ``want`` carries port, slots, context, profile and draft settings;
    other options are `ClaudeAgentOptions` fields
    (cwd, allowed_tools, permission_mode, max_turns, system_prompt, mcp_servers, hooks...) and
    ``guard`` is the list of interventions (`poolhouse.guard`) every tool call passes (the built-in
    rails if absent)."""
    from poolhouse.serve import chat_template, leases
    from poolhouse.serve.recent import note
    from poolhouse.serve.serving import served

    want = want or harnessing.Want()
    found = str(hub.located(model, loose=True) or model)
    note(found, by="agent")
    patched = chat_template.written_beside(found)
    config = harnessing.adopted(found, want, patched, say)
    taking = config is not None  # the server up is the one asked for; a second copy beside it is never started for the session
    if config is None:
        leasing = say if leases.already_up(found, want.port) is None else (lambda _line: None)
        config = harnessing.config_for(found, want, leasing)
        if not config.serving.engine and not harnessing.admitted(found, config.serving.context, say,
                                                                 kv=config.serving.cache_type):
            raise ValueError("the model configuration exceeds this device's wired-memory limit")
        if patched is not None:
            leasing("this model's template refuses a system message after the first; serving "
                    f"with one that renders it instead ({patched.name})")
    with served(config, say=say, timeout=900.0, cache_reuse=256, warmup=False,
                        chat_template_file=patched, roam=not taking, keep=want.keep,
                        reason=f"the harness on {Path(found).name}") as base_url:
        alias = alias_of(base_url, found)
        say(f"the harness on {base_url} as {alias!r}")
        guard = options.pop("guard", None)
        agent = Harness(base_url, alias, offline=offline, options=options, guard=guard)
        agent.env = environment(base_url, alias, offline=offline, base={},
                                context=harnessing.window_of(base_url))  # the window the server gives, not Claude Code's guess
        yield agent


def parser(subparsers: Any = None) -> argparse.ArgumentParser:
    description = ("One agentic task through the Claude Agent SDK on a model this machine "
                   "serves, in the settings it scored best with; prints what it said and what it spent.")
    ap = (subparsers.add_parser("ask", help="run one foreground task", description=description)
          if subparsers is not None else argparse.ArgumentParser(prog="poolhouse job ask", description=description))
    ap.add_argument("prompt")
    ap.add_argument("--model", required=True)
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    ap.add_argument("--context", default="", metavar="TOKENS",
                    help="context to serve, such as 32768, 32k or 256k; overrides the profile")
    ap.add_argument("--slots", type=int, default=DEFAULT_SLOTS,
                    help="conversations the server holds at once; one slot gets "
                         "the whole measured cache (default: %(default)s)")
    ap.add_argument("--cwd", default="")
    ap.add_argument("--allow", action="append", default=[], metavar="TOOL",
                    help="a tool to allow without asking; repeatable")
    ap.add_argument("--permission-mode", default=None)
    ap.add_argument("--no-profile", action="store_true")
    ap.add_argument("--draft", default="auto", metavar="HEAD",
                    help="the draft head that guesses tokens ahead for the model to check "
                         "in one pass: 'auto' takes the smallest one on this machine, "
                         "'none' serves without one, or name a head shipped with the "
                         "model (default: %(default)s)")
    ap.add_argument("--online", action="store_true")
    return ap


def main(argv: Sequence[str] | None = None) -> int:
    return ask(parser().parse_args(list(sys.argv[1:] if argv is None else argv)))


def ask(args: argparse.Namespace) -> int:
    """Run the foreground task from the agent command's shared parser."""
    options: dict[str, Any] = {}
    if args.cwd:
        options["cwd"] = args.cwd
    if args.allow:
        options["allowed_tools"] = list(args.allow)
    if args.permission_mode:
        options["permission_mode"] = args.permission_mode
    want = harnessing.Want(port=args.port, slots=args.slots, ctx=parse_ctx(args.context),
                           no_profile=args.no_profile, draft=args.draft)
    with session(args.model, want=want, offline=not args.online, say=say, **options) as agent:
        answer = agent.ask(args.prompt)
    say(answer.text)
    say(f"spent: {answer.spent.said()}")
    return 1 if answer.is_error else 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
