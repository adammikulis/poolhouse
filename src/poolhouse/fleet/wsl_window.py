"""Windows windows sign into the daemon owned by the selected WSL runtime."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

from poolhouse import runtime
from poolhouse.http import Options, request_json

from . import daemon_control, launch_open, launch_secret, wsl_command
from .runtime_paths import default_root

ERROR = "The selected WSL runtime could not open the Poolhouse window."
ISSUE = ("import json,sys; from pathlib import Path; from poolhouse.fleet.wsl_window import ticket; "
         "print(ticket(Path(sys.argv[1]) if sys.argv[1] else None,int(sys.argv[2]),json.loads(sys.argv[3])))")


def ticket(root: Path | None, port: int, expected: dict) -> str:
    """Issue a UI ticket for the selected runtime's exact owned daemon."""
    chosen = runtime.selected()
    if chosen is None or chosen.python != Path(sys.executable):
        raise wsl_command.WSLError(ERROR)
    root = root or default_root()
    record = daemon_control._record(root, port)
    running = request_json(f"http://127.0.0.1:{port}/health", options=Options(timeout=5))
    if (not isinstance(running, dict) or running.get("commit") != chosen.commit
            or running.get("runtime_prefix_digest") != hashlib.sha256(str(chosen.prefix.resolve()).encode()).hexdigest()
            or not running.get("launcher_control") or running.get("launcher_control") != expected.get("launcher_control")
            or record.get("instance") != running["launcher_control"] or launch_secret.read(root)["port"] != port):
        raise wsl_command.WSLError(ERROR)
    url = launch_open.ticket_url(root)
    if daemon_control._record(root, port).get("instance") != record.get("instance"):
        raise wsl_command.WSLError(ERROR)
    return url


def _locations(arguments: list[str]) -> tuple[list[str], str]:
    environment = []
    for name in ("POOLHOUSE_HOME", "POOLHOUSE_CACHE"):
        if value := os.environ.get(name):
            environment.append(name + "=" + wsl_command.read("wslpath", "-a", "-u", str(Path(value).expanduser().resolve())))
    root = ""
    for index, arg in enumerate(arguments):
        if arg.startswith("--root="):
            root = arg.partition("=")[2]
        elif arg == "--root" and index + 1 < len(arguments):
            root = arguments[index + 1]
    if root and not root.startswith("/"):
        root = wsl_command.read("wslpath", "-a", "-u", str(Path(root).expanduser().resolve()))
    return environment, root


def _launcher(environment: list[str]) -> str:
    launcher = wsl_command.read("env", *environment, "python3", "-I", "-c",
                         "import os;from pathlib import Path;"
                         "print(Path(os.environ.get('POOLHOUSE_HOME') or Path.home()/'.poolhouse')/'bin'/'poolhouse')")
    if not launcher.startswith("/") or "\n" in launcher:
        raise wsl_command.WSLError(ERROR)
    return launcher


def installed() -> bool:
    """Whether WSL holds its canonical installed runtime launcher."""
    environment, _root = _locations([])
    launcher = _launcher(environment)
    return wsl_command.read("env", *environment, "python3", "-I", "-c",
                     "import os,sys;print(int(os.path.isfile(sys.argv[1])))", launcher) == "1"


def selected(environment: list[str] | None = None) -> dict:
    """Return the selected runtime reported by the installed WSL launcher."""
    try:
        environment = environment if environment is not None else _locations([])[0]
        launcher = _launcher(environment)
        status = json.loads(wsl_command.read("env", *environment, launcher, "runtime", "status", "--json"))
        if (not isinstance(status, dict) or status.get("healthy") is not True
                or not isinstance(status.get("prefix"), str) or not status["prefix"].startswith("/")
                or not isinstance(status.get("selected"), str) or not runtime.COMMIT.fullmatch(status["selected"])):
            raise ValueError("no selected runtime")
        return status
    except (OSError, ValueError, subprocess.SubprocessError, wsl_command.WSLError):
        raise wsl_command.WSLError(ERROR) from None


def page_url(port: int, arguments: list[str], running: dict) -> str:
    """Return the exact loopback UI ticket issued inside the selected WSL runtime."""
    try:
        if type(port) is not int or not 0 < port < 65536:
            raise ValueError("invalid port")
        environment, root = _locations(arguments)
        status = selected(environment)
        url = wsl_command.read("env", *environment, status["prefix"] + "/bin/python", "-I", "-c", ISSUE,
                        root, str(port), json.dumps({"launcher_control": running.get("launcher_control")}))
        if not re.fullmatch(rf"http://127\.0\.0\.1:{port}/ui/\?launch_ticket=[A-Za-z0-9_-]+", url):
            raise ValueError("invalid window address")
        return url
    except (OSError, ValueError, subprocess.SubprocessError, wsl_command.WSLError):
        raise wsl_command.WSLError(ERROR) from None
