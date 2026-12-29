"""The one way local git is run, and the commit primitives of runtime source admission. Git against a remote host under the network
policy is `poolhouse.net.git`."""

from __future__ import annotations

import ctypes
import ntpath
import os
import re
import subprocess
import sys
import tempfile
from collections.abc import Iterator, Mapping, Sequence
from contextlib import ExitStack, contextmanager
from pathlib import Path

from poolhouse import accountroots, safelaunch
from poolhouse.lock import Busy, held_by, only_one
from poolhouse.platform import end_child, start_grouped

COMMIT = re.compile(r"[0-9a-f]{40}")
# Seconds a build waits for another cutover to leave the boundary, and the most any caller may ask for.
BOUNDARY_WAIT_S = 5.0
BOUNDARY_WAIT_MAX_S = 10.0
UNANSWERED = 124
"""The status of a git that did not answer in its time, or was not started because an earlier one in its folder never did."""
PROTECTED_FOLDERS = ("Desktop", "Documents", "Downloads", "Library/CloudStorage", "Library/Mobile Documents")
"""The folders of an account's home that macOS asks about before a program may read them, iCloud Drive among them."""
LOCAL_S = 60.0
"""The limit on a git call that talks to no remote."""
REAP_S = 5.0
"""How long each ask to end a git past its limit is waited for: one blocked in the kernel, as in a folder the system withholds, may
not die."""


APPLE_GIT = Path("/Library/Developer/CommandLineTools/usr/bin/git")
"""Apple's own git, which the `/usr/bin/git` shim hands every call to."""


class DeployError(RuntimeError):
    """A runtime source, build or selection step failed."""


KEPT = ("GIT_AUTHOR_", "GIT_COMMITTER_", "GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM", "GIT_CONFIG_NOSYSTEM", "GIT_CONFIG_COUNT",
        "GIT_CONFIG_KEY_", "GIT_CONFIG_VALUE_", "GIT_SSH", "GIT_ASKPASS", "GIT_SSL_CA", "GIT_SSL_CERT", "GIT_SSL_KEY")
"""The inherited GIT_ variables that say who the account is, what its settings are and how it reaches a remote: the only ones
`environment(account=True)` keeps, so none that selects a repository, an index or an object store."""
TRANSPORTS = "file:https:ssh:git"
"""The transports of work on a person's repository that reaches its remotes, itself or in a hook it runs; `ext::` and the like start
programs the address names."""
NETWORK = frozenset({"clone", "fetch", "pull", "ls-remote", "push", "submodule"})
"""The verbs that may talk to a remote: every other one waits on nothing but this machine."""
_LEFT: dict[str, subprocess.Popen] = {}
"""Per folder, a git that would not die: none is started there while it lives, so they do not pile up."""


def environment(*, account: bool = False, protocols: str = "") -> dict[str, str]:
    """What local git runs in: no replacement objects or grafts, no optional locks, no prompt, and no transport but ``protocols``.

    Closed unless ``account``: a fixed PATH, no system or global configuration, nothing inherited. With ``account`` it is this
    account's environment and configuration (identity, excludes, line endings, safe directories, credential helpers), for work on a
    person's checkout, less every DYLD_, LD_ and GIT_ variable except `KEPT`."""
    if account:
        env = {name: value for name, value in os.environ.items()
               if name.startswith(KEPT) or not name.startswith(("GIT_", "DYLD_", "LD_"))}
    else:
        env = {"PATH": os.defpath, "LC_ALL": "C", "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull}
        if sys.platform == "win32":
            windows = _windows_directory()
            env.update(SYSTEMROOT=windows, WINDIR=windows, PATH=ntpath.join(windows, "System32") + ";" + windows,
                       TEMP=tempfile.gettempdir(), TMP=tempfile.gettempdir())
    return {**env, "GIT_NO_REPLACE_OBJECTS": "1", "GIT_GRAFT_FILE": os.devnull, "GIT_OPTIONAL_LOCKS": "0",
            "GIT_TERMINAL_PROMPT": "0", "GIT_ALLOW_PROTOCOL": protocols}


def account_trust() -> dict[str, str]:
    """The folders this account's git trusts whoever owns them (`safe.directory` of its system and global settings), as variables a closed
    git reads. Nothing else of those settings goes with them; empty when the account names none."""
    done = run(None, "config", "--show-scope", "--get-all", "safe.directory", env=environment(account=True))
    named = [value for scope, tab, value in (row.partition("\t") for row in done.stdout.splitlines()) if tab and scope in ("system", "global")]
    found = {f"GIT_CONFIG_{part}_{n}": text for n, value in enumerate(named) for part, text in (("KEY", "safe.directory"), ("VALUE", value))}
    return {**found, "GIT_CONFIG_COUNT": str(len(named))} if named else {}


def _windows_directory() -> str:
    """Obtain the Windows system directory from the OS, not the inherited environment."""
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    function = kernel.GetWindowsDirectoryW
    function.argtypes = [ctypes.POINTER(ctypes.c_wchar), ctypes.c_uint]
    function.restype = ctypes.c_uint
    buffer = ctypes.create_unicode_buffer(32768)
    length = function(buffer, len(buffer))
    if not length or length >= len(buffer):
        raise OSError(ctypes.get_last_error(), "could not determine the Windows directory")
    value = buffer.value
    if not ntpath.isabs(value) or not ntpath.splitdrive(value)[0]:
        raise ValueError("invalid Windows directory")
    return value


def object_view(checkout: Path, directory: Path, *, branch: str = "runtime-source") -> None:
    """Create a private repository that reads only the checkout's object database."""
    directory.mkdir(parents=True, exist_ok=True)
    git(directory, "init", "--quiet", "--template=", f"--initial-branch={branch}")
    objects = Path(git(checkout, "rev-parse", "--path-format=absolute", "--git-path", "objects"))
    # Bytes, not text: text mode writes CRLF on Windows, and git reads the CR as part of the path.
    (directory / ".git/objects/info/alternates").write_bytes(str(objects).encode() + b"\n")


def program() -> str:
    """The git a call runs: Apple's own where the machine has it, not the `/usr/bin/git` shim, else the one on PATH and never one in
    the current directory; empty when there is none. The shim asks the developer tools' selector for every call, and where that selector
    may not write its cache (a fenced test run) each ask takes over a second, which a supervisor's admission of a runtime repeats until
    the cutover it waits on is long past."""
    if sys.platform == "darwin" and APPLE_GIT.is_file():
        return str(APPLE_GIT)
    return safelaunch.which("git") or ""


def command(checkout: Path | str | None, words: Sequence[str], *, hooks: bool = False, image: str = "") -> list[str]:
    """The argv of a local git call: no filesystem monitor, no hooks unless ``hooks``, and no notice on stderr that the graft file
    `environment` names is deprecated. ``checkout`` None runs in the caller's directory; ``image`` names a git the caller has verified
    itself. With no git to run, the first word is empty, never the bare name a ``PATH`` entry like ``.`` could supply."""
    return [image or program(), "-c", "core.fsmonitor=false", "-c", "advice.graftFileDeprecated=false",
            *([] if hooks else ["-c", f"core.hooksPath={os.devnull}"]),
            *([] if checkout is None else ["-C", str(checkout)]), *words]


def run(checkout: Path | str | None, *words: str, env: Mapping[str, str] | None = None, timeout: float | None = LOCAL_S, hooks: bool = False,
        image: str = "", input: bytes | None = None,
        decode: tuple[str, str] | None = ("utf-8", "replace")) -> subprocess.CompletedProcess:
    """Run git and return what came of it; it never raises for git. A stall past ``timeout`` seconds is status 124 and a git that
    could not be started is status 127, each saying so on stderr. Without ``env`` git runs closed (`environment`). Output is
    text decoded as ``decode`` (encoding, errors) says, or bytes when it is None."""
    argv = command(checkout, words, hooks=hooks, image=image)
    empty = b"" if decode is None else ""
    if not argv[0]:
        said = "git is not installed"
        return subprocess.CompletedProcess(argv, 127, empty, said.encode() if decode is None else said)
    how: dict = {} if decode is None else {"text": True, "encoding": decode[0], "errors": decode[1]}
    folder = str(checkout or "")
    try:
        if (left := _LEFT.get(folder)) is not None and left.poll() is None:
            code, said = UNANSWERED, f"git {_verb(words)} was not started, an earlier git here never answered{_withheld(folder, _verb(words))}"
        else:
            return _completed(argv, folder=folder, env=environment() if env is None else dict(env), timeout=timeout, input=input, **how)
    except subprocess.TimeoutExpired:
        code, said = UNANSWERED, f"git {_verb(words)} did not answer in {timeout:g} seconds{_withheld(folder, _verb(words))}"
    except OSError as why:
        code, said = 127, f"git could not be started: {why}"
    return subprocess.CompletedProcess(argv, code, empty, said.encode() if decode is None else said)


def protected_by_macos(folder: str | Path) -> bool:
    """Whether macOS asks before a program may read ``folder``: one of `PROTECTED_FOLDERS`, or on another volume. The path is taken as
    written, since resolving it reads the folder, which may never answer."""
    if sys.platform != "darwin" or not folder:
        return False
    path, home = Path(folder), accountroots.account_home()
    return path.is_relative_to("/Volumes") or any(path.is_relative_to(home / name) for name in PROTECTED_FOLDERS)


def _withheld(folder: str, verb: str) -> str:
    """What a call that talks to no remote most likely waited on, for a person, when macOS protects the folder."""
    if verb in NETWORK or not protected_by_macos(folder):
        return ""
    return (f". macOS is most likely not letting Poolhouse read {folder}: restart the Mac, or allow Poolhouse "
            "in System Settings > Privacy & Security")


def _completed(argv: list[str], *, folder: str, timeout: float | None, input: bytes | str | None = None,
               **how) -> subprocess.CompletedProcess:
    """`subprocess.run` with both outputs captured, whose wait for a process it has to end is bounded too (`platform.end_child`)."""
    process = start_grouped(argv, stdin=subprocess.DEVNULL if input is None else subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, **how)
    try:
        out, err = process.communicate(input, timeout=timeout)
    finally:
        if process.returncode is None and end_child(process, grace_s=REAP_S) is None:
            _LEFT[folder] = process
    return subprocess.CompletedProcess(argv, process.returncode, out, err)


def _verb(words: Sequence[str]) -> str:
    """The git command among ``words``, past any leading options."""
    rest = iter(words)
    for word in rest:
        if word == "-c":
            next(rest, "")
        elif not word.startswith("-"):
            return word
    return ""


def git(checkout: Path | str | None, *words: str, check: bool = True, strip: bool = True, **options) -> str:
    """Standard output of `run`, stripped unless ``strip`` is False. A failure is `DeployError`, or '' when ``check`` is False."""
    done = run(checkout, *words, **options)
    if done.returncode == 0:
        return done.stdout.strip() if strip else done.stdout
    if check:
        said = done.stderr or done.stdout
        said = said.decode(errors="replace") if isinstance(said, bytes) else said
        raise DeployError(f"git {_verb(words)} failed (exit {done.returncode}): {said.strip()[-500:]}")
    return ""


def common_dir(path: Path) -> Path:
    """The git directory shared by every worktree of the repository at `path`, read from files without running git."""
    link = path / ".git"
    if link.is_dir():
        return link.resolve()
    try:
        text = link.read_text(encoding="utf-8").strip() if link.is_file() else ""
    except (OSError, ValueError):
        text = ""
    if not text.startswith("gitdir:"):
        raise DeployError(f"{path} is not a git checkout")
    gitdir = Path(text.split(":", 1)[1].strip())
    gitdir = gitdir if gitdir.is_absolute() else path / gitdir
    pointer = gitdir / "commondir"
    if pointer.is_file():
        target = Path(pointer.read_text(encoding="utf-8").strip())
        gitdir = target if target.is_absolute() else gitdir / target
    return gitdir.resolve()


def main_worktree(path: Path) -> Path:
    """The primary checkout of the repository that holds `path`."""
    shared = common_dir(path)
    if shared.name != ".git":
        raise DeployError(f"{path} belongs to a repository with no primary checkout")
    return shared.parent


def primary(checkout: Path) -> Path:
    """Return the literal primary source checkout, refusing linked worktrees."""
    top = Path(git(checkout, "rev-parse", "--show-toplevel")).resolve()
    try:
        found = main_worktree(top)
    except DeployError:
        found = None
    if found != top:
        raise DeployError("runtime selection must use the primary source checkout")
    return top


def boundary(checkout: Path) -> Path:
    """Return the primary repository's runtime cutover lock."""
    return primary(checkout) / ".git" / "runtime-cutover.lock"


def holder(path: Path) -> str:
    """Who holds the lock file `path`, as its text records it (printable ASCII, at most 200 characters), or "nobody"."""
    return held_by(path)[:200] or "nobody"


@contextmanager
def crossing(checkout: Path, *, wait_s: float = 0.0, note: str = "") -> Iterator[Path]:
    """Hold the primary repository's runtime cutover boundary for the block, waiting up to `wait_s` seconds (at most
    `BOUNDARY_WAIT_MAX_S`); `Busy` names the holder."""
    path = boundary(checkout)
    wait_s = min(BOUNDARY_WAIT_MAX_S, max(0.0, wait_s))
    with ExitStack() as stack:
        try:
            stack.enter_context(only_one(path, wait=wait_s > 0, timeout=wait_s, note=note))
        except Busy:
            raise Busy(f"{path} is held by {holder(path)}"
                       + (f"; still held after waiting {wait_s:.0f}s" if wait_s > 0 else "")) from None
        yield path


def until_free(checkout: Path, wait_s: float) -> None:
    """Wait up to `wait_s` seconds (at most `BOUNDARY_WAIT_MAX_S`) for the boundary to be free and hold nothing afterwards; `Busy` names the holder."""
    with crossing(checkout, wait_s=wait_s, note="runtime build waiting"):
        pass
