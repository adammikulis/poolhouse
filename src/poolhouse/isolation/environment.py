"""The environment a confined harness runs with: a closed allow-list, never a copy of the launcher's own.

A variable the table does not name does not exist for any harness, whatever the caller's environment, a project file or a grant holds
(docs/design-isolated-launcher.md, 3.4). A toolchain grant contributes entries of ``PATH`` and no variable.
"""

from __future__ import annotations

import os
import platform
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from poolhouse import testentry
from poolhouse.isolation.serving import IDLE_SECONDS
from poolhouse.isolation.spec import HARNESSES
from poolhouse.loopback_window import ENV as WINDOW_PORTS
from poolhouse.sandbox.policies import SYSTEM_ROOT

__all__ = ["ALWAYS", "BOX_WALL_DEFAULT_S", "BOX_WALL_MAX_S", "BY_HARNESS", "DERIVED", "INTERACTIVE", "MODEL_VARS", "OFFLINE", "SHELL", "SHELL_BOUNDS",
           "SHELL_DEFAULT_S", "SHELL_MAX_S", "WINDOW", "Inputs", "allowed", "environment"]

SHELL = "/bin/zsh" if Path("/bin/zsh").exists() else "/bin/bash"
"""The shell a harness runs its commands in: the system's, which every confinement reads and runs. zsh where there is one, since it passes over a
startup file the profile does not read without a word."""
SHELL_DEFAULT_S = IDLE_SECONDS
"""Seconds an agent's shell command may be silent (print no byte and use no processor time) when it names no timeout, and the least any timeout gives
it: the project's one request timeout (`serving.IDLE_SECONDS`). It is a limit of silence only: no length of time ends a command that prints or
works."""
SHELL_MAX_S = 600.0
"""The largest silence limit a model may ask for with a command's `timeout` (an agent's shell): a longer one is given this. It
limits nothing else: no length of a command, no check, no follow of a test run."""
BOX_WALL_DEFAULT_S = IDLE_SECONDS
BOX_WALL_MAX_S = 600.0
"""Claude Code's own limits on the length of a command of a confined session, in wall-clock seconds and not of silence: it ends a command at the
default unless the command asks for another and never lets one go past the most, whatever it prints (it has no setting that waits on output).
They are set here so that a program of the box that waits on a long run knows them (`isolation.test_run.FOLLOW`). The default is also the wall
limit of the probe that proves a box (`isolation.preflight`)."""
SHELL_BOUNDS = {
    "CLAUDE_CODE_DISABLE_BACKGROUND_TASKS": "1",
    "BASH_DEFAULT_TIMEOUT_MS": str(int(BOX_WALL_DEFAULT_S * 1000)),
    "BASH_MAX_TIMEOUT_MS": str(int(BOX_WALL_MAX_S * 1000)),
}
"""How Claude Code runs a shell command: in the turn that asked for it, never in the background, and ended at its wall-clock limit
(`BOX_WALL_DEFAULT_S`, `BOX_WALL_MAX_S`), not for silence."""
OUTPUT_CAP = "BASH_MAX_OUTPUT_LENGTH"
"""The characters of one command's output the model is given: the served window's count of tokens, so at the four bytes a token the session
bridge allows a frame it is about a quarter of the window, and one command cannot fill it."""

WINDOWS = os.name == "nt"
WINDOWS_HOME = ("USERPROFILE", "APPDATA", "LOCALAPPDATA", "TEMP", "TMP")
"""Windows: the variables that name the account's own folders, each set to one of the agent home."""
WINDOWS_MACHINE = ("SystemRoot", "SystemDrive", "windir", "ComSpec", "PATHEXT", "ProgramData", "ProgramFiles", "NUMBER_OF_PROCESSORS",
                   "PROCESSOR_ARCHITECTURE")
"""Windows: what programs there need to start at all, each a fact of the machine."""
ALWAYS = (("PATH", "HOME", "TMPDIR", "LANG", "POOLHOUSE_AGENT", "PYTHONDONTWRITEBYTECODE", "GIT_CONFIG_NOSYSTEM", *WINDOWS_HOME, *WINDOWS_MACHINE)
          if WINDOWS else ("PATH", "HOME", "TMPDIR", "TMPPREFIX", "SHELL", "LANG", "POOLHOUSE_AGENT", "PYTHONDONTWRITEBYTECODE", "GIT_CONFIG_NOSYSTEM"))
"""Set for every harness. ``POOLHOUSE_AGENT`` marks the tools the harness runs; no person check relies on it (3.5). ``GIT_CONFIG_NOSYSTEM``
keeps git from the system's configuration: Homebrew's lies in its `etc`, which no session reads, and git ends with an error when it cannot."""
TESTS = testentry.BOX
DERIVED = ("PYTHONPATH", WINDOW_PORTS, TESTS)
"""Set only where the launcher derives the value from what it made, and never from anyone's environment: ``PYTHONPATH`` names the launch's own
``sitecustomize`` and the working copy's source ahead of a linked environment's installed packages, the next the box's window of ports, and
``POOLHOUSE_TESTS`` the command that has the launcher run a test command outside the box (`isolation.test_run`)."""
INTERACTIVE = ("TERM", "COLORTERM", "NO_COLOR")
"""Taken from the person's terminal, and only in an interactive launch."""
MODEL_VARS = ("ANTHROPIC_MODEL", "ANTHROPIC_DEFAULT_MODEL", "ANTHROPIC_DEFAULT_OPUS_MODEL", "ANTHROPIC_DEFAULT_SONNET_MODEL",
              "ANTHROPIC_DEFAULT_HAIKU_MODEL", "ANTHROPIC_DEFAULT_FABLE_MODEL", "CLAUDE_CODE_SUBAGENT_MODEL")
"""Each names the one model the bridge serves."""
OFFLINE = {
    "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
    "CLAUDE_CODE_DISABLE_1M_CONTEXT": "1",
    "CLAUDE_CODE_DISABLE_ADAPTIVE_THINKING": "1",
    "CLAUDE_CODE_DISABLE_EXPERIMENTAL_BETAS": "1",
    "CLAUDE_CODE_SKIP_FAST_MODE_ORG_CHECK": "1",
    "CLAUDE_CODE_ATTRIBUTION_HEADER": "0",
    "DISABLE_TELEMETRY": "1",
}
"""What keeps Claude Code from calling out to anything but the bridge. The attribution header is a line at the start of the system
prompt that changes with every request, so a local server's prompt cache never matched past it: without it a second session on the same
server reuses the first one's prompt."""
WINDOW = ("CLAUDE_CODE_MAX_CONTEXT_TOKENS", "CLAUDE_CODE_AUTO_COMPACT_WINDOW")
CALLER_SET = ("CLAUDE_CODE_EXTRA_BODY", "CLAUDE_CODE_EFFORT_LEVEL")
"""Passed on only where the caller sets them."""
MIN_COMPACT_WINDOW = 100000
"""The window from which Claude Code is told to compact; the value `claude.MIN_COMPACT_WINDOW` carries today."""
CODEX_KEY = "POOLHOUSE_API_KEY"
OPENCODE_OFFLINE = {"OPENCODE_DISABLE_AUTOUPDATE": "true", "OPENCODE_DISABLE_MODELS_FETCH": "true", "OPENCODE_DISABLE_CLAUDE_CODE": "true",
                    "OPENCODE_DISABLE_FILEWATCHER": "true", "OPENCODE_DISABLE_PROJECT_CONFIG": "true"}
"""What keeps OpenCode from calling out to anything but the bridge, from reading the person's Claude Code files, and from taking the project's own
OpenCode configuration and plugins, which would replace the permissions and the plugin the launcher gives it."""

WINDOWS_SHELL = ("CLAUDE_CODE_USE_POWERSHELL_TOOL", "CLAUDE_CODE_DISABLE_WINDOWS_SHELL_LAUNCHER")
"""How Claude Code runs a command in a Windows box: with PowerShell (the bash that git ships does not start there), and started by itself. The
``cmd.exe`` it otherwise puts in front faults in an AppContainer once its command ends, and every command then reads as ``Exit code 5``."""

BY_HARNESS: dict[str, tuple[str, ...]] = {
    "claude": ("CLAUDE_CONFIG_DIR", "CLAUDE_CODE_TMPDIR", "ANTHROPIC_BASE_URL", "ANTHROPIC_AUTH_TOKEN", *MODEL_VARS, *OFFLINE,
               *WINDOW, *CALLER_SET, *SHELL_BOUNDS, OUTPUT_CAP, *(WINDOWS_SHELL if WINDOWS else ())),
    "codex": ("CODEX_HOME", CODEX_KEY),
    "pi": ("PI_CODING_AGENT_DIR", "PI_OFFLINE", "POOLHOUSE_NONINTERACTIVE"),
    "opencode": ("OPENCODE_CONFIG", "OPENCODE_PASSWORD", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME", "XDG_STATE_HOME", *OPENCODE_OFFLINE),
}
"""The variables a harness has besides the always set: the closed table of 3.4."""


@dataclass(frozen=True, slots=True)
class Inputs:
    """What the launcher knows when it builds the environment: the agent home, the directories of ``PATH``, the bridge and its token."""

    harness: str
    home: str
    path: Sequence[str] = ()
    base_url: str = ""
    token: str = ""
    alias: str = ""
    context: int = 0
    interactive: bool = False
    terminal: Mapping[str, str] = field(default_factory=dict)
    extras: Mapping[str, str] = field(default_factory=dict)
    sources: Sequence[str] = ()
    """The folders Python of the box imports from first: the launch's `sitecustomize` and the working copy (`environments.sources`)."""
    window: str = ""
    """The setting of the box's window of loopback ports (`isolation.ports.PortBridge.setting`)."""
    temp: str = ""
    """The session's ``TMPDIR`` (`Spec.temp`); empty where the agent home's holds the temporary files."""
    tests: str = ""
    """The client's command line, as JSON, to which a test command is appended to have the launcher run it outside the box; empty for none."""


def allowed(harness: str, interactive: bool = False) -> frozenset[str]:
    """Every variable name a launch of ``harness`` may have; a name outside it never reaches the process."""
    if harness not in HARNESSES:
        raise ValueError(f"no coding harness called {harness}")
    return frozenset((*ALWAYS, *DERIVED, *(INTERACTIVE if interactive else ()), *BY_HARNESS[harness]))


def _claude(inputs: Inputs) -> dict[str, str]:
    home = inputs.home
    out = {"CLAUDE_CONFIG_DIR": str(Path(home) / ".claude-config"), "CLAUDE_CODE_TMPDIR": str(Path(home) / "tmp"),
           "ANTHROPIC_BASE_URL": inputs.base_url.rstrip("/"), "ANTHROPIC_AUTH_TOKEN": inputs.token, **OFFLINE, **SHELL_BOUNDS}
    out.update(dict.fromkeys(MODEL_VARS, inputs.alias))
    if inputs.context:
        out[OUTPUT_CAP] = str(int(inputs.context))
        out[WINDOW[0]] = str(int(inputs.context))
        if inputs.context >= MIN_COMPACT_WINDOW:
            out[WINDOW[1]] = str(int(inputs.context))
    out.update({name: inputs.extras[name] for name in CALLER_SET if inputs.extras.get(name)})
    if WINDOWS:
        out.update(dict.fromkeys(WINDOWS_SHELL, "1"))
    return out


def _codex(inputs: Inputs) -> dict[str, str]:
    return {"CODEX_HOME": str(Path(inputs.home) / ".codex-home"), CODEX_KEY: inputs.token}


def _pi(inputs: Inputs) -> dict[str, str]:
    return {"PI_CODING_AGENT_DIR": str(Path(inputs.home) / ".pi-config"), "PI_OFFLINE": "1", "POOLHOUSE_NONINTERACTIVE": "1"}


def _opencode(inputs: Inputs) -> dict[str, str]:
    config = Path(inputs.home) / ".opencode-config"
    return {"OPENCODE_CONFIG": str(config / "opencode.json"), "OPENCODE_PASSWORD": inputs.token, "XDG_CONFIG_HOME": str(config),
            "XDG_DATA_HOME": str(Path(inputs.home) / "data"), "XDG_CACHE_HOME": str(Path(inputs.home) / "cache"), "XDG_STATE_HOME": str(Path(inputs.home) / "state"), **OPENCODE_OFFLINE}


def _windows(home: str, temporary: str) -> dict[str, str]:
    """The Windows variables: the account's folders moved into the agent home, and the machine's own facts, which are not the person's."""
    system = SYSTEM_ROOT
    drive = os.path.splitdrive(system)[0]
    return {"USERPROFILE": home, "APPDATA": str(Path(home) / "AppData" / "Roaming"), "LOCALAPPDATA": str(Path(home) / "AppData" / "Local"),
            "TEMP": temporary, "TMP": temporary, "SystemRoot": system, "SystemDrive": drive, "windir": system, "ComSpec": rf"{system}\System32\cmd.exe",
            "PATHEXT": ".COM;.EXE;.BAT;.CMD", "ProgramData": rf"{drive}\ProgramData", "ProgramFiles": rf"{drive}\Program Files",
            "NUMBER_OF_PROCESSORS": str(os.cpu_count() or 1), "PROCESSOR_ARCHITECTURE": platform.machine() or "AMD64"}


def environment(inputs: Inputs) -> dict[str, str]:
    """The environment of a launch: the always set, the terminal names of an interactive launch and the harness's own table. Nothing is
    read from the process environment, so no variable of the launcher, the person's shell or a project reaches the harness."""
    names = allowed(inputs.harness, inputs.interactive)
    temporary = inputs.temp or str(Path(inputs.home) / "tmp")
    made = {"PATH": os.pathsep.join(inputs.path), "HOME": inputs.home, "TMPDIR": temporary, "SHELL": SHELL,
            "TMPPREFIX": str(Path(temporary) / "zsh"),   # zsh makes its here-documents beside this name, in the shared /tmp unless told
            "LANG": "en_US.UTF-8", "POOLHOUSE_AGENT": "1", "PYTHONDONTWRITEBYTECODE": "1", "GIT_CONFIG_NOSYSTEM": "1"}
    if WINDOWS:
        made.update(_windows(inputs.home, temporary))
    if inputs.sources:
        made["PYTHONPATH"] = os.pathsep.join(inputs.sources)
    if inputs.window:
        made[WINDOW_PORTS] = inputs.window
    if inputs.tests:
        made[TESTS] = inputs.tests
    if inputs.interactive:
        made.update({name: inputs.terminal[name] for name in INTERACTIVE if inputs.terminal.get(name)})
    made.update({"claude": _claude, "codex": _codex, "pi": _pi, "opencode": _opencode}[inputs.harness](inputs))
    return {name: value for name, value in made.items() if name in names}
