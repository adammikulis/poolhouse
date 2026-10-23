"""The runtime deploy is a local layer under a boundary: the modules that build, verify and select a runtime import nothing of the board,
the authority registry, coordination, a session, the node or the review of an unmerged commit, so they run on a machine that has none of them."""

from __future__ import annotations

import ast
import inspect
from pathlib import Path

import pytest

from poolhouse import runtime_cli, runtime_deploy

SOURCE = Path(__file__).resolve().parents[1] / "src" / "poolhouse"
LOCAL = ("runtime_deploy", "runtime_bridges", "runtime_trust", "runtime_source", "runtime_git", "runtime_store",
         "runtime_launchers", "runtime_coalesce", "runtime_identity")
"""The modules of the deploy that sit below `runtime_cli`."""
FORBIDDEN = ("poolhouse.board", "poolhouse.authority", "poolhouse.coordination", "poolhouse.workspace", "poolhouse.sentinel",
             "poolhouse.runtime_unmerged", "poolhouse.runtime_board", "poolhouse.runtime_cli", "poolhouse.runtime_host",
             "poolhouse.node_launch", "poolhouse.node_supervise", "poolhouse.node_pool", "poolhouse.build_update")
REMOVED_FLAGS = ("--force-build", "--settle", "--now", "--wait", "--await-published")


def imported(text: str) -> set[str]:
    """Every module a source text imports, `from poolhouse import x` as `poolhouse.x`, wherever in the file the import is."""
    found: set[str] = set()
    for node in ast.walk(ast.parse(text)):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            found.add(node.module)
            found.update(f"{node.module}.{alias.name}" for alias in node.names)
    return found


def forbidden_in(text: str) -> list[str]:
    return sorted(name for name in imported(text)
                  if any(name == bad or name.startswith(bad + ".") for bad in FORBIDDEN) or name.rpartition(".")[2] == "session")


@pytest.mark.parametrize("module", LOCAL)
def test_a_module_of_the_local_layer_imports_nothing_of_the_board_authority_session_or_node(module):
    assert forbidden_in((SOURCE / f"{module}.py").read_text(encoding="utf-8")) == []


@pytest.mark.parametrize("line", ["from poolhouse.board import session", "from poolhouse import authority", "import poolhouse.coordination.cli",
                                  "from poolhouse.board.client import NodeError", "from poolhouse import runtime_unmerged",
                                  "def f():\n    from poolhouse.workspace import board_cli", "from poolhouse import node_launch"])
def test_the_check_sees_every_form_of_a_forbidden_import(line):
    assert forbidden_in(line)


def test_the_check_lets_the_local_layer_import_its_own_modules():
    assert forbidden_in("from poolhouse import runtime, runtime_git, runtime_store\nfrom poolhouse.activity import writer") == []


def test_the_boundary_is_the_only_module_that_imports_the_authority_registry_the_board_and_the_node():
    modules = {path.stem: forbidden_in(path.read_text(encoding="utf-8")) for path in SOURCE.glob("runtime_*.py")}
    assert modules["runtime_cli"] and modules["runtime_board"]
    assert {name for name, bad in modules.items() if bad} <= {"runtime_cli", "runtime_board", "runtime_unmerged", "runtime_host"}


def test_the_deploy_knows_no_session_claim_backoff_or_forced_build():
    for name in ("acting", "owning", "_needs_session", "_switch_paths", "BACKOFF_S", "_failed_recently", "CLAIM_WAIT_S", "CLAIM_TTL_S"):
        assert not hasattr(runtime_deploy, name), name
    assert "wait_s" not in inspect.signature(runtime_deploy.Plan).parameters
    assert "force_build" not in inspect.signature(runtime_deploy.ensure).parameters
    assert "after_wait" not in inspect.signature(runtime_deploy.ensure).parameters
    assert "claimed" not in inspect.signature(runtime_deploy.switch).parameters


@pytest.mark.parametrize("command", ["ensure", "rollback", "status", "restart-host"])
def test_no_command_takes_a_flag_for_a_claim_a_forced_build_a_settle_or_a_wait_for_a_push(command):
    parser = runtime_cli.GROUP.parser()
    sub = next(action for action in parser._actions if getattr(action, "choices", None)).choices[command]
    flags = {option for action in sub._actions for option in action.option_strings}
    assert not flags & set(REMOVED_FLAGS)
