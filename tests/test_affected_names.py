"""A test reached only through a test helper runs when it writes a name the change reaches, and whenever names cannot say.

Each case is a small repository with a real base commit, so what changed comes from real ``git`` output.
"""

from __future__ import annotations

import ast
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "scripts"))

import affected  # noqa: E402

KIT = """import time

import pytest

LIMIT = 3
'How far `read` and `screen` go: prose after a definition runs nothing.'


def read(leader):
    return leader


def terminal(leader):
    return read(leader) + 1


def other():
    return 2


@pytest.fixture
def reader():
    return read(1)


@pytest.fixture
def quiet():
    return 0


class Node:
    def start(self):
        return 1

    def screen(self):
        return 2


class Handler(dict):
    def format(self):
        return "x"
"""

HOME = """ROOT = "r"


def expand(path):
    return path


def state():
    return 1
"""

USES = """from poolhouse import home


def make():
    return home.expand("x")


def plain():
    return 1
"""

FILES = {
    "tests/__init__.py": "",
    "tests/conftest.py": "",
    "tests/kit.py": KIT,
    "tests/chain_kit.py": "import kit\n\n\ndef chained():\n    return kit.terminal(1)\n\n\ndef unchained():\n    return 1\n",
    "tests/test_reads.py": "from kit import read\n\n\ndef test_it():\n    assert read(1)\n",
    "tests/test_terminal.py": "import kit\n\n\ndef test_it():\n    assert kit.terminal(1)\n",
    "tests/test_other.py": "from kit import other\n\n\ndef test_it():\n    assert other()\n",
    "tests/test_limit.py": "import kit\n\n\ndef test_it():\n    assert kit.LIMIT\n",
    "tests/test_screen.py": "from kit import Node\n\n\ndef test_it():\n    assert Node().screen()\n",
    "tests/test_start.py": "from kit import Node\n\n\ndef test_it():\n    assert Node().start()\n",
    "tests/test_handler.py": "from kit import Handler\n\n\ndef test_it():\n    assert Handler()\n",
    "tests/test_chained.py": "from chain_kit import chained\n\n\ndef test_it():\n    assert chained()\n",
    "tests/test_unchained.py": "from chain_kit import unchained\n\n\ndef test_it():\n    assert unchained()\n",
    "tests/test_plugin_reader.py": "pytest_plugins = ['kit']\n\n\ndef test_it(reader):\n    assert reader\n",
    "tests/test_plugin_quiet.py": "pytest_plugins = ['kit']\n\n\ndef test_it(quiet):\n    assert quiet == 0\n",
    "src/poolhouse/__init__.py": "",
    "src/poolhouse/home.py": HOME,
    "tests/uses_kit.py": USES,
    "tests/test_direct.py": "from poolhouse import home\n\n\ndef test_it():\n    assert home.state()\n",
    "tests/test_make.py": "from uses_kit import make\n\n\ndef test_it():\n    assert make()\n",
    "tests/test_plain.py": "from uses_kit import plain\n\n\ndef test_it():\n    assert plain()\n",
}

KIT_USERS = {f"tests/test_{name}.py" for name in ("reads", "terminal", "other", "limit", "screen", "start", "handler", "chained", "unchained",
                                                  "plugin_reader", "plugin_quiet")}


def git(root: Path, *args: str) -> None:
    subprocess.run(["git", "-c", "user.email=t@t.invalid", "-c", "user.name=t", *args], cwd=root, check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    for rel, text in FILES.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    git(tmp_path, "init", "-q")
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-qm", "base")
    return tmp_path


def edit(root: Path, rel: str, old: str, new: str) -> None:
    text = (root / rel).read_text(encoding="utf-8")
    assert old in text
    (root / rel).write_text(text.replace(old, new), encoding="utf-8")


def chosen(root: Path, *changed: str) -> set[str]:
    return {name for name in affected.select(root, list(changed)).files if name in FILES}


def test_a_changed_helper_function_selects_only_the_tests_that_reach_its_name(repo) -> None:
    edit(repo, "tests/kit.py", "return leader", "return leader + 0")
    assert chosen(repo, "tests/kit.py") == {"tests/test_reads.py", "tests/test_terminal.py", "tests/test_chained.py",
                                            "tests/test_plugin_reader.py"}    # it asks by name for the fixture that reads


def test_a_changed_method_selects_the_tests_that_call_it_and_a_changed_constant_its_readers(repo) -> None:
    edit(repo, "tests/kit.py", "return 2\n\n\nclass Handler", "return 3\n\n\nclass Handler")
    assert chosen(repo, "tests/kit.py") == {"tests/test_screen.py"}
    edit(repo, "tests/kit.py", "LIMIT = 3", "LIMIT = 4")
    assert chosen(repo, "tests/kit.py") == {"tests/test_screen.py", "tests/test_limit.py"}


def test_a_method_of_a_class_with_a_base_selects_every_user_of_the_class(repo) -> None:
    edit(repo, "tests/kit.py", 'return "x"', 'return "y"')
    assert chosen(repo, "tests/kit.py") == {"tests/test_handler.py"}


@pytest.mark.parametrize("old,new", [
    ("LIMIT = 3\n", "LIMIT = 3\nprint(read(1))\n"),                                                    # runs on import
    ("def other():", "@register\ndef other():"),                                                       # a decorator that may register
    ("def other():", "import pytest\n\n\n@pytest.fixture(autouse=True)\ndef other():"),                  # reaches tests that never name it
    ("def other():", "def pytest_configure():"),                                                       # a hook pytest calls
], ids=["module-statement", "decorator", "autouse-fixture", "pytest-hook"])
def test_a_change_no_name_can_bound_keeps_every_test_of_the_helper(repo, old, new) -> None:
    edit(repo, "tests/kit.py", old, new)
    assert chosen(repo, "tests/kit.py") == KIT_USERS


def test_a_test_that_hands_the_helper_on_or_stars_it_is_kept(repo) -> None:
    (repo / "tests/test_limit.py").write_text("import kit\n\n\ndef test_it():\n    assert getattr(kit, 're' + 'ad')(1)\n",
                                              encoding="utf-8")
    (repo / "tests/test_start.py").write_text("from kit import *\n\n\ndef test_it():\n    assert True\n", encoding="utf-8")
    (repo / "tests/test_other.py").write_text("def test_it():\n    assert __import__('tests.kit')\n", encoding="utf-8")
    (repo / "tests/test_plugin_quiet.py").write_text("pytest_plugins = ['kit']\n\n\ndef test_it(request):\n"
                                                     "    assert request.getfixturevalue('qui' + 'et') == 0\n", encoding="utf-8")
    (repo / "tests/test_screen.py").write_text("import kit\n\n\ndef test_it():\n    assert kit.__dict__['re' + 'ad'](1)\n", encoding="utf-8")
    git(repo, "commit", "-qam", "users that write no name")
    edit(repo, "tests/kit.py", "return leader", "return leader + 0")
    assert {"tests/test_limit.py", "tests/test_start.py", "tests/test_other.py", "tests/test_screen.py",
            "tests/test_plugin_quiet.py"} <= chosen(repo, "tests/kit.py")


def test_without_a_base_to_compare_every_test_of_the_helper_is_kept(repo) -> None:
    assert chosen(repo, "tests/kit.py") == KIT_USERS


@pytest.mark.parametrize("old,new", [
    ("return path", "return path or ''"),                           # a function body: product code calls it on a test's behalf
    ('ROOT = "r"', 'ROOT = "s"'),
    ("def state():", "import json\n\n\ndef state():"),
], ids=["body", "constant", "import"])
def test_a_source_change_keeps_every_test_behind_a_helper(repo, old, new) -> None:
    edit(repo, "src/poolhouse/home.py", old, new)
    assert chosen(repo, "src/poolhouse/home.py") == {"tests/test_direct.py", "tests/test_make.py", "tests/test_plain.py"}


def committed(root: Path, **files: str) -> None:
    """Add or replace files of the base; a key is a path with ``__`` for ``/`` and no ``.py``."""
    for name, text in files.items():
        path = root / f"{name.replace('__', '/')}.py"
        path.write_text(text, encoding="utf-8")
    git(root, "add", ".")
    git(root, "commit", "-qm", "more of the base")


def extended(root: Path, more: str, **files: str) -> None:
    committed(root, tests__kit=KIT + more, **files)


def selected(root: Path, *changed: str) -> set[str]:
    return affected.select(root, list(changed)).files


def test_a_fixture_asked_for_under_another_name_keeps_the_tests_that_ask_for_it(repo) -> None:
    extended(repo, '\n\n@pytest.fixture(name="served")\ndef served_fixture():\n    return 5\n',
             tests__test_served="pytest_plugins = ['kit']\n\n\ndef test_it(served):\n    assert served\n")
    edit(repo, "tests/kit.py", "return 5", "return 6")
    assert selected(repo, "tests/kit.py") == {"tests/test_served.py"}


def test_a_fixture_registered_by_assignment_for_every_test_keeps_every_test_of_the_helper(repo) -> None:
    extended(repo, "\n\ndef prepare():\n    return 5\n\n\neverywhere = pytest.fixture(autouse=True)(prepare)\n")
    edit(repo, "tests/kit.py", "return 5", "return 6")
    assert selected(repo, "tests/kit.py") >= KIT_USERS


@pytest.mark.parametrize("more", ["\n\nBUILT = terminal(1)\n", "\n\ndef later(built=read(1)):\n    return built\n",
                                  "\n\nclass Held:\n    built = read(1)\n"], ids=["assignment", "default", "class-body"])
def test_a_call_made_on_import_into_a_changed_function_keeps_every_test_of_the_helper(repo, more) -> None:
    extended(repo, more)
    edit(repo, "tests/kit.py", "return leader", "return leader + 0")
    assert selected(repo, "tests/kit.py") >= KIT_USERS


def test_a_new_definition_that_calls_on_import_keeps_every_test_of_the_helper(repo) -> None:
    edit(repo, "tests/kit.py", "def terminal(leader):", "BUILT = read(2)\n\n\ndef terminal(leader):")
    assert selected(repo, "tests/kit.py") >= KIT_USERS


@pytest.mark.parametrize("takes", ["from kit import other\n", "import kit\n\n\ndef one(value=kit.other):\n    return value\n"],
                         ids=["import", "default"])
def test_a_removed_name_another_helper_still_takes_on_import_keeps_that_helpers_tests(repo, takes) -> None:
    committed(repo, tests__named_kit=takes + "\n\ndef two():\n    return 2\n",
              tests__test_one="from named_kit import two\n\n\ndef test_it():\n    assert two()\n")
    edit(repo, "tests/kit.py", "def other():", "def another():")
    assert "tests/test_one.py" in selected(repo, "tests/kit.py")


@pytest.mark.parametrize("autouse", [False, True], ids=["asked-for", "autouse"])
def test_a_conftest_fixture_that_calls_a_helper_carries_its_names(repo, autouse) -> None:
    decorator = "@pytest.fixture(autouse=True)" if autouse else "@pytest.fixture"
    committed(repo, tests__conftest=f"import pytest\n\n\n{decorator}\ndef world():\n    from kit import read\n\n    return read(1)\n",
              tests__test_other="from kit import other\n\n\ndef test_it(world):\n    assert other()\n")
    edit(repo, "tests/kit.py", "return leader", "return leader + 0")
    assert "tests/test_other.py" in selected(repo, "tests/kit.py")


@pytest.mark.parametrize("path", ["tests/scene/world.py", "tests/test_world.py"], ids=["a-folder-of-tests", "another-test-file"])
def test_test_code_the_graph_does_not_step_through_carries_the_names_it_uses(repo, path) -> None:
    (repo / path).parent.mkdir(exist_ok=True)
    (repo / path).write_text("from kit import read\n\n\ndef stage():\n    return read(1)\n", encoding="utf-8")
    module = path.removesuffix(".py").replace("/", ".")
    committed(repo, tests__test_staged=f"from kit import other\nfrom {module} import stage\n\n\ndef test_it():\n    assert other() and stage()\n")
    edit(repo, "tests/kit.py", "return leader", "return leader + 0")
    assert "tests/test_staged.py" in selected(repo, "tests/kit.py")


def test_a_helper_fixture_that_stands_in_for_one_the_conftest_takes_keeps_every_test_of_the_helper(repo) -> None:
    extended(repo, "\n\n@pytest.fixture\ndef account():\n    return 5\n",
             tests__conftest="import pytest\n\n\n@pytest.fixture\ndef account():\n    return 1\n\n\n"
                             "@pytest.fixture(autouse=True)\ndef signed_in(account):\n    return account\n")
    edit(repo, "tests/kit.py", "return 5", "return 6")
    assert selected(repo, "tests/kit.py") >= KIT_USERS


def test_a_method_the_product_also_names_may_stand_in_for_it_and_keeps_every_user_of_the_class(repo) -> None:
    committed(repo, src__poolhouse__real="class Real:\n    def screen(self):\n        return 0\n")
    edit(repo, "tests/kit.py", "return 2\n\n\nclass Handler", "return 3\n\n\nclass Handler")
    assert selected(repo, "tests/kit.py") >= {"tests/test_screen.py", "tests/test_start.py"}


@pytest.mark.parametrize("asks", ["def service(reader):\n    return reader\n",
                                  "def service(request):\n    return request.getfixturevalue('reader')\n"],
                         ids=["parameter", "by-name"])
def test_a_helper_that_asks_for_a_fixture_of_the_changed_helper_carries_it(repo, asks) -> None:
    """pytest links the two helpers by the fixture's name; neither imports the other."""
    committed(repo, tests__service_kit="import pytest\n\n\n@pytest.fixture\n" + asks,
              tests__test_served="pytest_plugins = ['kit', 'service_kit']\n\n\ndef test_it(service):\n    assert service\n")
    edit(repo, "tests/kit.py", "return leader", "return leader + 0")
    assert "tests/test_served.py" in selected(repo, "tests/kit.py")


def test_an_ordinary_argument_of_a_fixtures_name_links_no_helper(repo) -> None:
    committed(repo, tests__plain_kit="def shown(reader):\n    return reader.screen()\n",
              tests__test_shown="from kit import other\nfrom plain_kit import shown\n\n\ndef test_it():\n    assert other() and shown\n")
    edit(repo, "tests/kit.py", "return read(1)", "return read(2)")    # the body of the fixture ``reader``
    assert "tests/test_shown.py" not in selected(repo, "tests/kit.py")


def test_a_fixture_renamed_by_its_alias_keeps_the_tests_that_ask_for_the_old_one(repo) -> None:
    extended(repo, '\n\n@pytest.fixture(name="served")\ndef served_fixture():\n    return 5\n',
             tests__test_served="pytest_plugins = ['kit']\n\n\ndef test_it(served):\n    assert served\n")
    edit(repo, "tests/kit.py", 'name="served"', 'name="handed"')
    assert "tests/test_served.py" in selected(repo, "tests/kit.py")


def test_a_fixture_no_longer_run_for_every_test_keeps_every_test_of_the_helper(repo) -> None:
    extended(repo, "\n\n@pytest.fixture(autouse=True)\ndef everywhere():\n    return 5\n")
    edit(repo, "tests/kit.py", "@pytest.fixture(autouse=True)\ndef everywhere", "@pytest.fixture\ndef everywhere")
    assert selected(repo, "tests/kit.py") >= KIT_USERS


def test_a_call_no_longer_made_on_import_keeps_every_test_of_the_helper(repo) -> None:
    extended(repo, "\n\nSEEN = []\nFIRST = SEEN.append(5)\n")
    edit(repo, "tests/kit.py", "FIRST = SEEN.append(5)", "FIRST = None")
    assert selected(repo, "tests/kit.py") >= KIT_USERS


def test_a_changed_method_of_a_class_a_decorator_may_register_keeps_every_test(repo) -> None:
    extended(repo, "\n\nSEEN = []\n\n\ndef record(cls):\n    SEEN.append(cls)\n    return cls\n\n\n"
                   "@record\nclass Recorded:\n    def recorded_answer(self):\n        return 5\n")
    edit(repo, "tests/kit.py", "return 5", "return 6")
    assert selected(repo, "tests/kit.py") >= KIT_USERS


def test_a_changed_star_import_keeps_every_test_of_the_helper(repo) -> None:
    committed(repo, tests__one_kit="def shared():\n    return 1\n", tests__two_kit="def shared():\n    return 2\n")
    extended(repo, "\n\nfrom one_kit import *\n",
             tests__test_shared="from kit import shared\n\n\ndef test_it():\n    assert shared() == 1\n")
    edit(repo, "tests/kit.py", "from one_kit import", "from two_kit import")
    assert selected(repo, "tests/kit.py") >= {"tests/test_shared.py", *KIT_USERS}


def test_a_test_file_others_take_a_fixture_from_carries_the_helper_fixture_it_asks_for(repo) -> None:
    committed(repo, tests__test_found="import pytest\n\n\n@pytest.fixture\ndef founded(reader):\n    return reader\n",
              tests__test_shown="from test_found import founded  # noqa: F401\n\npytest_plugins = ['kit']\n\n\n"
                                "def test_it(founded):\n    assert founded\n")
    edit(repo, "tests/kit.py", "return read(1)", "return read(2)")    # the body of the fixture ``reader``
    assert "tests/test_shown.py" in selected(repo, "tests/kit.py")


def test_a_folder_a_running_test_generates_is_not_read_as_a_support_module(repo) -> None:
    (repo / "tests" / "_generated_passing" / "test_made.py").mkdir(parents=True)    # listed by a walk and unreadable, as a file just removed is
    edit(repo, "tests/kit.py", "return 2\n\n\nclass Handler", "return 3\n\n\nclass Handler")
    assert chosen(repo, "tests/kit.py") == {"tests/test_screen.py"}


@pytest.mark.slow
@pytest.mark.timeout(900)   # a selection reads the whole tree
@pytest.mark.parametrize("rel,method,test", [
    ("src/poolhouse/fleet/board_routes.py", "route", "tests/test_fleet_job_routes.py"),
    ("src/poolhouse/sandbox/process_tree.py", "sealed", "tests/test_sandbox_denial_log.py"),
], ids=["board-routes", "process-tree"])
def test_a_broken_product_method_keeps_the_test_that_reaches_it_through_other_code(monkeypatch, rel, method, test) -> None:
    """Each test fails when the method raises, and writes nothing that its helper imports from the module."""
    lines = (REPO / rel).read_text(encoding="utf-8").split("\n")
    node = next(n for n in ast.walk(ast.parse("\n".join(lines))) if isinstance(n, ast.FunctionDef) and n.name == method)
    first = node.body[1] if isinstance(node.body[0], ast.Expr) and isinstance(node.body[0].value, ast.Constant) else node.body[0]
    lines.insert(first.lineno - 1, " " * first.col_offset + "raise AssertionError")
    other = {rel: "\n".join(lines)}    # the two sides of the change: which one raises does not alter what it reaches
    monkeypatch.setattr(affected.symbols, "text_before", lambda root, base: other.get)
    assert test in affected.select(REPO, [rel]).files


def test_a_changed_helper_of_the_real_tree_keeps_every_test_that_imports_the_changed_name() -> None:
    """An oracle built another way: for each definition of the widest real helper, the tests that import that name from it."""
    import affected_symbols

    source = (REPO / "tests/node_kit.py").read_text(encoding="utf-8")
    defined = [n.name for n in ast.parse(source).body if isinstance(n, ast.FunctionDef | ast.ClassDef)]
    users: dict[str, set[Path]] = {}
    for path in sorted((REPO / "tests").glob("test_*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ImportFrom) and node.module == "node_kit":
                for alias in node.names:
                    users.setdefault(alias.name, set()).add(path)
    assert set(users) & set(defined), "no test imports a definition of node_kit: the oracle checks nothing"
    for name, paths in users.items():
        if name in defined:
            missed = [p.name for p in paths if name not in affected_symbols.written_in(p.read_text(encoding="utf-8"))]
            assert not missed, f"{name}: {missed}"
