"""The node binary every test run uses: built once by the runner before the run's source tree is stamped, into a folder no checkout
holds and every checkout shares.

The folder is named by a key: the cargo workspace's files (``app/Cargo.toml``, ``app/Cargo.lock``, the node crate and the app
crate) and the compiler that builds them. The runner stages those files at a fixed path under the cache and builds there, in a
cargo target folder of its own, so a build never writes under a checkout and every checkout reuses the dependencies another
compiled. ``scripts/testnode.py build`` prints the binary's path for a run that is not started by ``poolhouse test``.

A run that may not write the account's build folder, since others execute what is there (`isolation.test_fence`), builds in one of its own
and is told the account's as a seed: what its folder lacks is first cloned from it, copy on write (`seeded`).
"""

from __future__ import annotations

import contextlib
import ctypes
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import NamedTuple

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import testartifacts
import testprocess
import testsecrets

from poolhouse import accountroots, node_binary, worktreerules
from poolhouse.files import writing
from poolhouse.lock import held
from poolhouse.redact.secrets import env_secrets, redact

ENV = "DEV_TEST_NODE_BINARY"
UNBUILT = "DEV_TEST_NODE_UNBUILT"
"""Why a run inside a coding box has no node binary: the tests that start one skip with these words."""
"""Output of the runner, input of the node fixture: the binary this run's tests start."""
FOLDER = "test-node"
CARGO_FOLDER = "test-cargo"
CARGO_ENV = "DEV_TEST_CARGO_DIR"
"""Names the shared Rust build folder instead of the account's ``~/.cache/test-cargo``."""
SEED_ENV = "DEV_TEST_CARGO_SEED"
"""Names a Rust build folder this run reads and never writes, from which `seeded` clones what its own folder lacks."""
FIXTURES = ("tests/fixtures/phone-approval-vectors.json", "contracts/node/vectors.json",
            "contracts/node/native_boundaries/transcript-vectors.json", "src/poolhouse/data/credential-home-dirs.json")
"""Files of the repository, outside the Rust workspace, that the node or a Rust test includes at compile time."""
MEMBERS = ("Cargo.toml", "Cargo.lock", "poolhouse-node", "src-tauri", "poolhouse-authority", "poolhouse-manifest", "poolhouse-phone",
           "native-host/NativeIdentity.c", "native-host/NativeIdentity.h", "native-host/NativeStaticImage.c", "native-host/NativeStaticImage.h", "native-host/NativeCaller.c", "native-host/NativeCaller.h",
           "native-host/MachCode.c", "native-host/MachCode.h", "native-host/MachSender.c", "native-host/MachSender.h", "native-host/NativeRequest.h",
           "native-host/AuthorityChannel.c", "native-host/AuthorityChannel.h",
           "native-service/Inspection.swift", "native-service/Bridge.swift",
           "native-service/generated/PassiveServiceData.swift", "native-service/generated/PassiveServiceData.h")
KEY_LENGTH = 20
IDLE_S = 3 * 24 * 3600
BUILD_TIMEOUT_S = 1800.0
PROBE_TIMEOUT_S = 15.0
NODE_MARKERS = ("node_kit", "runner_binary")


class BuildError(RuntimeError):
    """The node binary could not be built."""


def account() -> Path:
    """The account's home directory, whatever HOME says."""
    return accountroots.account_roots()[0].parent


def tool(name: str) -> str:
    """The path of a Rust tool: the one on PATH, else the one rustup installed for the account."""
    return shutil.which(name) or str(account() / ".cargo" / "bin" / name)


def account_environment() -> dict[str, str]:
    """This environment without its credentials (a build's output is printed when it fails) and with HOME the account's, where
    rustup keeps its toolchains (a test run moves HOME)."""
    return {**testsecrets.build_environment(os.environ), "HOME": str(account())}


def version(name: str, executable: str, arguments: list[str]) -> str:
    """The version output of a usable Rust tool, before build admission or cache writes."""
    try:
        done = testprocess.run([executable, *arguments], timeout=PROBE_TIMEOUT_S, env=account_environment())
    except (OSError, subprocess.TimeoutExpired) as error:
        raise BuildError(f"{name} could not report its version; install or select a Rust toolchain (rustup.rs): "
                         f"{redact(str(error), env_secrets(os.environ))[0][:300]}") from error
    if done.returncode or not re.match(rf"{name} \d+\.\d+\.\d+(?:[-+][\w.-]+)?(?:\s|$)", done.stdout):
        detail = redact(done.stderr or done.stdout, env_secrets(os.environ))[0].strip()[:300]
        raise BuildError(f"{name} could not report its version; install or select a Rust toolchain (rustup.rs): {detail}")
    return done.stdout


def needed(root: Path, files: list[str], facts=None) -> bool:
    """Whether a run of ``files`` can start the node binary: one of them, or what they import, names the node kit; true when no file is named.

    ``facts`` is the shared import-facts file: a source whose bytes it holds is not parsed again, and the facts this call
    computed are written back to it.
    """
    if not files:
        return True
    import testreuse_key as keys

    closures = keys.Closures(root, facts)
    names = {*closures.closure(files)[0], *(c for f in files for c in keys.conftests(root, f))}
    closures.save()
    markers = (*NODE_MARKERS, ENV)
    return any(marker in keys.text_of(root / name) for name in names if name.startswith("tests/") for marker in markers)


def sources(app: Path, *, existing_only: bool = True, members: tuple[str, ...] = MEMBERS) -> list[str]:
    """Sorted tracked and nonignored paths in ``members``, optionally retaining missing and symlink entries."""
    try:
        done = testprocess.run(["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", *members], cwd=app,
                               env=worktreerules._git_environment())
    except OSError as error:
        raise BuildError(f"git did not run: {error}") from error
    if done.returncode:
        raise BuildError(f"the sources of {app} are listed by git, and it said: {done.stderr.strip()[-300:]}")
    return sorted({name for name in testprocess.checked(done.stdout.split("\0"))
                   if name and (not existing_only or (app / name).is_file())})


def digest(path: Path) -> str:
    """The SHA-256 of one file."""
    return testprocess.file_digest(path)


def key_of(app: Path, files: list[str], toolchain: str, *, salts: tuple[str, ...] = ()) -> str:
    """Hash a versioned, unambiguous inventory and compiler identity."""
    encoded = [(os.fsencode(name), name) for name in files]
    if (len({name for name, _ in encoded}) != len(encoded)
            or any(not raw or b"\0" in raw or Path(name).is_absolute() or any(part in ("", ".", "..") for part in name.split("/"))
                   or (os.name == "nt" and (Path(name).drive or "\\" in name)) for raw, name in encoded)):
        raise BuildError("Invalid or duplicate native source path")
    encoded.sort(key=lambda item: item[0])
    value = hashlib.sha256(b"poolhouse-native-source-key-v2\0")
    value.update(len(encoded).to_bytes(8, "big"))
    for raw, name in encoded:
        info = (app / name).lstat()
        value.update(len(raw).to_bytes(8, "big"))
        value.update(raw)
        value.update((info.st_mode & 0o170111).to_bytes(4, "big"))
        value.update(info.st_size.to_bytes(8, "big"))
        value.update(bytes.fromhex(digest(app / name)))
    identity = os.fsencode(toolchain)
    value.update(len(identity).to_bytes(8, "big"))
    value.update(identity)
    value.update(len(salts).to_bytes(8, "big"))
    for salt in salts:
        identity = os.fsencode(salt)
        value.update(len(identity).to_bytes(8, "big"))
        value.update(identity)
    return value.hexdigest()[:KEY_LENGTH]


def stage(app: Path, files: list[str], work: Path) -> None:
    """Make ``work`` hold exactly ``files`` of ``app``, rewriting only what differs so the compiler sees only real edits."""
    for name in testprocess.checked(files):
        target = work / name
        if not target.is_file() or digest(target) != digest(app / name):
            target.parent.mkdir(parents=True, exist_ok=True)
            testprocess.copy_file(app / name, target)
    wanted = set(files)
    for found in (p for p in testprocess.checked(work.rglob("*")) if p.is_file()):
        if found.relative_to(work).as_posix() not in wanted:
            found.unlink()


def stage_fixtures(repository: Path, work: Path) -> None:
    """Copy the repository files in ``FIXTURES`` beside the staged workspace, where the tests' compile-time includes look for them."""
    for name in testprocess.checked(FIXTURES):
        target = work / name
        if (repository / name).is_file() and (not target.is_file() or digest(target) != digest(repository / name)):
            target.parent.mkdir(parents=True, exist_ok=True)
            testprocess.copy_file(repository / name, target)


def fixture_salts(repository: Path) -> tuple[str, ...]:
    """What the files in ``FIXTURES`` hold, to name a build by: the node includes some of them, so a changed one is another build."""
    return tuple(f"fixture:{name}:{digest(repository / name)}" for name in FIXTURES if (repository / name).is_file())


def prune(base: Path, keep: str) -> None:
    """Remove the binaries nothing has asked for in ``IDLE_S`` seconds; one that goes while this looks is not an error."""
    for folder in testprocess.checked(base.iterdir()):
        try:
            idle = len(folder.name) == KEY_LENGTH and folder.name != keep and time.time() - folder.stat().st_mtime > IDLE_S
        except FileNotFoundError:
            continue
        if idle:
            shutil.rmtree(folder, ignore_errors=True)


class SharedBuild(NamedTuple):
    """A staged copy of the Rust workspace and the cargo target folder that compiles it."""

    staged: Path
    target: Path


def cargo_root() -> Path:
    """The folder the Rust tests build in: outside every checkout, and outside the poolhouse state and cache roots a test may not write."""
    named = os.environ.get(CARGO_ENV)
    return Path(named) if named else account() / ".cache" / CARGO_FOLDER


def seeded(path: Path, *, lock: str = "", say: Callable[[str], None] = lambda _text: None) -> None:
    """Where ``path``, a folder under the Rust build folder, does not exist and the seed (`SEED_ENV`) holds the same one, make it a
    copy-on-write clone of the seed's: it takes no space until written, and nothing is written to the seed. ``lock`` names the seed's file a
    builder holds while it writes there, which is waited for. Where no clone can be made the folder stays missing, to be built."""
    named, root = os.environ.get(SEED_ENV), cargo_root()
    if not named or sys.platform != "darwin" or os.path.lexists(path) or not path.is_relative_to(root):
        return
    source = Path(named) / path.relative_to(root)
    if source.is_symlink() or not source.is_dir():
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with held(path.parent / f".{path.name}.seed.lock", note="cloning a Rust build folder", check=testprocess.check_cancelled):
        if os.path.lexists(path):
            return
        staging = path.parent / f".{path.name}.seed-{os.getpid()}"
        shutil.rmtree(staging, ignore_errors=True)
        try:
            with not_written(Path(named) / lock if lock else None):
                testprocess.check_cancelled()
                library = ctypes.CDLL(None, use_errno=True)
                if library.clonefile(os.fsencode(source), os.fsencode(staging), 0) != 0:
                    say(f"test: {source} could not be cloned ({os.strerror(ctypes.get_errno())}); it is built instead")
                    return
            testprocess.check_cancelled()
            staging.rename(path)
        finally:
            shutil.rmtree(staging, ignore_errors=True)


@contextlib.contextmanager
def not_written(lock: Path | None):
    """Hold ``lock``, where it exists, shared with other readers, so that no builder writes meanwhile. Opened to read: this run writes
    nothing there."""
    if lock is None or not lock.is_file():
        yield
        return
    import fcntl

    with lock.open("rb") as handle:
        while True:
            testprocess.check_cancelled()
            try:
                fcntl.flock(handle, fcntl.LOCK_SH | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                time.sleep(.02)
        yield


def node_folder(cache: Path | None = None) -> Path:
    """The folder that holds the built node binaries, one per key: under the Rust build folder unless ``cache`` names another."""
    return (cache or cargo_root()) / FOLDER


SCRIPT_WRAPPER = '#!/bin/bash\nexec "$@"\n'
"""Bash, not ``/bin/sh``: ``dash`` (the ``sh`` of Ubuntu) drops the hyphenated ``CARGO_BIN_EXE_poolhouse-node`` that cargo sets for a test."""
PROGRAM_WRAPPER = """fn main() {
    let mut arguments = std::env::args_os().skip(1);
    let compiler = arguments.next().expect("cargo names the compiler first");
    let status = std::process::Command::new(compiler).args(arguments).status().expect("the compiler starts");
    std::process::exit(status.code().unwrap_or(1));
}
"""
"""The wrapper as a program, for Windows: it runs no script, and a batch file does not pass the compiler's quoted arguments on unchanged."""


def wrapper_path(workspace: Path) -> Path:
    """The compiler wrapper of the staged workspace ``workspace``."""
    return workspace / ('rustc-workspace.exe' if os.name == 'nt' else 'rustc-workspace')


def workspace_wrapper(workspace: Path) -> None:
    """Pin workspace artifact hashes to this content-keyed staging directory."""
    if any(name in os.environ for name in ('RUSTC_WORKSPACE_WRAPPER', 'CARGO_BUILD_RUSTC_WORKSPACE_WRAPPER')):
        raise BuildError('Native tests require their maintained workspace compiler wrapper, without environment overrides')
    windows = os.name == 'nt'
    wrapper = wrapper_path(workspace)
    source = wrapper.with_suffix('.rs') if windows else wrapper
    receipt = wrapper.with_suffix('.sha256')
    configuration = workspace / '.cargo' / 'config.toml'
    paths = (wrapper, source, receipt, configuration, configuration.parent)
    if any(path.is_symlink() for path in paths):
        raise BuildError('Native compiler controls cannot contain links')
    if any(path.exists() and not path.is_file() for path in paths[:-1]):
        raise BuildError('Native compiler controls must be regular files')
    controls = ((source, PROGRAM_WRAPPER if windows else SCRIPT_WRAPPER, 0o700),
                (configuration, '[build]\nrustc-workspace-wrapper = ' + json.dumps(str(wrapper)) + '\nincremental = false\n', 0o600))
    rewritten = set()
    for path, content, mode in controls:
        # Windows keeps no permission bits to compare.
        if not path.exists() or path.read_text() != content or (not windows and path.stat().st_mode & 0o777 != mode):
            with writing(path) as temporary:
                temporary.write_text(content)
                temporary.chmod(mode)
            rewritten.add(path)
    # A wrapper that is still as it was built is left alone: another run's cargo may be executing it.
    if windows and (source in rewritten or not wrapper.is_file() or not receipt.is_file() or receipt.read_text() != digest(wrapper)):
        compile_wrapper(source, wrapper)
        with writing(receipt) as temporary:
            temporary.write_text(digest(wrapper))


def compile_wrapper(source: Path, wrapper: Path) -> None:
    """Build the program ``wrapper`` from ``source``, replacing it only once the whole program is written."""
    with tempfile.TemporaryDirectory(prefix='wrapper-', dir=wrapper.parent) as work:
        made = Path(work) / wrapper.name
        try:
            done = subprocess.run([tool('rustc'), '--edition', '2021', '-o', str(made), str(source)], capture_output=True,
                                  text=True, timeout=BUILD_TIMEOUT_S, env=account_environment(), check=False)
        except (OSError, subprocess.TimeoutExpired) as error:
            raise BuildError(f"The workspace compiler wrapper was not built: {error}") from error
        if done.returncode or not made.is_file():
            raise BuildError(f"The workspace compiler wrapper was not built:\n{done.stderr.strip()[-2000:]}")
        made.replace(wrapper)


def shared_build(app: Path, *, root: Path | None = None, source_key_extra: str = "") -> SharedBuild:
    """The workspace of ``app`` staged at a fixed path and the target folder every run with the same ``Cargo.lock`` and compiler shares, so
    only the crates whose files changed are compiled again; a run that stages different sources gets its own staged copy.
    App-only native toolchain metadata may salt the source key without splitting Rust dependency targets."""
    toolchain = version("rustc", tool("rustc"), ["--version", "--verbose"])
    files = sources(app)
    salts = (("extra:" + source_key_extra,) if source_key_extra else ()) + fixture_salts(app.parent)
    key = key_of(app, files, toolchain, salts=salts)
    locked = hashlib.sha256(b"\n".join([(app / "Cargo.lock").read_bytes(), toolchain.encode()])).hexdigest()[:KEY_LENGTH]
    base = root or cargo_root()
    staged, target = base / "workspaces" / key / "app", base / "targets" / locked
    seeded(staged.parent, lock="stage.lock")
    seeded(target, lock=f"targets/{locked}/debug/.cargo-lock")
    target.mkdir(parents=True, exist_ok=True)
    with held(base / "stage.lock", note="staging the Rust workspace for the tests", check=testprocess.check_cancelled):
        workspace_wrapper(staged.parent)
        stage(app, files, staged)
        stage_fixtures(app.parent, staged.parent)
        for folder in (staged.parent, target):
            os.utime(folder)
        prune(base / "workspaces", key)
        prune(base / "targets", locked)
        testartifacts.prune_when_due(target, app, files, IDLE_S)
    return SharedBuild(staged, target)


def fetch(cargo: str, work: Path, environment: dict[str, str]) -> None:
    """Download what the lock file of ``work`` names and the cargo home lacks (the exact versions, by their checksums), so the
    ``--offline`` builds that follow find it. Nothing lacking takes no network."""
    argv = [cargo, "fetch", "--locked"]
    try:
        for command in ([*argv, "--offline"], argv):
            done = testprocess.run(command, cwd=work, timeout=BUILD_TIMEOUT_S, env=environment)
            if not done.returncode:
                return
    except (OSError, subprocess.TimeoutExpired) as error:
        raise BuildError(f"cargo fetch did not run: {error}") from error
    raise BuildError(f"cargo fetch failed:\n{done.stderr.strip()[-2000:]}")


def build_jobs() -> int:
    """The compiler processes one build asks for: ``CARGO_BUILD_JOBS`` when set (a test's permit sets 1), else a quarter of
    the cores, since the tests it serves each run on one."""
    given = os.environ.get("CARGO_BUILD_JOBS", "")
    return int(given) if given.isdigit() and int(given) > 0 else max(1, (os.cpu_count() or 1) // 4)


def compile_node(work: Path, target: Path, cargo: str, jobs: int) -> Path:
    """Build the node from the staged workspace; the binary cargo wrote."""
    try:
        done = testprocess.run([cargo, "build", "--locked", "-p", "poolhouse-node"], cwd=work,
                               timeout=BUILD_TIMEOUT_S, env={**account_environment(), "CARGO_TARGET_DIR": str(target),
                                                             "CARGO_BUILD_JOBS": str(jobs)})
    except (OSError, subprocess.TimeoutExpired) as error:
        raise BuildError(f"cargo build -p poolhouse-node did not run: {error}") from error
    made = target / "debug" / node_binary.name()
    if done.returncode or not made.is_file():
        raise BuildError(f"cargo build -p poolhouse-node failed:\n{(done.stderr or done.stdout).strip()[-2000:]}")
    return made


def ensure(root: Path, *, cache: Path | None = None, cargo: str = "",
           admit: Callable[[], contextlib.AbstractContextManager] = contextlib.nullcontext,
           say: Callable[[str], None] = lambda _text: None) -> Path:
    """The node binary of the sources under ``root/app``: the one the key already names, else built now under ``admit``."""
    toolchain = version("rustc", tool("rustc"), ["--version", "--verbose"])
    compiler = cargo or tool("cargo")
    version("cargo", compiler, ["--version"])
    base = node_folder(cache)
    base.mkdir(parents=True, exist_ok=True)
    app = root / "app"
    files = sources(app)
    key = key_of(app, files, toolchain, salts=fixture_salts(root))
    seeded(base / key, say=say)
    found = base / key / node_binary.name()
    if not found.is_file():
        with held(base / "build.lock", announce=say, note="building the node for the tests", check=testprocess.check_cancelled):
            if not found.is_file():
                for kept in ("workspace", "target"):
                    seeded(base / kept, lock=f"{FOLDER}/build.lock", say=say)
                say(f"test: building the node binary for sources {key}")
                with admit() as admitted:
                    stage(app, files, base / "workspace" / "app")
                    stage_fixtures(root, base / "workspace")
                    made = compile_node(base / "workspace" / "app", base / "target", compiler,
                                        getattr(admitted, "workers", build_jobs()))
                    staging = base / f".{key}.{os.getpid()}"
                    shutil.rmtree(staging, ignore_errors=True)
                    staging.mkdir()
                    try:
                        testprocess.copy_file(made, staging / node_binary.name())
                        (staging / "key.json").write_text(json.dumps({"key": key, "toolchain": toolchain, "files": len(files)}))
                        testprocess.check_cancelled()
                        staging.rename(base / key)
                    finally:
                        shutil.rmtree(staging, ignore_errors=True)
    try:
        os.utime(base / key)
    except FileNotFoundError:  # another run pruned it between the look and the touch
        return ensure(root, cache=cache, cargo=cargo, admit=admit, say=say)
    prune(base, key)
    return found


def main(argv: list[str]) -> int:
    """``build``: print the path of the node binary for this checkout, building it when the key has none."""
    if argv != ["build"]:
        print("usage: scripts/testnode.py build", file=sys.stderr)
        return 2
    import testslots

    try:
        print(ensure(Path(__file__).resolve().parent.parent, say=lambda text: print(text, file=sys.stderr, flush=True),
                     admit=lambda: testslots.lease(build_jobs(), 1, label="node build")))
    except BuildError as error:
        print(f"testnode: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
