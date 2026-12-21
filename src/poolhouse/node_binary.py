"""The node binary of a runtime: built from the source tree, recorded with its checksum, verified before every start."""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path

from poolhouse import errors
from poolhouse.files import read_json, write_json, writing
from poolhouse.home import user_home
from poolhouse.platform import is_windows
from poolhouse.runtime_store import MARK

DIRECTORY = "node"
RECORD = "node.json"
BUILD_TIMEOUT = 1800.0
CHUNK = 1 << 20


class NodeBinaryError(OSError, errors.NotRunning):
    """The node binary is missing, was built wrongly or does not match its recorded checksum: no node can run, which a command says in one line."""


def name() -> str:
    """The binary's file name: ``.exe`` on Windows."""
    return "poolhouse-node.exe" if is_windows() else "poolhouse-node"


def cargo() -> str | None:
    """Rust's ``cargo``, or None where Rust is not installed. A login service or an hourly task starts with a ``PATH`` that
    lacks the folder rustup installs into (launchd's is ``/usr/bin:/bin``), so ``$CARGO_HOME/bin`` is looked in too: a
    device that updates itself has to find the Rust a terminal finds."""
    home = Path(os.environ.get("CARGO_HOME") or user_home() / ".cargo")
    return shutil.which("cargo") or shutil.which("cargo", path=str(home / "bin"))


def shipped() -> Path | None:
    """The node a frozen bundle carries (packaging/poolhouse.spec), or None where this runs from anything else."""
    if not getattr(sys, "frozen", False):
        return None
    carried = Path(sys._MEIPASS) / "node" / name()
    return carried if carried.is_file() else None


def target() -> str:
    """The platform this binary was built for."""
    return f"{sys.platform}-{platform.machine().lower()}"


def sha256(path: Path) -> str:
    """The SHA-256 of a file, read in chunks."""
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while block := stream.read(CHUNK):
            digest.update(block)
    return digest.hexdigest()


def location(prefix: Path) -> Path:
    """Where a runtime tree keeps its node binary."""
    return prefix / DIRECTORY / name()


def build(source: Path, *, cache: Path | None = None, timeout: float = BUILD_TIMEOUT) -> Path:
    """Build the release `poolhouse-node` of a source tree and return the binary.

    ``cache`` is a cargo target directory shared between builds so a second build compiles only what changed.
    """
    workspace = source / "app"
    if not (workspace / "poolhouse-node" / "Cargo.toml").is_file():
        raise NodeBinaryError(f"{source} has no app/poolhouse-node crate")
    found = cargo()
    if found is None:
        raise NodeBinaryError("building the node needs Rust, which is not installed here (https://rustup.rs)")
    # cargo runs rustc by name, and rustup puts both in one folder
    env = {**os.environ, "PATH": os.pathsep.join((str(Path(found).parent), os.environ.get("PATH", os.defpath))),
           **({"CARGO_TARGET_DIR": str(cache)} if cache else {})}
    done = subprocess.run([found, "build", "--release", "--locked", "-p", "poolhouse-node"], cwd=workspace,
                          capture_output=True, text=True, timeout=timeout, env=env)
    if done.returncode:
        raise NodeBinaryError(f"cargo build failed: {(done.stderr or done.stdout).strip()[-600:]}")
    made = (cache or workspace / "target") / "release" / name()
    if not made.is_file():
        raise NodeBinaryError(f"cargo wrote no {name()}")
    return made


INPUTS = ("app/Cargo.toml", "app/Cargo.lock", "app/poolhouse-node", "app/poolhouse-authority", "app/poolhouse-manifest", "app/native-host",
          "contracts/node", "src/poolhouse/data/credential-home-dirs.json")
"""What of a source tree the node is compiled from, by path: its crates and the files they include from outside them."""


def input_files(source: Path) -> list[Path]:
    """Every file of `INPUTS` in a source tree, tests and build output left out, in a stable order."""
    found = []
    for name_ in INPUTS:
        top = source / name_
        for path in sorted(top.rglob("*")) if top.is_dir() else [top]:
            if path.is_file() and not {"tests", "target"} & set(path.relative_to(source).parts):
                found.append(path)
    return found


def inputs(source: Path) -> str:
    """One hash of everything in a source tree the node is compiled from."""
    digest = hashlib.sha256()
    for path in input_files(source):
        digest.update(f"{path.relative_to(source).as_posix()}\0{sha256(path)}\0".encode())
    return digest.hexdigest()


def built_from(prefixes: list[Path], wanted: str) -> Path | None:
    """The verified binary of one of ``prefixes`` that was compiled from the inputs ``wanted``, or None."""
    for prefix in prefixes:
        try:
            if record_of(prefix).get("inputs") == wanted:
                return verified(prefix)
        except OSError:
            continue
    return None


def describe(binary: Path, *, commit: str = "") -> dict:
    """The record that goes beside a binary: its checksum, size, platform and the commit it was built from."""
    return {"sha256": sha256(binary), "bytes": binary.stat().st_size, "target": target(), "commit": commit}


def install(prefix: Path, binary: Path, *, commit: str = "", compiled_from: str = "", share: bool = False) -> dict:
    """Put a binary into a runtime tree, executable, with its record; returns the record. ``share`` hard links the binary of
    another runtime tree instead of writing it again (both are immutable), and copies where the file system cannot."""
    where = location(prefix)
    where.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    linked = False
    if share:
        with contextlib.suppress(OSError):
            os.link(binary, where)
            linked = True
    if not linked:
        with writing(where) as temporary:
            shutil.copyfile(binary, temporary)
            temporary.chmod(0o700)
    record = {**describe(where, commit=commit), **({"inputs": compiled_from} if compiled_from else {})}
    write_json(where.parent / RECORD, record)
    return record


def record_of(prefix: Path) -> dict:
    """The record of a runtime tree's binary; NodeBinaryError when there is none."""
    try:
        row = json.loads((location(prefix).parent / RECORD).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise NodeBinaryError(f"{prefix} has no node binary record") from exc
    if not isinstance(row, dict) or not isinstance(row.get("sha256"), str):
        raise NodeBinaryError(f"{prefix} has an invalid node binary record")
    return row


def verified(prefix: Path, *, expect: str = "") -> Path:
    """The binary of a runtime tree once its checksum matches its record (and ``expect`` when given)."""
    binary, row = location(prefix), record_of(prefix)
    if not binary.is_file() or binary.is_symlink():
        raise NodeBinaryError(f"{binary} is missing")
    if row.get("target") != target():
        raise NodeBinaryError(f"{binary} was built for {row.get('target')}, not {target()}")
    found = sha256(binary)
    marked = read_json(prefix / MARK, {}).get("node_sha256", found)
    if found != row["sha256"] or found != marked or (expect and found != expect):
        raise NodeBinaryError(f"{binary} does not match its recorded checksum; refusing to start it")
    return binary
