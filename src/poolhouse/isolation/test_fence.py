"""The fence of a test run the launcher makes outside a confined session's box (`isolation.test_run`): its environment and Seatbelt profile.

A box cannot nest a sandbox, bind a loopback port or reach a test node, so the session's tests run outside it, fenced: no credential file or
keychain service is read, nothing is written outside the run's own folder (its Rust build folder in it), the test broker's and the shader
cache, no connection leaves this computer, the system is not asked to start a program outside the fence (`WAYS_OUT`) and the GPU is not refused. The environment is an allow-list
(`PASSED`) with a home of the run's own. All else is allowed, signalling this account's processes and the other system services among it.

macOS cannot apply a sandbox inside one, so a run is given a ``sandbox-exec`` of its own (`isolation.test_nest`): the one program the profile
lets start outside it, which applies what it is asked for with every refusal here written after it. Tests that apply sandboxes therefore run
fenced like the rest.
"""

from __future__ import annotations

import ctypes
import json
import os
import re
import secrets
import shutil
import sys
import tempfile
from collections.abc import Iterable
from pathlib import Path

from poolhouse import home, secretpaths
from poolhouse.isolation import test_nest, toolchain
from poolhouse.sandbox import seatbelt
from poolhouse.sandbox.confinement import NAME_FILTER

__all__ = ["KEYCHAIN", "PASSED", "WAYS_OUT", "Fence", "environment", "marked", "profile", "refusals", "tag", "wrapped"]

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
PORTS = ("(deny mach-task-exception-port-set)", "(deny mach-task-special-port-set)",
         "(deny syscall-mig (kernel-mig-routine mach_ports_register task_set_exception_ports thread_set_exception_ports "
         "task_swap_exception_ports thread_swap_exception_ports task_set_special_port))")
"""No port is left on a process for what it starts: the program that starts outside the fence (`test_nest`) would send its task port to an
exception port its caller left on it."""
TOKEN = re.compile(r"[0-9A-Za-z-]{1,128}")
"""A token of a session's runs (its launcher's process id and random digits): nothing a rule or a regular expression of one reads."""


class Fence:
    """The folders of one run: ``root`` holds its copies, its home, its temporary folder and its Poolhouse state, and nothing else is written."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.home, self.temp, self.state = root / "home", root / "tmp", root / "state"
        self.unnested = ""
        """Why the runs have no ``sandbox-exec`` of their own, so that a test applying a sandbox fails; empty while they have one."""
        self._programs: dict[str, Path] = {}
        """The ``sandbox-exec`` built for each token, in a folder of its own that no run writes."""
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

    @property
    def cargo(self) -> Path:
        """The account's Rust build folder, which others execute from and a run never writes: the seed of the run's own (`scripts/testnode.py`)."""
        return Path(os.environ.get("DEV_TEST_CARGO_DIR") or home.account_roots()[0].parent / ".cache" / "test-cargo").resolve()

    def program(self, token: str) -> Path | None:
        """The ``sandbox-exec`` the runs of ``token`` apply their sandboxes with (`test_nest`), built when first asked: the outer one's inside a
        fenced run, whose rules are the ones that hold; None where none can be made (`unnested` says why)."""
        if sys.platform != "darwin":
            return None
        if found := test_nest.outer():
            return found
        if token not in self._programs and not self.unnested:
            folder = Path(os.path.realpath(tempfile.mkdtemp(prefix=f"{self.root.name}-nest-")))
            try:
                if any(folder.is_relative_to(each) for each in _written(self)):
                    raise OSError(f"{folder} is in a folder a run writes")
                rules = test_nest.Rules("\n".join(refusals(self, token)), _unread(), _unwritten(self))
                self._programs[token] = test_nest.build(folder, self.root, rules)
            except OSError as why:
                shutil.rmtree(folder, ignore_errors=True)
                self.unnested = str(why)
        return self._programs.get(token)

    def close(self) -> None:
        """Remove what was built for the runs outside their own folder."""
        for program in self._programs.values():
            shutil.rmtree(program.parent, ignore_errors=True)
        self._programs = {}


def environment(fence: Fence, copy: Path, marker: str) -> dict[str, str]:
    """The environment of a run in ``copy``: `PASSED` as the launcher has them, the run's own home, temporary folder, Poolhouse state and test
    results and jobs, a Rust build folder of its own with the account's as its seed, the shared test broker's folder, the copy's source first
    on ``PYTHONPATH``, its environment's programs first on ``PATH`` and the run's ``sandbox-exec`` (`Fence.program`). ``marker`` is set in
    every process of the run, which is one way the launcher knows them (`isolation.test_run`)."""
    out = {name: os.environ[name] for name in PASSED if name in os.environ}
    pyenv = home.user_home() / ".pyenv"
    if "PYENV_ROOT" not in out and pyenv.is_dir():   # its shims look for it under the home, which is the run's own
        out["PYENV_ROOT"] = str(pyenv)
    programs = [os.path.realpath(copy / each / "bin") for each in (".venv", "venv") if (copy / each / "bin").is_dir()]   # a linked one's own path
    out.update({"PATH": os.pathsep.join([*programs, out.get("PATH", os.defpath)]), "HOME": str(fence.home), "TMPDIR": str(fence.temp),
                "POOLHOUSE_HOME": str(fence.state), "POOLHOUSE_CACHE": str(fence.state / "cache"), "DEV_TEST_SLOTS_DIR": str(fence.slots),
                "DEV_TEST_REUSE_DIR": str(fence.root / "test-reuse"),   # else beside the broker's folder, which a run does not write
                "DEV_TEST_CARGO_DIR": str(fence.root / "cargo"), "DEV_TEST_CARGO_SEED": str(fence.cargo),
                "PYTHONPATH": str(copy / "src"), "PYTHONDONTWRITEBYTECODE": "1", "POOLHOUSE_TEST_RUN": marker,
                "xcrun_nocache": "1"})   # Apple's compiler shims keep a cache in the account's temporary folder, which a run does not write
    if program := fence.program(marker):
        out[test_nest.ENV] = str(program)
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


def _written(fence: Fence, writes: Iterable[str] = ()) -> list[str]:
    """The folders a run writes: its own, the test broker's, the devices, ``writes`` and, on macOS, the one where Metal keeps compiled shaders."""
    written = [str(fence.root.resolve()), str(fence.slots), "/dev", *writes]
    if sys.platform == "darwin" and (cache := os.confstr(65538)):   # _CS_DARWIN_USER_CACHE_DIR
        written.append(os.path.realpath(cache))
    return list(dict.fromkeys(written))


def _unread() -> str:
    """The filters of what a fenced run may not read."""
    return _paths(_credentials())


def _unwritten(fence: Fence, writes: Iterable[str] = ()) -> str:
    """The filter of what a fenced run may not write."""
    allowed = " ".join(f"(require-not (subpath {json.dumps(each)}))" for each in _written(fence, writes))
    return f"(require-all {allowed})"


def refusals(fence: Fence, token: str, writes: Iterable[str] = ()) -> list[str]:
    """What the fence of the runs ``token`` names refuses, as rules that only take away: they hold written after any profile, where the last
    rule wins (`test_nest`). The one rule that allows is a lookup of a made-up name, so that `marked` knows a process under any profile of
    these. ``writes`` are folders a run writes besides its own."""
    if not TOKEN.fullmatch(token):
        raise ValueError("that is no token of a test run")
    services = " ".join(f"(global-name {json.dumps(each)})" for each in (*KEYCHAIN, tag(token)))
    probes = tag(f"{token.partition('-')[0]}-").replace(".", "[.]")
    return [f"(deny file-write* {_unwritten(fence, writes)})",
            f"(deny file-read* {_unread()})",
            f'(allow mach-lookup (global-name-regex #"^{probes}[0-9a-f]+$"))',
            f"(deny mach-lookup {services})",
            f"(deny {' '.join(WAYS_OUT)})",
            *PORTS,
            # one rule that only refuses: the filters in the other order refuse this computer too (checked on 26.6)
            '(deny network-outbound (require-all (require-not (remote ip "localhost:*")) (remote ip "*:*")))',
            f"(deny network-outbound (remote unix-socket {_paths(AGENT_SOCKETS)}))"]


def profile(fence: Fence, token: str, writes: Iterable[str] = (), program: Path | None = None) -> str:
    """The Seatbelt profile of a fenced run (macOS): everything allowed but what `refusals` names, and ``program``, its ``sandbox-exec``,
    started outside it."""
    return "\n".join(("(version 1)", "(allow default)", *refusals(fence, token, writes), *([test_nest.rule(program)] if program else [])))


def wrapped(argv: list[str], fence: Fence, token: str) -> list[str]:
    """``argv`` run under the fence's profile, its processes known by ``token``."""
    return [seatbelt.BINARY, "-p", profile(fence, token, program=fence.program(token)), *argv]
