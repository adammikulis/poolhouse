"""The rules the second batch of written jobs (docs/cards/*.toml) hand the local model, held as tests.

Same use as tests/test_card_rules.py: a job's `check` runs these beside the tests the model writes for the outcome, so a stated rule the model
breaks fails the check even when its own tests pass. Every test here passes on the tree as it is and goes on passing: one that names a file a job creates passes until the file is there and
holds its rules once it is. What a job must bring about is a test the job's own task hands the model to copy, written first and seen to fail. A pin (the digest of a test a job must not touch) changes on purpose, in the change that changes what it pins.
"""

from __future__ import annotations

import ast
import hashlib
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

from gates import local_imports  # noqa: E402


def tree_of(path: str) -> ast.Module:
    return ast.parse((ROOT / path).read_text(encoding="utf-8"))


def deferred(path: str) -> list[str]:
    """The function-level imports the `local-imports` gate counts in ``path``, as ``path:line``."""
    return [f"{f.path}:{f.line}" for f in local_imports.find(ROOT) if str(f.path).replace("\\", "/").endswith(path)]


def handlers(path: str) -> list[ast.ExceptHandler]:
    return [node for node in ast.walk(tree_of(path)) if isinstance(node, ast.ExceptHandler)]


def kinds(handler: ast.ExceptHandler) -> list[str]:
    """The exception names a handler catches, dotted as written; empty for a bare ``except``."""
    if handler.type is None:
        return []
    return [ast.unparse(each) for each in (handler.type.elts if isinstance(handler.type, ast.Tuple) else [handler.type])]


def broad(path: str) -> list[int]:
    """The lines of the handlers in ``path`` that catch `Exception` or `BaseException`, or everything."""
    return [each.lineno for each in handlers(path)
            if not kinds(each) or any(name.split(".")[-1] in ("Exception", "BaseException") for name in kinds(each))]


def digest(path: str) -> str:
    return hashlib.sha256((ROOT / path).read_bytes()).hexdigest()


def function(path: str, name: str) -> ast.FunctionDef:
    [found] = [node for node in ast.walk(tree_of(path)) if isinstance(node, ast.FunctionDef) and node.name == name]
    return found


# --- split-fleet-work-run ---------------------------------------------------------------------------------------------------------------------

WORK = "src/poolhouse/fleet/work.py"


def test_fleet_work_run_keeps_its_signature_and_the_module_its_names():
    run = function(WORK, "run").args
    assert [each.arg for each in (*run.args, *run.kwonlyargs)] == ["units", "members", "kind", "score", "retries", "poll_s", "rates", "held", "on_event"]
    assert [ast.unparse(each) for each in run.kw_defaults] == ["''", "None", "1", '2.0', "None", "None", "None"]
    [exported] = [node for node in tree_of(WORK).body if isinstance(node, ast.Assign) and ast.unparse(node.targets[0]) == "__all__"]
    assert ast.literal_eval(exported.value) == ["Placement", "Unit", "run"]


def test_fleet_work_says_the_same_five_things_and_adds_no_import_inside_a_function():
    said = {call.args[0].value for call in ast.walk(tree_of(WORK)) if isinstance(call, ast.Call) and call.args
            and isinstance(call.args[0], ast.Constant) and isinstance(call.args[0].value, str)
            and getattr(call.func, "id", getattr(call.func, "attr", "")) == "emit"}
    assert said == {"start", "done", "fail", "quarantine", "unplaceable"}
    assert deferred("src/poolhouse/fleet/work.py") == []


def test_fleet_work_keeps_its_three_broad_handlers_with_their_marks_and_adds_none():
    assert len(broad(WORK)) == 3
    assert (ROOT / WORK).read_text(encoding="utf-8").count("noqa: BLE001") == 2


def test_the_fleet_work_tests_are_the_ones_that_were_written():
    assert digest("tests/test_fleet_work.py") == "ed09418773f63d560bdbc2618bb634ace3e1c53e0e47a6891a466f1356ee990e"


# --- the jobs that add a focused test file for a module with none -------------------------------------------------------------------------------

def covers(test_file: str, names: tuple[str, ...], minimum: int) -> None:
    """The test file exists, holds ``minimum`` tests, names each of ``names`` and fakes nothing: no mock library, no ``setattr`` on a module."""
    path = ROOT / test_file
    if not path.is_file():
        return  # until the job writes it; the job's check names the file itself, and a missing file fails that
    tree = ast.parse(path.read_text(encoding="utf-8"))
    tests = [node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef) and node.name.startswith("test_")]
    assert len(tests) >= minimum, f"{len(tests)} tests, at least {minimum} wanted"
    seen = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)} | {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}
    assert [name for name in names if name not in seen] == [], "a name of the module no test uses"
    text = path.read_text(encoding="utf-8")
    assert "unittest.mock" not in text and "MagicMock" not in text and ".setattr(" not in text, "tests of these modules run the real code, with no stand-in"
    assert len({test.name for test in tests}) == len(tests), "two tests share a name"


def test_member_rows_tests_name_both_functions_and_fake_nothing():
    covers("tests/test_fleet_member_rows.py", ("named_apart", "sweep_argv"), 8)


def test_agent_filter_tests_name_all_three_functions_and_the_refusal():
    covers("tests/test_workspace_agent_filter.py", ("resolve", "mentions", "narrow", "Denied"), 9)


def test_table_state_tests_name_every_function_and_the_table():
    covers("tests/test_serve_tablestate.py", ("Table", "lines", "measure", "_within"), 9)


def test_work_dimensions_tests_name_views_and_both_of_its_filters():
    covers("tests/test_workspace_work_dimensions.py", ("views", "agent", "offset"), 6)


def test_request_fields_tests_name_every_function():
    covers("tests/test_fleet_request_fields.py", ("object_body", "field", "exact_body"), 9)


def test_mlx_reference_tests_name_the_function_and_its_prefix():
    covers("tests/test_serve_mlxref.py", ("is_mlx", "PREFIX"), 5)


# --- docs-service-names-current-files ---------------------------------------------------------------------------------------------------------

SERVICE = "docs/service.md"


def service_text() -> str:
    return (ROOT / SERVICE).read_text(encoding="utf-8")


def test_the_service_note_keeps_its_credit_and_reputation_rows():
    text = service_text()
    for kept in ("| Verified completion credit |", "workspace/task_credit.py", "| Work reputation |", "tests/test_work_reputation.py", "## 1. Product definition"):
        assert kept in text, kept


# --- the two jobs that name the exception a handler catches -----------------------------------------------------------------------------------

NARROW = ("ImportError", "OSError", "ValueError", "AttributeError", "TypeError", "KeyError", "IndexError", "RuntimeError", "struct.error",
          "subprocess.SubprocessError", "subprocess.TimeoutExpired", "psutil.Error", "PackageNotFoundError", "importlib.metadata.PackageNotFoundError")
"""Every name a narrowed handler of these jobs may catch: the exceptions the call can really raise, and none of the broad ones."""


def named_only(path: str) -> None:
    """Every handler of ``path`` catches only names of `NARROW` (or is broad: another test says whether it may be), and none re-raises."""
    for each in handlers(path):
        assert not any(isinstance(node, ast.Raise) for node in ast.walk(each)), (path, each.lineno, "a handler here returns or passes, it does not raise")
        if any(name.split(".")[-1] in ("Exception", "BaseException") for name in kinds(each)) or not kinds(each):
            continue
        assert set(kinds(each)) <= set(NARROW), (path, each.lineno, kinds(each))


def test_hub_memory_keeps_its_five_handlers_and_each_narrowed_one_names_real_exceptions():
    assert len(handlers("src/poolhouse/hub/memory.py")) == 5
    named_only("src/poolhouse/hub/memory.py")
    assert len(deferred("src/poolhouse/hub/memory.py")) <= 1


def test_the_mcp_tool_call_handler_stays_broad_and_the_module_keeps_its_six_handlers():
    assert len(handlers("src/poolhouse/mcp.py")) == 6
    fn = function("src/poolhouse/mcp.py", "call")
    assert any(name.split(".")[-1] == "Exception" for each in handlers("src/poolhouse/mcp.py") if fn.lineno <= each.lineno <= fn.end_lineno
               for name in kinds(each)), "the tool call's handler answers with the error and stays broad"
    assert len(deferred("src/poolhouse/mcp.py")) <= 9


def test_chat_template_keeps_its_two_handlers_and_each_narrowed_one_names_real_exceptions():
    assert len(handlers("src/poolhouse/serve/chat_template.py")) == 2
    named_only("src/poolhouse/serve/chat_template.py")
    assert len(deferred("src/poolhouse/serve/chat_template.py")) <= 2


def test_determinism_keeps_its_five_handlers_and_each_narrowed_one_names_real_exceptions():
    assert len(handlers("src/poolhouse/backend/determinism.py")) == 5
    named_only("src/poolhouse/backend/determinism.py")
    assert deferred("src/poolhouse/backend/determinism.py") == []
