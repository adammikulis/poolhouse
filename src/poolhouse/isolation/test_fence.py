"""The fence of a test run the launcher makes outside a confined session's box (`isolation.test_run`): its environment and Seatbelt profile.

A box cannot nest a sandbox, bind a loopback port or reach a test node, so the session's tests run outside it, fenced, each run in a folder of its
own (`Fence`). `refusals` says what is refused: reading in a private tree (the homes among them) what the run does not need, credentials, writes
outside the run's folders, anything of another process (its arguments, environment, files and memory), other computers, Unix sockets outside the
run, preferences, the pasteboard, signals outside the run and programs started outside the fence (`WAYS_OUT`); all else is allowed, the GPU
among it. The environment is an allow-list (`PASSED`). ``ps``, which only runs as root, starts in no sandbox and so not in a run, which asks
the system about its own processes itself (as `psutil` does).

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
import stat
import sys
import tempfile
from collections.abc import Iterable
from pathlib import Path

from poolhouse import accountroots, home, secretpaths, testentry
from poolhouse.isolation import test_nest, test_site, toolchain
from poolhouse.isolation.profile import interpreter_reads
from poolhouse.sandbox import denial_log, seatbelt, seatbelt_open
from poolhouse.sandbox.confinement import NAME_FILTER

__all__ = ["KEYCHAIN", "PASSED", "SERVICES", "WAYS_OUT", "Fence", "environment", "marked", "profile", "refusals", "tag", "wrapped"]

SERVERS = ("POOLHOUSE_TEST_LLAMA_SERVER", "LLAMA_CPP_SERVER")
MODELS = ("HF_HOME", "HF_HUB_CACHE", "POOLHOUSE_TEST_GGUF", *SERVERS)
"""The variables that say where this computer keeps the models and the server real-model tests load: a run reads them and writes none."""
PASSED = ("PATH", "LANG", "LC_ALL", "LC_CTYPE", "USER", "LOGNAME", "SHELL", "TERM", "PYENV_ROOT", "PYENV_VERSION", "POOLHOUSE_INSTALL_AT_NEED",
          "DEVELOPER_DIR", "SDKROOT", *MODELS)
"""The launcher's variables a run is given, by name: where its programs and models are, its language, who it runs as, the interpreter a version
manager picks and the developer tools the machine selected. Every other variable it is given is made here."""
KEYCHAIN = ("com.apple.SecurityServer", "com.apple.securityd", "com.apple.securityd.xpc", "com.apple.secd", "com.apple.security.agent",
            "com.apple.security.authhost", "com.apple.security.keychain-circle", "com.apple.security.octagon")
"""The services through which a program reads or unlocks the keychain."""
SERVICES = ("com.apple.pasteboard.1", "com.apple.sysmond")
"""The other services a run does not reach: the pasteboard, which holds what the person copied, and the one that tells any program of every
process and its arguments (`pgrep`)."""
SHARED_TMP = "/private/tmp"
LOG_LOCKS = ("/private/tmp/poolhouse-seatbelt-log.gate", "/private/tmp/poolhouse-seatbelt-log.lock")
"""The two files every test run of the computer locks around reading the Seatbelt log (`tests/sandbox_kit.py`): taken, never read."""
OTHERS = "(require-all (require-not (target self)) (require-not (target same-sandbox)) (require-not (target children)))"
"""Every process but the run's own: those under its profile and those it started, one it put under a sandbox of a test's among them."""
TOLD = ("process-info-codesignature", "process-info-dirtycontrol", "process-info-ledger", "process-info-pidfdinfo",
        "process-info-pidfileportinfo", "process-info-pidinfo", "process-info-rusage", "process-info-setcontrol")
"""Each operation of macOS on one process, by name: all of the `process-info*` family but the list of process numbers, which names no
process, so that refusing the family would keep a run from following its own children. Named, each one also outlives a rule of a test's on
the family."""
CARGO_CACHES = (".cargo/registry", ".cargo/git", ".cargo/.package-cache", ".cargo/.package-cache-mutate", ".cargo/.global-cache")
"""Under a home, the crates Cargo fetched and the locks it takes around them, which a build with no network reads. Not its credentials."""
HF_TOKENS = ("token", "stored_tokens")
"""The files of a Hugging Face home that hold its token, wherever ``HF_HOME`` puts it."""
SHADER_CACHES = ("com.apple.metal", "com.apple.metalfe")
"""The folders, in the account's cache folder or in a program's folder of it, where Metal keeps the shaders it compiled."""
WAYS_OUT = ("appleevent-send", "job-creation", "lsopen")
"""The operations that have another program started or driven outside the fence: an Apple event, a job given to launchd, an open by LaunchServices."""
PORTS = ("(deny mach-task-exception-port-set)", "(deny mach-task-special-port-set)",
         "(deny syscall-mig (kernel-mig-routine mach_ports_register task_set_exception_ports thread_set_exception_ports "
         "task_swap_exception_ports thread_swap_exception_ports task_set_special_port))")
"""No port is left on a process for what it starts: the program that starts outside the fence (`test_nest`) would send its task port to an
exception port its caller left on it."""
TAG = re.compile(r"(?:r[0-9a-f]{6}){1,4}")
"""A run's tag, or those of the runs around it and its own."""
TOKEN = re.compile(r"[0-9A-Za-z-]{1,128}")
"""A token of a session's runs (its launcher's process id and random digits): nothing a rule or a regular expression of one reads."""


def _tagged_folders() -> tuple[str, ...]:
    """The folders in which a run writes names carrying its tag: the shared temporary folder and the account's own."""
    account = toolchain.user_temporary()
    return (SHARED_TMP, *((account,) if account else ()))


def remove_tagged(tag: str) -> None:
    """Remove every name in the shared temporary folder that carries ``tag``, which a run's names alone do."""
    if not TAG.fullmatch(tag):
        raise ValueError("that is no tag of a test run")
    for each in (found for folder in _tagged_folders() for found in Path(folder).glob(f"*{tag}*")):
        if each.is_dir() and not each.is_symlink():
            shutil.rmtree(each, ignore_errors=True)
        else:
            each.unlink(missing_ok=True)


class Fence:
    """The folders of one run: ``root`` holds its copy, its home, its Poolhouse state and its results, and with its temporary folder is all it
    writes of its own. Each run has one, made where no run writes (`isolation.test_run`), so no run writes another's."""

    def __init__(self, root: Path, programs: Path | None = None, reads: Iterable[str] = (), slots: Path | None = None) -> None:
        root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.root = Path(os.path.realpath(root))
        self.programs = programs
        """The folder its ``sandbox-exec`` is built in (`program`), which no run writes; the launcher's temporary folder where None."""
        self.reads = tuple(reads)
        """What the launcher gives the run to read beside what every run needs (`_needed`): the environments linked into its copy and the
        folders its session was granted."""
        self.home, self.state, self.site = self.root / "home", self.root / "state", self.root / "site"
        self.tag = f"{os.environ.get(test_site.TAG_ENV, '') if test_nest.outer() else ''}r{secrets.token_hex(3)}"
        """What every name this run makes in the shared temporary folder carries, which no other process's does. A fenced run inside a fenced
        run carries the outer one's too, whose rules hold what it starts."""
        if sys.platform == "darwin":   # short, since a Unix socket's path has a small limit and tests make theirs in it
            self.temp = Path(os.path.realpath(tempfile.mkdtemp(prefix=f"pt{os.getpid()}-{self.tag}-", dir=SHARED_TMP)))
        else:
            self.temp = self.root / "tmp"
            self.temp.mkdir(exist_ok=True, mode=0o700)
        """The run's temporary folder."""
        shared = slots or Path(os.environ.get("DEV_TEST_SLOTS_DIR") or home.user_home() / ".cache" / "dev-test-slots")
        """``slots`` is the broker's folder of a run that must not share the account's: a received run takes its own."""
        if slots:
            slots.mkdir(parents=True, exist_ok=True)
        shared.mkdir(parents=True, exist_ok=True, mode=0o700)   # made here, so that no run makes it, a link among what it could make
        self.slots = Path(os.path.realpath(shared))
        """The shared test broker's folder (`scripts/testslots.py`), whose locks a run takes as every test run of this account does."""
        self._pinned = {each: _identity(each) for each in (self.root, self.temp, self.slots)}
        """The folders a run writes, each as it was before any run could change it: resolved once, never again (`checked`)."""
        self.unnested = ""
        """Why the runs have no ``sandbox-exec`` of their own, so that a test applying a sandbox fails; empty while they have one."""
        self._programs: dict[str, Path] = {}
        """The ``sandbox-exec`` built for each token, in a folder of its own that no run writes."""
        for each in (self.home, self.state, self.state / "cache", self.site):
            each.mkdir(parents=True, exist_ok=True, mode=0o700)
        (self.site / "sitecustomize.py").write_text(Path(test_site.__file__).read_text(encoding="utf-8"), encoding="utf-8")
        for place, real in toolchain.installed().items():   # read and run as from the real home; the profile writes none of them
            link = self.home / place
            link.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            if not link.exists() and not link.is_symlink():
                link.symlink_to(real, target_is_directory=True)

    def checked(self) -> None:
        """Raise `OSError` unless every folder a run writes is still the plain folder it was pinned as (`_pinned`): a run that moved one and
        put a link or another folder in its place would otherwise have the next profile allow what is there."""
        for each, was in self._pinned.items():
            if _identity(each) != was:
                raise OSError(f"{each}, a folder a test run writes, was replaced since the run began")

    @property
    def cargo(self) -> Path:
        """The account's Rust build folder, which others execute from and a run never writes: the seed of the run's own (`scripts/testnode.py`)."""
        return Path(os.environ.get("DEV_TEST_CARGO_DIR") or accountroots.account_roots()[0].parent / ".cache" / "test-cargo").resolve()

    def program(self, token: str) -> Path | None:
        """The ``sandbox-exec`` the runs of ``token`` apply their sandboxes with (`test_nest`), built when first asked: the outer one's inside a
        fenced run, whose rules are the ones that hold; None where none can be made (`unnested` says why)."""
        if sys.platform != "darwin":
            return None
        if found := test_nest.outer():
            return found
        if token not in self._programs and not self.unnested:
            folder = Path(os.path.realpath(tempfile.mkdtemp(prefix=f"{self.root.name}-nest-", dir=self.programs)))
            try:
                if any(folder.is_relative_to(each) for each in _written(self)):
                    raise OSError(f"{folder} is in a folder a run writes")
                rules = test_nest.Rules("\n".join(refusals(self, token)), _unread(self), _unwritten(self), _paths(_credentials()),
                                        denial_log.PREDICATE)
                self._programs[token] = test_nest.build(folder, (self.root, self.temp), rules)
            except OSError as why:
                shutil.rmtree(folder, ignore_errors=True)
                self.unnested = str(why)
        return self._programs.get(token)

    def close(self) -> None:
        """Remove what was made for the runs outside their own folder: their programs, their temporary folder and every name carrying their
        tag in the shared temporary folder."""
        for program in self._programs.values():
            shutil.rmtree(program.parent, ignore_errors=True)
        self._programs = {}
        if sys.platform == "darwin":
            remove_tagged(self.tag)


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
                "PYTHONPATH": os.pathsep.join((str(fence.site), str(copy / "src"))), "PYTHONDONTWRITEBYTECODE": "1", "POOLHOUSE_TEST_RUN": marker,
                test_site.TAG_ENV: fence.tag,
                "CFFIXED_USER_HOME": str(fence.home),   # the home Apple's frameworks and a browser take, whatever the account's is
                "MAC_CHROMIUM_TMPDIR": str(fence.temp),   # else a Chromium browser makes its socket folder in the account's temporary folder
                "xcrun_nocache": "1",   # Apple's compiler shims keep a cache in the account's temporary folder, which a run does not write
                "GIT_CONFIG_NOSYSTEM": "1"})   # a package manager's git reads its system settings in a folder no run reads, and ends there
    if "DEVELOPER_DIR" not in out and (Path(toolchain.COMMAND_LINE_TOOLS) / "usr/bin/clang").is_file():
        # Apple's shims (`cc`, `clang`, `ld`, `xcrun`) ask the developer tools' selector at every call, and where it cannot write its cache (a
        # run does not write the account's temporary folder) each ask takes two to three seconds: a Rust build runs them hundreds of times.
        # Asked for the command line tools' folder, they run its programs at once (0.01 to 0.15 s, checked on 26.6)
        out["DEVELOPER_DIR"] = toolchain.COMMAND_LINE_TOOLS
    if program := fence.program(marker):
        out[test_nest.ENV] = str(program)
    return out


def _paths(values: Iterable[str]) -> str:
    return " ".join(f"(subpath {json.dumps(each)})" for each in dict.fromkeys(values) if each)


def _homes() -> tuple[Path, ...]:
    """The account's home as ``HOME`` names it and as the password database does, which a moved ``HOME`` does not change."""
    return tuple(dict.fromkeys(Path(os.path.realpath(each)) for each in (home.user_home(), accountroots.account_roots()[0].parent)))


def _credentials() -> list[str]:
    """The real paths of every credential a run may not read, nor look at, wherever it lies: in a tree it otherwise reads among them."""
    state = home.home().resolve()
    homes = _homes()
    found = [*(str(person / each) for person in homes for each in secretpaths.HOME_DIRS),
             *(str(person / each) for person in homes for each in secretpaths.NAMES if not each.endswith(".json")), *secretpaths.ABSOLUTE,
             *(str(state / each) for each in secretpaths.STATE_NAMES), *(each for person in homes for each in toolchain.tool_credentials(person)),
             *(str(Path(os.environ["HF_HOME"]).expanduser() / each) for each in HF_TOKENS if os.environ.get("HF_HOME"))]
    return list(dict.fromkeys(os.path.realpath(each) for each in found))


def _needed(fence: Fence, writes: Iterable[str] = ()) -> list[str]:
    """What of the private trees a run reads: what it writes, what the launcher gave it (`Fence.reads`), the launcher's interpreter, this
    package where the launcher runs it from a source checkout (a run is started as ``-m poolhouse.cli``, `testentry.source_reads`) and this
    computer's toolchains (as a session's box reads them), the crates and the node's build it starts from, and where the models and the server
    real-model tests load are (`MODELS`). A tree that holds a home is given to no run, whoever named it."""
    homes = _homes()
    named = [Path(os.environ[name]).expanduser() for name in MODELS if os.environ.get(name)]
    beside = [Path(os.environ[name]).expanduser().parent for name in SERVERS if os.environ.get(name)]   # a server's libraries
    found = [fence.cargo, *fence.reads, *interpreter_reads(), *testentry.source_reads(), *toolchain.system_toolchain(), *toolchain.interpreter_trees(),
             *(real for person in homes for real in toolchain.installed(person).values()),
             *(person / each for person in homes for each in CARGO_CACHES), *named, *beside]
    real = (Path(os.path.realpath(each)) for each in found)
    given = (str(each) for each in real if not any(each == person or each in person.parents for person in homes))
    return list(dict.fromkeys([*_written(fence, writes), *given]))


def _private(fence: Fence, writes: Iterable[str] = ()) -> str:
    """The filter of what a run reads nothing in: every private tree (`toolchain.private_trees`: the homes, other volumes, other programs'
    temporary and cache files, the keychains, Poolhouse's state) but what it needs (`_needed`), the system's settings its programs end
    without, the names it makes in the shared temporary folders, the shaders Metal compiled and the list of those folders' names, by which a
    run finds its own to remove."""
    hidden = _paths([*toolchain.private_trees(), *(str(each) for each in _homes())])
    settings, _ = toolchain.system_settings()
    listed = (*settings, *_tagged_folders())
    shown = [_paths(_needed(fence, writes)), *(f"(literal {json.dumps(each)})" for each in listed), *_own_names(fence)]
    return f"(require-all (require-any {hidden}) (require-not (require-any {' '.join(shown)})))"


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


def _identity(folder: Path) -> tuple[int, int] | None:
    """The device and inode of ``folder`` where it is a folder itself, not through a link; None for anything else."""
    try:
        found = os.lstat(folder)
    except OSError:
        return None
    return (found.st_dev, found.st_ino) if stat.S_ISDIR(found.st_mode) else None


def _written(fence: Fence, writes: Iterable[str] = ()) -> list[str]:
    """The folders and files a run writes: its own, the test broker's, the devices, ``writes`` and, on macOS, its temporary folder and the
    Seatbelt log's lock files."""
    written = [str(fence.root), str(fence.slots), "/dev", *writes]
    if sys.platform == "darwin":
        written += [str(fence.temp), *LOG_LOCKS]
    return list(dict.fromkeys(written))


def _shader_caches() -> str:
    """A regular expression of where Metal keeps compiled shaders in the account's cache folder, which is all of it a run writes; empty off
    macOS."""
    cache = os.confstr(65538) if sys.platform == "darwin" else ""   # _CS_DARWIN_USER_CACHE_DIR
    if not cache:
        return ""
    names = "|".join(re.escape(each) for each in SHADER_CACHES)
    return f"^{re.escape(os.path.realpath(cache))}/([^/]+/)?({names})(/|$)"


def _own_names(fence: Fence) -> list[str]:
    """The filters of what a run reads and writes outside its folders: the names in the shared temporary folders that carry its tag and, on
    macOS, the shaders Metal compiled."""
    tagged = [f'(regex #"^{re.escape(each)}/[^/]*{fence.tag}")' for each in _tagged_folders()]
    return [*tagged, *([f'(regex #"{caches}")'] if (caches := _shader_caches()) else [])]


def _unread(fence: Fence, writes: Iterable[str] = ()) -> str:
    """The filter of what a fenced run may not read."""
    return f"(require-any {_private(fence, writes)} {_paths(_credentials())})"


def _unwritten(fence: Fence, writes: Iterable[str] = ()) -> str:
    """The filter of what a fenced run may not write."""
    allowed = [*(f"(subpath {json.dumps(each)})" for each in _written(fence, writes)), *_own_names(fence)]
    entries = " ".join(f"(literal {json.dumps(str(each))})" for each in (fence.root, fence.temp, fence.slots))   # never moved or replaced
    return f"(require-any (require-all {' '.join(f'(require-not {each})' for each in allowed)}) {entries})"


def _sockets(fence: Fence, writes: Iterable[str] = ()) -> str:
    """The rule that refuses a connection to a Unix socket anywhere but in the folders the run writes (`_written`): an SSH agent's, Docker's,
    the name resolver's and every other service of the account or the system are not reached. The names the run makes in the shared
    temporary folders (`_own_names`) are its own folders too: a test's node serves on a socket in one of them."""
    places = [f"^{re.escape(each)}(/|$)" for each in _written(fence, writes)]
    places += [f"^{re.escape(each)}/[^/]*{fence.tag}[^/]*(/|$)" for each in _tagged_folders()]
    own = " ".join(f'(require-not (remote unix-socket (path-regex #"{each}")))' for each in places)
    return f"(deny network-outbound (require-all (remote unix-socket) {own}))"


def refusals(fence: Fence, token: str, writes: Iterable[str] = ()) -> list[str]:
    """What the fence of the runs ``token`` names refuses, as rules that only take away: they hold written after any profile, where the last
    rule wins (`test_nest`). The one rule that allows is a lookup of a made-up name, so that `marked` knows a process under any profile of
    these. ``writes`` are folders a run writes besides its own."""
    if not TOKEN.fullmatch(token):
        raise ValueError("that is no token of a test run")
    fence.checked()
    services = " ".join(f"(global-name {json.dumps(each)})" for each in (*KEYCHAIN, *SERVICES, tag(token)))
    settings = " ".join(f"(require-not (preference-domain {json.dumps(each)}))" for each in seatbelt_open.PREFERENCES)
    probes = tag(f"{token.partition('-')[0]}-").replace(".", "[.]")
    return [f"(deny file-write* {_unwritten(fence, writes)})",
            f"(deny file-read* {_paths(_credentials())})",
            f"(deny file-read-data file-read-xattr {_private(fence, writes)})",   # a private file may be looked at, never read or listed
            f'(allow mach-lookup (global-name-regex #"^{probes}[0-9a-f]+$"))',
            f"(deny mach-lookup {services})",
            f"(deny {' '.join(WAYS_OUT)})",
            "(deny user-preference-write)",
            f"(deny user-preference-read (require-all {settings}))",   # an app's settings can hold its token
            # only a process of the run's own sandbox, or one it started into a sandbox of a test's (`test_nest`), is signalled or asked
            # about, never another of the account. The sysctl gives a process's arguments and environment where the rule on processes or a
            # rule on itself allows: both refuse another's
            f"(deny signal {OTHERS})",
            f"(deny {' '.join(TOLD)} {OTHERS})",
            '(deny sysctl-read (sysctl-name-prefix "kern.procargs"))',
            f"(deny mach-priv-task-port {OTHERS})",
            *PORTS,
            # one rule that only refuses: the filters in the other order refuse this computer too (checked on 26.6). A bind to every
            # interface is not refused: Seatbelt reads localhost of a local address as the wildcard one too (checked on 26.6)
            '(deny network-outbound (require-all (require-not (remote ip "localhost:*")) (remote ip "*:*")))',
            _sockets(fence, writes)]


def profile(fence: Fence, token: str, writes: Iterable[str] = (), program: Path | None = None) -> str:
    """The Seatbelt profile of a fenced run (macOS): everything allowed but what `refusals` names, with ``program``, its ``sandbox-exec``,
    started outside it."""
    outside = [test_nest.rule(program)] if program else []
    return "\n".join(("(version 1)", "(allow default)", *refusals(fence, token, writes), *outside))


def wrapped(argv: list[str], fence: Fence, token: str) -> list[str]:
    """``argv`` run under the fence's profile, its processes known by ``token``."""
    return [seatbelt.BINARY, "-p", profile(fence, token, program=fence.program(token)), *argv]
