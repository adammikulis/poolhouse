"""The two size gates: a file over the limit fails, and there is no allowance to record."""

from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "scripts"))

import gates  # noqa: E402
import generate_node_contract  # noqa: E402
from gates import deep_components, deep_files  # noqa: E402


def plant(root: Path, name: str, lines: int) -> Path:
    """Write a file of exactly that many lines under src/poolhouse."""
    path = root / "src" / "poolhouse" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(f"x{i} = {i}" for i in range(lines)) + "\n", encoding="utf-8")
    return path


@pytest.mark.parametrize("checker,suffix", [(deep_files, ".py"), (deep_components, ".css")],
                         ids=lambda v: getattr(v, "NAME", v))
def test_a_file_at_the_limit_is_not_a_finding(checker, suffix, tmp_path) -> None:
    plant(tmp_path, f"exactly{suffix}", checker.LIMIT)
    assert checker.find(tmp_path) == []


@pytest.mark.parametrize("checker,suffix", [(deep_files, ".py"), (deep_components, ".css")],
                         ids=lambda v: getattr(v, "NAME", v))
def test_one_line_over_the_limit_is_a_finding_that_names_the_length(checker, suffix,
                                                                   tmp_path) -> None:
    plant(tmp_path, f"over{suffix}", checker.LIMIT + 1)
    found = checker.find(tmp_path)
    assert [f.path for f in found] == [f"src/poolhouse/over{suffix}"]
    assert found[0].detail == f"{checker.LIMIT + 1} lines"


@pytest.mark.parametrize("checker,suffix", [(deep_files, ".py"), (deep_components, ".css")],
                         ids=lambda v: getattr(v, "NAME", v))
def test_every_file_over_the_limit_is_counted(checker, suffix, tmp_path) -> None:
    for i in range(3):
        plant(tmp_path, f"deep{i}{suffix}", checker.LIMIT + 100)
    plant(tmp_path, f"shallow{suffix}", 10)
    assert len(checker.find(tmp_path)) == 3


@pytest.mark.parametrize("checker,suffix", [(deep_files, ".py"), (deep_components, ".css")],
                         ids=lambda v: getattr(v, "NAME", v))
def test_a_file_that_grows_past_the_limit_becomes_a_finding(checker, suffix, tmp_path) -> None:
    plant(tmp_path, f"growing{suffix}", checker.LIMIT)
    assert checker.find(tmp_path) == []
    grown = tmp_path / "grown"
    plant(grown, f"growing{suffix}", checker.LIMIT + 1)
    assert len(checker.find(grown)) == 1


@pytest.mark.parametrize("checker", [deep_files, deep_components], ids=lambda c: c.NAME)
def test_the_size_gates_allow_nothing(checker) -> None:
    """A budget is an allowance; these two grant none, so they carry no number."""
    assert checker.NAME in gates.hard()
    recorded = json.loads((REPO / "budgets.json").read_text(encoding="utf-8"))
    assert checker.NAME not in recorded


@pytest.mark.parametrize("checker", [deep_files, deep_components], ids=lambda c: c.NAME)
def test_the_limit_a_gate_counts_is_the_limit_the_edit_guard_refuses(checker) -> None:
    guard = REPO / "scripts" / "hooks" / "claude-edit-guard"
    loader = importlib.machinery.SourceFileLoader("_poolhouse_edit_guard", str(guard))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    limits = module.line_limits()
    named = {suffix: limit for suffix, (limit, metric) in limits.items()
             if metric == checker.NAME}
    assert named, f"the edit guard refuses nothing for {checker.NAME}"
    for suffix, limit in named.items():
        assert limit == checker.LIMIT, f"{suffix} refused at {limit}, counted at {checker.LIMIT}"


def put(root: Path, where: str, lines: int, head: str = "") -> None:
    """Write a file of exactly that many lines, the first of them `head` when given."""
    path = root / where
    path.parent.mkdir(parents=True, exist_ok=True)
    body = ([head] if head else []) + ["x"] * (lines - bool(head))
    path.write_text("\n".join(body) + "\n", encoding="utf-8")


WIDENED = [("tests/test_big.py", ""), ("tests/nested/helper.py", ""), ("scripts/big.py", ""),
           ("scripts/tool", "#!/usr/bin/env python3"), ("app/node/src/big.rs", ""),
           ("app/node/tests/big.rs", ""),
           ("tests/test_words.py", '"""Briefings carry the generated standards."""')]


@pytest.mark.parametrize("where,head", WIDENED, ids=[w for w, _ in WIDENED])
def test_tests_scripts_and_hand_written_rust_are_held_to_the_limit(where, head, tmp_path) -> None:
    put(tmp_path, where, deep_files.LIMIT + 1, head)
    assert [f.path for f in deep_files.find(tmp_path)] == [where]
    assert not any(where in line for line in deep_files.notes(tmp_path))
    near = tmp_path / "near"
    put(near, where, deep_files.WARN + 1, head)
    assert any(where in line for line in deep_files.notes(near))


CLAIMS = [("src/poolhouse/guard.py", '"""Keeps the files agents do not edit."""'),
          ("src/poolhouse/made.py", "# Generated by a script."), ("tests/made.py", '"""Generated from a schema."""'),
          ("scripts/made.py", "# @generated"), ("app/node/src/table.rs", "// DO NOT EDIT"),
          ("app/node/src/contract.rs", "// Generated by hand."),
          ("app/poolhouse-node/src/hand.rs", "// Generated by scripts/generate_node_contract.py.")]


@pytest.mark.parametrize("where,head", CLAIMS, ids=[w for w, _ in CLAIMS])
def test_a_hand_written_file_cannot_exempt_itself_by_its_header(where, head, tmp_path) -> None:
    put(tmp_path, where, deep_files.LIMIT + 1, head)
    assert [f.path for f in deep_files.find(tmp_path)] == [where]


def test_generator_outputs_and_built_files_are_left_out(tmp_path) -> None:
    for where, head in (("app/poolhouse-node/src/contract.rs", "// Generated by scripts/generate_node_contract.py."),
                        ("app/poolhouse-node/src/contract_types/core.rs", "// Generated by scripts/generate_node_contract.py."),
                        ("app/node/target/debug/out.rs", ""), ("app/node/src/lib.kt", ""), ("scripts/notes.txt", "#!x")):
        put(tmp_path, where, deep_files.LIMIT + 1, head)
    put(tmp_path, "app/poolhouse-node/src/contract_launch_data.rs", deep_files.LIMIT + 1, "//! Written by hand.")
    assert [f.path for f in deep_files.find(tmp_path)] == ["app/poolhouse-node/src/contract_launch_data.rs"]
    assert deep_files.notes(tmp_path) == []


def test_every_rust_file_the_generator_writes_is_left_out_and_only_there() -> None:
    written = {path.relative_to(REPO).as_posix(): text for path, text in generate_node_contract.outputs(REPO).items()
               if path.suffix == ".rs" and path.is_relative_to(REPO / "app")}
    assert written
    for where, text in written.items():
        assert not deep_files.covers(where, text), where
        assert deep_files.covers("app/poolhouse-node/src/hand.rs", text), where
