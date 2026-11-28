"""The fence of a test run the launcher makes outside a confined session's box (`isolation.test_run`): its environment and Seatbelt profile.

A box cannot nest a sandbox, bind a loopback port or reach a test node, so the session's tests run outside it, fenced: no credential file or
keychain service is read, nothing is written outside the run's own folder, the test broker's and the shader cache, no connection leaves this
computer, the system is not asked to start a program outside the fence (`WAYS_OUT`) and the GPU is not refused. The environment is an allow-list
(`PASSED`) with a home of the run's own. All else is allowed, signalling this account's processes and the other system services among it.

macOS cannot apply a second sandbox inside one (``sandbox_apply: Operation not permitted``, checked on 26.6), so a test module that applies
Seatbelt itself (`tests/seatbelt-modules.txt` as the stage held it at launch) runs without the profile, reading and writing what this account does.
"""

from __future__ import annotations

import ctypes
import json
import os
import secrets
import sys
from collections.abc import Iterable
from pathlib import Path

from poolhouse import home, secretpaths
from poolhouse.isolation import toolchain
from poolhouse.sandbox.confinement import NAME_FILTER
from poolhouse.sandbox.seatbelt import BINARY

__all__ = ["KEYCHAIN", "PASSED", "WAYS_OUT", "Fence", "environment", "marked", "profile", "tag", "wrapped"]

PASSED = ("PATH", "LANG", "LC_ALL", "LC_CTYPE", "USER", "LOGNAME", "SHELL", "TERM", "PYENV_ROOT", "PYENV_VERSION", "POOLHOUSE_INSTALL_AT_NEED",
          "DEVELOPER_DIR", "SDKROOT")
"""The launcher's variables a run is given, by name: where its programs are, its language, who it runs as, the interpreter a version manager
picks and the developer tools the machine selected. Every other variable it is given is made here."""
KEYCHAIN = ("com.apple.SecurityServer", "com.apple.securityd", "com.apple.securityd.xpc", "com.apple.secd", "com.apple.security.agent",
            "com.apple.security.authhost", "com.apple.security.keychain-circle", "com.apple.security.octagon")
"""The services through which a program reads or unlocks the keychain."""
AGENT_SOCKETS = ("/private/tmp/com.apple.launchd",)
"""Where launchd keeps the sockets of the SSH and other agents."""
WAYS_OUT = ("appleevent-send", "job-creation", "lsopen")
"""The operations that have another program started or driven outside the fence: an Apple event, a job given to launchd, an open by LaunchServices."""


class Fence:
    """The folders of one run: ``root`` holds its copies, its home, its temporary folder and its Poolhouse state, and nothing else is written."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.home, self.temp, self.state = root / "home", root / "tmp", root / "state"
        for each in (self.home, self.temp, self.state, self.state / "cache"):
            each.mkdir(parents=True, exist_ok=True, mode=0o700)
        for place, real in toolchain.installed().items():   # read and run as from the real home; the profile writes none of them
            link = self.home / place
            link.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            if not link.exists() and not link.is_symlink():
                link.symlink_to(real, target_is_directory=True)

    @property
    def slots(self) -> Path:
        """The shared test broker's folder (`scripts/testslots.py`), whose locks a run takes as every test run of this account does."""
        return Path(os.environ.get("DEV_TEST_SLOTS_DIR") or home.user_home() / ".cache" / "dev-test-slots").resolve()


def environment(fence: Fence, copy: Path, marker: str) -> dict[str, str]:
    """The environment of a run in ``copy``: `PASSED` as the launcher has them, the run's own home, temporary folder, Poolhouse state and test
    results and jobs, the shared test broker's folder, the copy's source first on ``PYTHONPATH`` and its environment's programs first on
    ``PATH``. ``marker`` is set in every process of the run, which is one way the launcher knows them (`isolation.test_run`)."""
    out = {name: os.environ[name] for name in PASSED if name in os.environ}
    pyenv = home.user_home() / ".pyenv"
    if "PYENV_ROOT" not in out and pyenv.is_dir():   # its shims look for it under the home, which is the run's own
        out["PYENV_ROOT"] = str(pyenv)
    programs = [os.path.realpath(copy / each / "bin") for each in (".venv", "venv") if (copy / each / "bin").is_dir()]   # a linked one's own path
    out.update({"PATH": os.pathsep.join([*programs, out.get("PATH", os.defpath)]), "HOME": str(fence.home), "TMPDIR": str(fence.temp),
                "POOLHOUSE_HOME": str(fence.state), "POOLHOUSE_CACHE": str(fence.state / "cache"), "DEV_TEST_SLOTS_DIR": str(fence.slots),
                "DEV_TEST_REUSE_DIR": str(fence.root / "test-reuse"),   # else beside the broker's folder, which a run does not write
                "PYTHONPATH": str(copy / "src"), "PYTHONDONTWRITEBYTECODE": "1", "POOLHOUSE_TEST_RUN": marker})
    return out


def _paths(values: Iterable[str]) -> str:
    return " ".join(f"(subpath {json.dumps(each)})" for each in dict.fromkeys(values) if each)


def _credentials() -> list[str]:
    """The real paths of every credential a run may not read."""
    person = home.user_home()
    state = home.home().resolve()
    found = [*(str(person / each) for each in secretpaths.HOME_DIRS), *(str(person / each) for each in secretpaths.NAMES if not each.endswith(".json")),
             *secretpaths.ABSOLUTE, *(str(state / each) for each in secretpaths.STATE_NAMES), *toolchain.tool_credentials()]
    return [os.path.realpath(each) for each in found]


def tag(token: str) -> str:
    """The service a run's profile refuses, by which each of its processes is known (`marked`), whatever it runs: Apple's own programs show no
    other process their environment."""
    return f"com.poolhouse.test-run.{token}"


def marked(pid: int, token: str) -> bool:
    """Whether the process ``pid`` runs under the profile of the runs ``token`` names: the kernel says it refuses that profile's `tag` and
    allows a name of the same shape made up for this question, which no profile can hold. The refusal alone says nothing: every app's own
    sandbox refuses a name it does not know, so it holds of the browser and of the system's agents too."""
    library = ctypes.CDLL("/usr/lib/system/libsystem_sandbox.dylib")
    library.sandbox_check.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int]
    library.sandbox_check.restype = ctypes.c_int

    def answer(name: str) -> int:
        return library.sandbox_check(pid, b"mach-lookup", NAME_FILTER, ctypes.c_char_p(name.encode()))

    return answer(tag(token)) == 1 and answer(tag(f"{token.partition('-')[0]}-{secrets.token_hex(8)}")) == 0


def profile(fence: Fence, token: str, writes: Iterable[str] = ()) -> str:
    """The Seatbelt profile of a fenced run (macOS): everything allowed but what the module's protections name, and the lookup of ``token``'s
    `tag`. ``writes`` are folders a run writes besides its own."""
    written = [str(fence.root.resolve()), str(fence.slots), "/dev", *writes]
    if sys.platform == "darwin" and (cache := os.confstr(65538)):   # _CS_DARWIN_USER_CACHE_DIR: Metal keeps its compiled shaders there
        written.append(os.path.realpath(cache))
    services = " ".join(f"(global-name {json.dumps(each)})" for each in (*KEYCHAIN, tag(token)))
    allowed = " ".join(f"(require-not (subpath {json.dumps(each)}))" for each in dict.fromkeys(written))
    return "\n".join(("(version 1)", "(allow default)",
                      f"(deny file-write* (require-all {allowed}))",
                      f"(deny file-read* {_paths(_credentials())})",
                      f"(deny mach-lookup {services})",
                      f"(deny {' '.join(WAYS_OUT)})",
                      '(deny network-outbound (remote ip "*:*"))', '(allow network-outbound (remote ip "localhost:*"))',
                      f"(deny network-outbound (remote unix-socket {_paths(AGENT_SOCKETS)}))"))


def wrapped(argv: list[str], fence: Fence, token: str) -> list[str]:
    """``argv`` run under the fence's profile, its processes known by ``token``."""
    return [BINARY, "-p", profile(fence, token), *argv]
