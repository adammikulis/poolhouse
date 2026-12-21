"""Put the node into a runtime being built: compile it from the same commit, record its checksum, prove it answers."""

from __future__ import annotations

import shutil
from pathlib import Path

from poolhouse import node_binary, node_launch, runtime, runtime_store

CACHE = "cargo-target"
SOURCE = "node-source"
"""Where the node is compiled from. Cargo names its output by the source path, so one path for every build overwrites the last
build's output instead of adding to it."""


def add_to(built: runtime.Runtime, source: Path, commit: str, *, timeout: float = node_binary.BUILD_TIMEOUT) -> dict:
    """Build the node from ``source``, install it in the runtime tree and start it once on a scratch state to see it answer.

    A commit that changes nothing the node is compiled from takes the binary of a runtime already built, compiling nothing.
    The cargo target directory is shared by every build on this machine. Returns the binary's record; raises when the build fails or the node does not answer.
    """
    wanted = node_binary.inputs(source)
    binary = node_binary.built_from([each.prefix for each in runtime_store.candidates()], wanted)
    reused = binary is not None
    if binary is None:
        stable = runtime.directory() / SOURCE
        shutil.rmtree(stable, ignore_errors=True)
        shutil.copytree(source / "app", stable / "app")   # all of it: cargo reads the manifest of every workspace member
        for path in node_binary.input_files(source):
            copy = stable / path.relative_to(source)
            copy.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, copy)
        try:
            binary = node_binary.build(stable, cache=runtime.directory() / CACHE, timeout=timeout)
        finally:
            shutil.rmtree(stable, ignore_errors=True)
    record = node_binary.install(built.prefix, binary, commit=commit, compiled_from=wanted, share=reused)
    node_launch.smoke(built.prefix)
    return record


def mark(prefix: Path) -> dict:
    """The fields `mark_verified` adds for a tree's node binary: its checksum (nothing on a tree with none)."""
    try:
        return {"node_sha256": node_binary.record_of(prefix)["sha256"]}
    except OSError:
        return {}

