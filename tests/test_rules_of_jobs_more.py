"""The rules the second batch of written jobs (docs/jobs/*.toml) hand the local model, held as tests.

Same use as tests/test_rules_of_jobs.py: a job's `check` runs these beside the tests the model writes for the outcome, so a stated rule the model
breaks fails the check even when its own tests pass. Every test here passes on the tree as it is and goes on passing: one that names a file a job
creates passes until the file is there and holds its rules once it is. What a job must bring about is a test its task hands the model to copy, written
first and seen to fail; the copy is pinned here, statement by statement (comments and layout do not count), so a test that asserts nothing in its place
fails. For a job that writes tests of a module, `proves_the_tests_catch_changes` is the machine proof that they test it: it makes changes to the module
(a flipped comparison, a negated return, a dropped statement, a changed constant) and requires that the new tests fail on at least 70% of them.
"""

from __future__ import annotations

import ast
import hashlib
import os
import subprocess
import sys
import textwrap
from concurrent.futures import ThreadPoolExecutor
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


def is_broad(handler: ast.ExceptHandler) -> bool:
    return not kinds(handler) or any(name.split(".")[-1] in ("Exception", "BaseException") for name in kinds(handler))


def broad(path: str) -> list[int]:
    """The lines of the handlers in ``path`` that catch `Exception` or `BaseException`, or everything."""
    return [each.lineno for each in handlers(path) if is_broad(each)]


def digest(path: str) -> str:
    return hashlib.sha256((ROOT / path).read_bytes()).hexdigest()


def function(path: str, name: str) -> ast.FunctionDef:
    [found] = [node for node in ast.walk(tree_of(path)) if isinstance(node, ast.FunctionDef) and node.name == name]
    return found


def pinned(test_file: str, source: str) -> None:
    """The file ``test_file``, once written, holds every top-level statement and function of ``source`` as it is (compared as syntax, not text)."""
    path = ROOT / test_file
    if not path.is_file():
        return
    held = {ast.unparse(node) for node in ast.parse(path.read_text(encoding="utf-8")).body}
    missing = [ast.unparse(node).splitlines()[0] for node in ast.parse(textwrap.dedent(source)).body if ast.unparse(node) not in held]
    assert missing == [], f"{test_file} must hold, as the task gives them, {missing}"


# --- split-fleet-work-run ---------------------------------------------------------------------------------------------------------------------

WORK = "src/poolhouse/fleet/work.py"
EMITS = {"start": {"unit", "member", "attempt"}, "done": {"unit", "member", "seconds", "rate"}, "fail": {"unit", "member", "state", "error"},
         "quarantine": {"member", "seconds", "strikes"}, "unplaceable": {"unit", "reasons"}}

SPLIT_TEST = '''
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from gates import long_functions


def test_fleet_work_has_no_function_over_80_statements():
    found = [(str(f.path), f.line) for f in long_functions.find(ROOT) if str(f.path).replace("\\\\", "/").endswith("fleet/work.py")]
    assert found == []
'''


def emitted(path: str) -> dict[str, set[str]]:
    seen: dict[str, set[str]] = {}
    for call in ast.walk(tree_of(path)):
        if isinstance(call, ast.Call) and call.args and isinstance(call.args[0], ast.Constant) and isinstance(call.args[0].value, str) \
                and getattr(call.func, "id", getattr(call.func, "attr", "")) == "emit":
            seen.setdefault(call.args[0].value, set()).update(each.arg for each in call.keywords if each.arg)
    return seen


def test_fleet_work_run_keeps_its_signature_and_the_module_its_names():
    run = function(WORK, "run").args
    assert [each.arg for each in (*run.args, *run.kwonlyargs)] == ["units", "members", "kind", "score", "retries", "poll_s", "rates", "held", "on_event"]
    assert [ast.unparse(each) for each in run.kw_defaults] == ["''", "None", "1", '2.0', "None", "None", "None"]
    [exported] = [node for node in tree_of(WORK).body if isinstance(node, ast.Assign) and ast.unparse(node.targets[0]) == "__all__"]
    assert ast.literal_eval(exported.value) == ["Placement", "Unit", "run"]


def test_fleet_work_says_the_same_five_things_with_the_same_keywords_and_adds_no_import_inside_a_function():
    assert emitted(WORK) == EMITS
    assert deferred("src/poolhouse/fleet/work.py") == []


def test_fleet_work_keeps_its_threads_its_stop_and_the_save_after_the_joins():
    text = (ROOT / WORK).read_text(encoding="utf-8")
    assert "daemon=True" in text and "fanout-" in text and "contextlib.suppress(OSError)" in text
    assert text.count("rates.save()") == 1 and text.rfind(".join(") < text.rfind("rates.save()"), "the rates are saved after every thread has been joined"
    assert text.count("BaseException") == 1 and text.count("stop.set()") >= 2, "the interrupt path stays: it is read by the lead, no test reaches it"


def test_fleet_work_keeps_its_three_broad_handlers_with_their_marks_and_adds_none():
    assert len(broad(WORK)) == 3
    assert (ROOT / WORK).read_text(encoding="utf-8").count("noqa: BLE001") == 2
    noqa_marks_only_broad_handlers(WORK)


def test_the_fleet_work_tests_are_the_ones_that_were_written():
    assert digest("tests/test_fleet_work.py") == "ed09418773f63d560bdbc2618bb634ace3e1c53e0e47a6891a466f1356ee990e"


def test_the_fleet_work_split_test_is_the_one_the_task_gives():
    pinned("tests/test_fleet_work_split.py", SPLIT_TEST)


def noqa_marks_only_broad_handlers(path: str) -> None:
    """Every `noqa: BLE001` of ``path`` sits on the line of a handler that is broad: a narrowed handler carries none, and none is left astray."""
    lines = (ROOT / path).read_text(encoding="utf-8").splitlines()
    marked = {number for number, line in enumerate(lines, 1) if "noqa: BLE001" in line}
    on_broad = {each.lineno for each in handlers(path) if is_broad(each)}
    assert marked <= on_broad, f"{path}: a mark of a broad handler on a line that is not one: {sorted(marked - on_broad)}"


# --- the jobs that add a focused test file for a module with none ------------------------------------------------------------------------------------

def written(test_file: str) -> ast.Module | None:
    path = ROOT / test_file
    return ast.parse(path.read_text(encoding="utf-8")) if path.is_file() else None


def covers(test_file: str, names: tuple[str, ...], minimum: int, allowed: tuple[str, ...]) -> None:
    """The test file, once written: ``minimum`` tests each with an assertion, every one of ``names`` used (as a name, an attribute, a keyword or a
    string), imports from the standard library, pytest and ``allowed`` only and none inside a function, no mock library, no ``setattr`` and nothing
    called fake or mock."""
    tree = written(test_file)
    if tree is None:
        return  # until the job writes it; the job's check names the file itself, and a missing file fails that
    tests = [node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef) and node.name.startswith("test_")]
    asserting = [test for test in tests if any(isinstance(each, ast.Assert) or (isinstance(each, ast.Call) and "raises" in ast.unparse(each.func))
                                               for each in ast.walk(test))]
    assert len(asserting) >= minimum, f"{len(asserting)} tests that assert, at least {minimum} wanted"
    assert len({test.name for test in tests}) == len(tests), "two tests share a name"
    seen = ({node.id for node in ast.walk(tree) if isinstance(node, ast.Name)} | {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}
            | {node.arg for node in ast.walk(tree) if isinstance(node, ast.keyword) and node.arg}
            | {node.value for node in ast.walk(tree) if isinstance(node, ast.Constant) and isinstance(node.value, str)})
    assert [name for name in names if name not in seen] == [], "a name of the module that no test uses"
    for function_ in (node for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))):
        assert not any(isinstance(each, (ast.Import, ast.ImportFrom)) for each in ast.walk(function_)), f"{function_.name}: no import inside a function, the standard library's too"
    for node in tree.body:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            for module in ([each.name for each in node.names] if isinstance(node, ast.Import) else [node.module or ""]):
                ok = module.split(".")[0] in sys.stdlib_module_names or module == "pytest" or any(module == one or module.startswith(one + ".") for one in allowed)
                assert ok and not node_is_relative(node), f"{test_file} imports {module}: from the standard library, pytest and {', '.join(allowed)} only"
    text = (ROOT / test_file).read_text(encoding="utf-8")
    assert "unittest.mock" not in text and "MagicMock" not in text and ".setattr(" not in text, "tests of these modules run the real code, with no stand-in"
    defined = [node.name for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.ClassDef))] \
        + [target.id for node in ast.walk(tree) if isinstance(node, ast.Assign) for target in node.targets if isinstance(target, ast.Name)]
    assert [each for each in defined if each.lower().startswith(("fake", "mock", "stub"))] == [], "nothing here is called fake, mock or stub"


def node_is_relative(node: ast.AST) -> bool:
    return isinstance(node, ast.ImportFrom) and bool(node.level)


RUNNER = '''
import importlib, sys, types
name, original, source_file, test_file = sys.argv[1:5]
parent, _, leaf = name.rpartition(".")
package = importlib.import_module(parent)
module = types.ModuleType(name)
module.__file__, module.__package__ = original, parent
exec(compile(open(source_file, encoding="utf-8").read(), original, "exec"), module.__dict__)
sys.modules[name] = module
setattr(package, leaf, module)
import pytest
raise SystemExit(pytest.main([test_file, "-x", "-q", "-p", "no:cacheprovider", "--timeout=20"]))
'''
"""What a mutant run does: the changed module takes the real one's place in `sys.modules`, then the new test file is run on it. Exit 1 means a test failed.
A change that makes a loop never end fails its test after 20 seconds (the tests take under one), inside the outer test's own limit."""

FLIPS = {ast.Lt: ast.GtE, ast.GtE: ast.Lt, ast.Gt: ast.LtE, ast.LtE: ast.Gt, ast.Eq: ast.NotEq, ast.NotEq: ast.Eq, ast.In: ast.NotIn,
         ast.NotIn: ast.In, ast.Is: ast.IsNot, ast.IsNot: ast.Is}


def candidates(tree: ast.Module) -> list[tuple[str, int]]:
    """Every change that can be made to the functions of ``tree``, as (kind, position among the nodes of its walk), in order."""
    found: list[tuple[str, int]] = []
    skipped: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Raise, ast.JoinedStr)):
            skipped |= {id(each) for each in ast.walk(node)}
    skipped |= {id(node.value) for node in ast.walk(tree) if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)}
    inside = {id(each) for top in ast.walk(tree) if isinstance(top, (ast.FunctionDef, ast.AsyncFunctionDef)) for each in ast.walk(top)}
    for number, node in enumerate(ast.walk(tree)):
        if id(node) not in inside or id(node) in skipped:
            continue
        if isinstance(node, ast.Compare) and len(node.ops) == 1 and type(node.ops[0]) in FLIPS:
            found.append(("flip", number))
        elif isinstance(node, ast.BoolOp):
            found.append(("boolop", number))
        elif isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
            found.append(("not", number))
        elif isinstance(node, ast.Return) and node.value is not None and not (isinstance(node.value, ast.Constant) and node.value.value is None):
            found.append(("return", number))
        elif isinstance(node, ast.Constant) and not isinstance(node.value, (type(None), bytes)) and node.value not in ("", 0) and not isinstance(node.value, float):
            found.append(("constant", number))
        elif isinstance(node, (ast.Assign, ast.AugAssign, ast.If, ast.For)) or (isinstance(node, ast.Expr) and not isinstance(node.value, ast.Constant)):
            found.append(("drop", number))
    return found


def mutated(source: str, kind: str, number: int) -> str:
    tree = ast.parse(source)
    nodes = list(ast.walk(tree))
    target = nodes[number]
    if kind == "flip":
        target.ops[0] = FLIPS[type(target.ops[0])]()
    elif kind == "boolop":
        target.op = ast.Or() if isinstance(target.op, ast.And) else ast.And()
    elif kind == "not":
        target.op = ast.UAdd()
    elif kind == "return":
        target.value = ast.Constant(value=None)
    elif kind == "constant":
        value = target.value
        target.value = (not value) if isinstance(value, bool) else value + 1 if isinstance(value, int) else value + "x"
    elif kind == "drop":
        for parent in nodes:
            for field in ("body", "orelse", "finalbody"):
                held = getattr(parent, field, None)
                if isinstance(held, list) and target in held and len(held) > 1:
                    held[held.index(target)] = ast.Pass()
                    return ast.unparse(ast.fix_missing_locations(tree))
        return source  # the only statement of its block: not a change worth making
    return ast.unparse(ast.fix_missing_locations(tree))


def chosen(found: list[tuple[str, int]], most: int = 12) -> list[tuple[str, int]]:
    """At most ``most`` of ``found``, spread over the module and over the kinds of change."""
    by_kind: dict[str, list[tuple[str, int]]] = {}
    for each in found:
        by_kind.setdefault(each[0], []).append(each)
    picked: list[tuple[str, int]] = []
    while len(picked) < min(most, len(found)):
        for kind in sorted(by_kind):
            if by_kind[kind] and len(picked) < most:
                held = by_kind[kind]
                picked.append(held.pop(len(held) // 2))
    return picked


def proves_the_tests_catch_changes(test_file: str, module_file: str, scratch: Path) -> None:
    """Run ``test_file`` on the module as it is (it passes), then on up to 12 changed copies of it; at least 70% must fail it, of at least 8 where
    the module offers that many."""
    if not (ROOT / test_file).is_file():
        return
    source = (ROOT / module_file).read_text(encoding="utf-8")
    name = ".".join(Path(module_file).with_suffix("").parts[1:])
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(ROOT / "src"), str(ROOT / "tests")])}

    def run(label: str, text: str) -> tuple[str, int, str]:
        one = scratch / f"{label}.py"
        one.write_text(text, encoding="utf-8")
        done = subprocess.run([sys.executable, "-c", RUNNER, name, str(ROOT / module_file), str(one), str(ROOT / test_file)], cwd=ROOT, env=env,
                              capture_output=True, text=True, check=False, timeout=900)
        return label, done.returncode, (done.stdout + done.stderr)[-1500:]

    _, code, said = run("unchanged", source)
    assert code == 0, f"{test_file} does not pass on {module_file} as it is:\n{said}"
    picks = chosen(candidates(ast.parse(source)))
    texts = {f"{kind}-{number}": mutated(source, kind, number) for kind, number in picks}
    texts = {each: text for each, text in texts.items() if text != source}
    assert len(texts) >= min(8, len(candidates(ast.parse(source)))), f"{module_file} offers {len(texts)} changes: too few to judge the tests by"
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda each: run(each[0], each[1]), texts.items()))
    odd = [(each[0], each[2]) for each in results if each[1] not in (0, 1)]
    assert odd == [], f"a run of a changed module did not finish as a test run: {odd[:1]}"
    killed = [each[0] for each in results if each[1] == 1]
    kept = [each[0] for each in results if each[1] == 0]
    assert len(killed) >= 0.7 * len(results), f"{test_file} fails on {len(killed)} of {len(results)} changes to {module_file}; it passes on {kept}: assert what these change"


MEMBER_ROWS = ("tests/test_fleet_member_rows.py", "src/poolhouse/fleet/member_rows.py")
AGENT_FILTER = ("tests/test_workspace_agent_filter.py", "src/poolhouse/workspace/agent_filter.py")
TABLE_STATE = ("tests/test_serve_tablestate.py", "src/poolhouse/serve/tablestate.py")
WORK_DIMENSIONS = ("tests/test_workspace_work_dimensions.py", "src/poolhouse/workspace/work_dimensions.py")
REQUEST_FIELDS = ("tests/test_fleet_request_fields.py", "src/poolhouse/fleet/request_fields.py")
MLX_REFERENCE = ("tests/test_serve_mlxref.py", "src/poolhouse/serve/mlxref.py")


def test_member_rows_tests_name_both_functions_and_fake_nothing():
    covers(MEMBER_ROWS[0], ("named_apart", "sweep_argv"), 8, ("poolhouse.fleet.member_rows",))


def test_member_rows_tests_fail_when_the_module_is_changed(tmp_path):
    proves_the_tests_catch_changes(*MEMBER_ROWS, tmp_path)


def test_agent_filter_tests_name_all_three_functions_and_the_refusal():
    covers(AGENT_FILTER[0], ("resolve", "mentions", "narrow", "Denied"), 9, ("poolhouse.workspace.agent_filter", "poolhouse.errors"))


def test_agent_filter_tests_fail_when_the_module_is_changed(tmp_path):
    proves_the_tests_catch_changes(*AGENT_FILTER, tmp_path)


def test_table_state_tests_name_every_function_and_the_table():
    covers(TABLE_STATE[0], ("Table", "lines", "measure", "_within"), 9, ("poolhouse.serve.tablestate", "poolhouse.serve.tensors", "gguf", "numpy"))


def test_table_state_tests_fail_when_the_module_is_changed(tmp_path):
    proves_the_tests_catch_changes(*TABLE_STATE, tmp_path)


def test_work_dimensions_tests_name_views_and_both_of_its_filters():
    covers(WORK_DIMENSIONS[0], ("views", "agent", "offset"), 6, ("poolhouse.workspace.work_dimensions",))


def test_work_dimensions_tests_fail_when_the_module_is_changed(tmp_path):
    proves_the_tests_catch_changes(*WORK_DIMENSIONS, tmp_path)


def test_request_fields_tests_name_every_function():
    covers(REQUEST_FIELDS[0], ("object_body", "field", "exact_body"), 9, ("poolhouse.fleet.request_fields",))


def test_request_fields_tests_fail_when_the_module_is_changed(tmp_path):
    proves_the_tests_catch_changes(*REQUEST_FIELDS, tmp_path)


def test_mlx_reference_tests_name_the_function_and_its_prefix():
    covers(MLX_REFERENCE[0], ("is_mlx", "PREFIX"), 5, ("poolhouse.serve.mlxref",))


def test_mlx_reference_tests_fail_when_the_module_is_changed(tmp_path):
    proves_the_tests_catch_changes(*MLX_REFERENCE, tmp_path)


# --- docs-service-names-current-files ---------------------------------------------------------------------------------------------------------

SERVICE = "docs/service.md"

SERVICE_TEST = '''
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TEXT = (ROOT / "docs" / "service.md").read_text(encoding="utf-8")


def test_every_python_file_the_service_note_names_is_in_the_tree():
    gone = []
    for number, line in enumerate(TEXT.splitlines(), 1):
        for token in re.findall(r"`([\\w./-]+\\.py)`", line):
            if not any((ROOT / base / token).is_file() for base in ("", "src/poolhouse")):
                gone.append(f"{number}: {token}")
    assert gone == []


def test_the_service_note_says_work_dimensions_landed():
    assert "unlanded" not in TEXT.lower()
    assert "133dd374" not in TEXT and "03d09c55" not in TEXT
    assert "on those commits" not in TEXT and "feat/board-history-pages" not in TEXT
    [row] = [line for line in TEXT.splitlines() if line.startswith("| Actor and model-runtime views |")]
    assert "workspace/work_dimensions.py" in row and "**Unlanded.**" not in row
    assert row.split("|")[3].strip().startswith("Yes.")
'''


def test_the_service_note_keeps_its_credit_and_reputation_rows():
    text = (ROOT / SERVICE).read_text(encoding="utf-8")
    for kept in ("| Verified completion credit |", "workspace/job_credit.py", "| Work reputation |", "tests/test_work_reputation.py", "## 1. Product definition"):
        assert kept in text, kept


def test_the_service_note_test_is_the_one_the_task_gives():
    pinned("tests/test_service_note_current.py", SERVICE_TEST)


# --- the two jobs that name the exception a handler catches -----------------------------------------------------------------------------------

BROAD_HEAD = '''
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from gates import broad_excepts


def broad_in(name):
    return [f.line for f in broad_excepts.find(ROOT) if str(f.path).replace("\\\\", "/").endswith(name)]
'''

MEMORY_TEST = BROAD_HEAD + '''

def test_hub_memory_has_no_broad_except_and_no_mark_for_one():
    assert broad_in("poolhouse/hub/memory.py") == []
    assert "BLE001" not in (ROOT / "src" / "poolhouse" / "hub" / "memory.py").read_text(encoding="utf-8")


def test_mcp_keeps_only_the_tool_call_handler_broad_and_its_one_mark():
    assert len(broad_in("poolhouse/mcp.py")) == 1
    assert (ROOT / "src" / "poolhouse" / "mcp.py").read_text(encoding="utf-8").count("BLE001") == 1
'''

CHAT_TEST = BROAD_HEAD + '''

def test_chat_template_and_determinism_have_no_broad_except_and_no_mark_for_one():
    for name in ("poolhouse/serve/chat_template.py", "poolhouse/backend/determinism.py"):
        assert broad_in(name) == []
        assert "BLE001" not in (ROOT / "src" / name).read_text(encoding="utf-8")
'''

MEMORY_KINDS = {"ImportError", "OSError", "ValueError", "AttributeError", "TypeError", "subprocess.SubprocessError", "subprocess.TimeoutExpired", "RuntimeError", "LookupError"}
CHAT_KINDS = {"OSError", "ValueError", "KeyError", "IndexError", "TypeError", "AttributeError", "OverflowError", "MemoryError"}
DETERMINISM_KINDS = {"ImportError", "AttributeError", "RuntimeError", "TypeError"}
"""The names a narrowed handler of each file may catch: the exceptions its call can really raise, and none of the broad ones. For memory.py `psutil.Error` is
not one: `import psutil` is inside the try, so a handler that names it fails with `UnboundLocalError` where the import itself fails."""


def named_only(path: str, allowed: set[str]) -> None:
    """Every handler of ``path`` is a broad one (another test says whether it may be) or catches only names of ``allowed``, and none re-raises."""
    for each in handlers(path):
        assert not any(isinstance(node, ast.Raise) for node in ast.walk(each)), (path, each.lineno, "a handler here returns or passes, it does not raise")
        if not is_broad(each):
            assert set(kinds(each)) <= allowed, (path, each.lineno, kinds(each))


def test_hub_memory_keeps_its_five_handlers_and_each_narrowed_one_names_real_exceptions():
    path = "src/poolhouse/hub/memory.py"
    assert len(handlers(path)) == 5
    named_only(path, MEMORY_KINDS)
    noqa_marks_only_broad_handlers(path)
    top_level = any(isinstance(node, ast.Import) and any(each.name == "psutil" for each in node.names) for node in tree_of(path).body)
    assert top_level or not any("psutil.Error" in kinds(each) for each in handlers(path)), "psutil is imported inside the try: a handler cannot name psutil.Error"
    assert len(deferred(path)) <= 1


def test_the_mcp_version_handler_names_one_exception_the_tool_call_handler_stays_broad_and_the_module_keeps_its_six_handlers():
    path = "src/poolhouse/mcp.py"
    assert len(handlers(path)) == 6
    version = function(path, "_version")
    [mine] = [each for each in handlers(path) if version.lineno <= each.lineno <= version.end_lineno]
    assert kinds(mine) in (["Exception"], ["PackageNotFoundError"], ["importlib.metadata.PackageNotFoundError"]), kinds(mine)
    call = function(path, "call")
    assert any(name == "Exception" for each in handlers(path) if call.lineno <= each.lineno <= call.end_lineno for name in kinds(each)), \
        "the tool call's handler answers with the error and stays broad"
    noqa_marks_only_broad_handlers(path)
    assert len(deferred(path)) <= 9


def test_the_memory_and_mcp_test_is_the_one_the_task_gives():
    pinned("tests/test_narrowed_excepts_memory.py", MEMORY_TEST)


def test_chat_template_keeps_its_two_handlers_and_each_narrowed_one_names_real_exceptions():
    path = "src/poolhouse/serve/chat_template.py"
    assert len(handlers(path)) == 2
    named_only(path, CHAT_KINDS)
    noqa_marks_only_broad_handlers(path)
    assert len(deferred(path)) <= 2


def test_determinism_keeps_its_five_handlers_and_each_narrowed_one_names_real_exceptions():
    path = "src/poolhouse/backend/determinism.py"
    assert len(handlers(path)) == 5
    named_only(path, DETERMINISM_KINDS)
    noqa_marks_only_broad_handlers(path)
    assert deferred(path) == []


def test_the_chat_template_and_determinism_test_is_the_one_the_task_gives():
    pinned("tests/test_serve_chat_template_unreadable.py", CHAT_TEST)
