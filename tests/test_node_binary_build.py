"""The node build starts cargo with a fixed command line; a hostile source path stays a directory."""

from __future__ import annotations

import json
import re
import stat
from pathlib import Path
from types import SimpleNamespace

import pytest

from poolhouse import node_binary, node_build, node_launch, runtime_store


def _cargo_shim(directory, record):
    shim = directory / "cargo"
    shim.write_text(
        "#!/bin/sh\n"
        f"printf '%s\\n' \"$@\" > '{record}.argv'\n"
        f"pwd > '{record}.cwd'\n"
        "mkdir -p \"${CARGO_TARGET_DIR:-target}/release\"\n"
        "printf x > \"${CARGO_TARGET_DIR:-target}/release/poolhouse-node\"\n",
        encoding="utf-8")
    shim.chmod(shim.stat().st_mode | stat.S_IXUSR)
    return shim


def _tree(root, name):
    source = root / name
    (source / "app" / "poolhouse-node").mkdir(parents=True)
    (source / "app" / "poolhouse-node" / "Cargo.toml").write_text("[package]\n", encoding="utf-8")
    return source


@pytest.mark.parametrize("name", ["plain", "with space", "semi;colon", "dollar$(touch pwned)", "back`tick`", "-leading-dash"])
def test_a_hostile_source_path_reaches_cargo_as_a_directory_and_nothing_else(tmp_path, monkeypatch, name):
    record = tmp_path / "record"
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _cargo_shim(bin_dir, record)
    monkeypatch.setenv("PATH", f"{bin_dir}:/usr/bin:/bin")
    source = _tree(tmp_path, name)
    made = node_binary.build(source, cache=tmp_path / "target")
    assert made.is_file()
    argv = (tmp_path / "record.argv").read_text(encoding="utf-8").split("\n")[:-1]
    assert argv == ["build", "--release", "--locked", "-p", "poolhouse-node"]
    assert (tmp_path / "record.cwd").read_text(encoding="utf-8").strip().endswith(f"{name}/app")
    assert not list(tmp_path.rglob("pwned"))


def test_a_tree_without_the_node_crate_is_refused_before_cargo_starts(tmp_path, monkeypatch):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _cargo_shim(bin_dir, tmp_path / "record")
    monkeypatch.setenv("PATH", f"{bin_dir}:/usr/bin:/bin")
    with pytest.raises(node_binary.NodeBinaryError):
        node_binary.build(tmp_path)
    assert not (tmp_path / "record.argv").exists()
    assert json.dumps({}) == "{}"


def test_a_commit_that_changes_nothing_the_node_is_compiled_from_shares_the_built_binary(tmp_path, monkeypatch):
    compiled = []

    def cargo(source, **kw):
        compiled.append(source)
        made = tmp_path / "made"
        made.write_bytes(b"node %d" % len(compiled))
        return made

    monkeypatch.setattr(node_binary, "build", cargo)
    monkeypatch.setattr(node_launch, "smoke", lambda prefix: None)
    built = []
    monkeypatch.setattr(runtime_store, "candidates", lambda root=None: built)

    def add(source, name):
        tree = SimpleNamespace(prefix=tmp_path / name)
        node_build.add_to(tree, source, "a" * 40)
        built.insert(0, tree)
        return node_binary.location(tree.prefix)

    source = _tree(tmp_path, "one")
    first = add(source, "first")
    (source / "app" / "poolhouse-node" / "tests").mkdir()
    (source / "app" / "poolhouse-node" / "tests" / "t.rs").write_text("a test", encoding="utf-8")
    second = add(source, "second")
    assert len(compiled) == 1 and second.stat().st_ino == first.stat().st_ino
    assert node_binary.verified(tmp_path / "second")
    (source / "app" / "poolhouse-node" / "Cargo.toml").write_text("[package]\nname='x'\n", encoding="utf-8")
    third = add(source, "third")
    assert len(compiled) == 2 and third.read_bytes() == b"node 2" and first.read_bytes() == b"node 1"
    assert compiled[0] == compiled[1], "cargo names its output by the source path, so every build compiles from one path"


def test_every_file_a_crate_includes_from_outside_itself_is_a_node_input():
    """The node is built from a copy holding `node_binary.INPUTS` alone, and rebuilt only when they change."""
    root = Path(__file__).resolve().parents[1]
    held = set(node_binary.input_files(root))
    assert held
    outside = []
    for source in sorted(path for path in held if path.suffix == ".rs" and not path.name.endswith("_tests.rs")):
        for named in re.findall(r'include(?:_str|_bytes)?!\(\s*"([^"]+)"', source.read_text(encoding="utf-8")):
            included = (source.parent / named).resolve()
            if included not in held:
                outside.append(f"{source.relative_to(root)}: {named}")
    assert not outside
