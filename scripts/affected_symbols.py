"""Which tests ``affected.select`` reaches through a changed test helper for nothing, by the names the change reaches.

A test runs a helper's code through a name it writes: an import, an attribute, a fixture parameter or a word in a string. So of the
tests the import graph reaches from a changed helper (``tests/*.py`` that is not a test file, or a module in a folder of ``tests``),
one that writes none of the names the change reaches does not run the changed code. Names pass through other helpers, the
conftest where it uses one and a test file other test code imports; a helper or such a test file that asks for one's fixtures by
name counts though it imports nothing. A method the product also gives a class may stand in for it, so it is followed by its
class too.

Whatever names cannot say keeps the graph's answer: a statement or a call that runs on import, a removed name something still takes
on import, an autouse fixture, a pytest hook, a decorator that may register, a helper fixture the conftest or a support module asks
for by that name, a helper handed on as a value, a star import, or no base text to compare with.

Only a change to test code is narrowed. A change to a product module keeps every test the graph reaches: product code calls it on
behalf of tests that write none of its names.
"""

from __future__ import annotations

import ast
import copy
import functools
import re
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import testprocess

WORD = re.compile(r"[A-Za-z_]\w*")
DEFS = (ast.FunctionDef, ast.AsyncFunctionDef)
INERT_DECORATORS = frozenset({"property", "setter", "deleter", "staticmethod", "classmethod", "cached_property", "contextmanager",
                              "cache", "lru_cache", "wraps", "dataclass"})
"""Decorators that leave a definition reachable only by its own name."""
METHOD = re.compile(r"^[ \t]+(?:async[ \t]+)?def[ \t]+(\w+)", re.MULTILINE)
CONFTEST = "tests.conftest"


@dataclass
class Module:
    """One module split into its definitions, by name (a method as ``Class.method``), and the statements that define nothing."""

    defs: dict[str, list[ast.AST]] = field(default_factory=dict)
    rest: list[ast.AST] = field(default_factory=list)
    based: set[str] = field(default_factory=set)

    @functools.cached_property
    def words(self) -> dict[str, set[str]]:
        """What each definition writes."""
        return {key: written(nodes) for key, nodes in self.defs.items()}

    @functools.cached_property
    def rest_words(self) -> set[str]:
        """What the statements that define nothing write."""
        return written(self.rest)


def is_helper(module: str) -> bool:
    """Whether ``module`` is a test helper: under ``tests``, neither a test file nor the conftest."""
    return module.startswith("tests.") and not module.startswith("tests.test_") and module != CONFTEST


def carries(module: str, reverse: dict[str, set[str]]) -> bool:
    """Whether names pass through ``module`` to other test code: a helper, or a test file that other test code imports."""
    return is_helper(module) or (module.startswith("tests.test_") and any(n.startswith("tests.") for n in reverse.get(module, ())))


def prose(node: ast.stmt) -> bool:
    """A statement that is only a string: a docstring of a module, a definition or a constant, which runs nothing."""
    return isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str)


def parsed(source: str) -> ast.Module | None:
    """``source`` as a tree without its prose strings; None where it does not parse."""
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return None
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, *DEFS)) and any(map(prose, node.body)):
            node.body = [child for child in node.body if not prose(child)] or ([] if isinstance(node, ast.Module) else [ast.Pass()])
    return tree


def split(source: str) -> Module | None:
    """The definitions of ``source``; None where it does not parse."""
    tree = parsed(source)
    if tree is None:
        return None
    out = Module()

    def put(name: str, node: ast.AST) -> None:
        out.defs.setdefault(name, []).append(node)

    for node in tree.body:
        if isinstance(node, DEFS):
            put(node.name, node)
        elif isinstance(node, ast.ClassDef):
            shell = copy.copy(node)
            shell.body = [child for child in node.body if not isinstance(child, DEFS)]
            put(node.name, shell)
            for child in node.body:
                if isinstance(child, DEFS):
                    put(f"{node.name}.{child.name}", child)
            if node.keywords or any(ast.unparse(base) != "object" for base in node.bases):
                out.based.add(node.name)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                put(alias.asname or alias.name.split(".")[0], ast.Import(names=[alias]))
        elif isinstance(node, ast.ImportFrom):
            for alias in node.names:
                put(alias.asname or alias.name, ast.ImportFrom(module=node.module, names=[alias], level=node.level))
        elif isinstance(node, (ast.Assign, ast.AnnAssign)) and all(
                isinstance(t, ast.Name) for t in (node.targets if isinstance(node, ast.Assign) else [node.target])):
            for target in node.targets if isinstance(node, ast.Assign) else [node.target]:
                put(target.id, node)
        else:
            out.rest.append(node)
    return out


def written(nodes: list[ast.AST]) -> set[str]:
    """Every name the nodes write: identifiers, attributes, parameters, imported names and the words of strings."""
    out: set[str] = set()
    for top in nodes:
        for node in ast.walk(top):
            if isinstance(node, ast.Name):
                out.add(node.id)
            elif isinstance(node, ast.Attribute):
                out.add(node.attr)
            elif isinstance(node, ast.arg):
                out.add(node.arg)
            elif isinstance(node, ast.alias):
                out.update(node.name.split("."))
                out.add(node.asname or node.name)
            elif isinstance(node, ast.Constant) and isinstance(node.value, str):
                out.update(WORD.findall(node.value))
    return out


def written_in(source: str) -> set[str]:
    """Every name ``source`` writes outside its docstrings."""
    tree = parsed(source)
    return written([tree]) if tree else set()


def asked_for(node: ast.AST) -> set[str] | None:
    """The other names the fixtures ``node`` registers are asked for by; None where one runs for tests that never name it."""
    out: set[str] = set()
    for call in node.decorator_list if isinstance(node, DEFS) else ast.walk(node):
        if not isinstance(call, ast.Call) or ast.unparse(call.func).split(".")[-1] != "fixture":
            continue
        for keyword in call.keywords:
            if keyword.arg in (None, "autouse"):
                return None
            if keyword.arg == "name":
                if not (isinstance(keyword.value, ast.Constant) and isinstance(keyword.value.value, str)):
                    return None
                out.add(keyword.value.value)
    return out


def may_register(decorator: ast.expr) -> bool:
    """Whether ``decorator`` may leave what it decorates reachable by more than its own name."""
    name = ast.unparse(decorator.func if isinstance(decorator, ast.Call) else decorator)
    return not (name.split(".")[-1] in {*INERT_DECORATORS, "fixture"} or name.startswith("pytest.mark."))


def names_of(key: str, module: Module, stand_ins: frozenset[str] = frozenset()) -> set[str] | None:
    """The names the definition ``key`` is used by; None where it can run without any test naming it. ``stand_ins`` are the method
    names the product gives its own classes."""
    if key.startswith("pytest_") or key in ("__getattr__", "*"):    # ``*``: a star import binds names it does not write
        return None
    owner, _, method = key.partition(".")
    for node in module.defs.get(owner, ()) if method else ():    # a registry the class is in calls its methods
        if any(may_register(d) for d in getattr(node, "decorator_list", ())):
            return None
    aliases: set[str] = set()
    for node in module.defs.get(key, ()):
        if any(may_register(d) for d in getattr(node, "decorator_list", ())):
            return None
        more = asked_for(node)
        if more is None:
            return None
        aliases |= more
    if not method:
        return {key} | aliases
    # A base class, the language, or product code handed a stand-in calls it: any use of the class may run it.
    called_unnamed = owner in module.based or (method.startswith("__") and method.endswith("__")) or method in stand_ins
    return ({owner, method} if called_unnamed else {method}) | aliases


def defaults(node: ast.FunctionDef | ast.AsyncFunctionDef) -> list[ast.expr]:
    return [*node.args.defaults, *filter(None, node.args.kw_defaults)]


def calls(nodes: list[ast.AST]) -> list[ast.Call]:
    """The calls that importing the module makes to define ``nodes``: of a function its defaults, of a class or a value all of it."""
    out: list[ast.Call] = []
    for node in nodes:
        if isinstance(node, DEFS):
            parts = defaults(node)
        else:
            parts = [] if isinstance(node, (ast.Import, ast.ImportFrom)) else [node]
        out += [found for part in parts for found in ast.walk(part) if isinstance(found, ast.Call)]
    return out


def closed(module: Module, seeds: set[str], stand_ins: frozenset[str] = frozenset()) -> set[str] | None:
    """``seeds`` and the names of every definition of ``module`` that writes one of them, until nothing grows; None where a statement
    or a call that runs on import writes one, or a definition that does can run unnamed."""
    names = set(seeds)
    while True:
        more: set[str] = set()
        for key, held in module.words.items():
            if held & names:
                used = names_of(key, module, stand_ins)
                if used is None:
                    return None
                more |= used - names
        if not more:
            runs = module.rest_words & names or any(written([call]) & names for held in module.defs.values() for call in calls(held))
            return None if runs else names
        names |= more


def takes_on_import(module: Module, gone: set[str], stem: str) -> bool:
    """Whether importing ``module`` still takes a name of ``gone``, removed from the helper ``stem``."""
    for held in module.defs.values():
        for node in held:
            if isinstance(node, ast.ImportFrom):
                if (node.module or "").split(".")[-1] == stem and {alias.name for alias in node.names} & gone:
                    return True
            elif isinstance(node, DEFS):
                if written([*node.decorator_list, *defaults(node)]) & gone:
                    return True
            elif not isinstance(node, ast.Import) and written([node]) & gone:
                return True
    return False


def dumped(nodes: list[ast.AST] | None) -> list[str]:
    return [ast.dump(node) for node in nodes or ()]


def changed_definitions(before: Module, after: Module) -> set[str] | None:
    """The definitions that differ; None where a statement that defines nothing or a class's bases differ, or nothing does."""
    if dumped(before.rest) != dumped(after.rest) or before.based != after.based:
        return None
    return {key for key in {*before.defs, *after.defs} if dumped(before.defs.get(key)) != dumped(after.defs.get(key))} or None


def is_fixture(node: ast.AST) -> bool:
    """Whether ``node`` registers a fixture: decorated as one, or a value made by calling ``fixture``."""
    registers = node.decorator_list if isinstance(node, DEFS) else ast.walk(node)
    return any(ast.unparse(r.func if isinstance(r, ast.Call) else r).split(".")[-1] == "fixture"
               for r in registers if isinstance(r, (ast.Call, ast.Name, ast.Attribute)))


def asks_for(module: Module) -> set[str]:
    """The fixtures ``module`` asks pytest for: what its fixtures and test functions take, and the names it gives ``usefixtures``
    or ``getfixturevalue``. An argument of any other function is filled by whoever calls it."""
    filled = {name for key, nodes in module.defs.items() if any(map(is_fixture, nodes))
              for name in (key, *written([n for n in nodes if not isinstance(n, DEFS)]))}    # also the functions one registers
    out: set[str] = set()
    for key, nodes in module.defs.items():
        if key in filled or key.rpartition(".")[2].startswith("test_"):
            out |= {arg.arg for node in nodes if isinstance(node, DEFS) for arg in (*node.args.args, *node.args.kwonlyargs)}
    for top in (*module.rest, *(node for nodes in module.defs.values() for node in nodes)):
        for node in ast.walk(top):
            if isinstance(node, ast.Call) and ast.unparse(node.func).split(".")[-1] in ("usefixtures", "getfixturevalue"):
                out.update(a.value for a in node.args if isinstance(a, ast.Constant) and isinstance(a.value, str))
    return out


def fixture_links(modules: dict[str, Module]) -> dict[str, set[str]]:
    """For each helper of ``modules``, those of them that ask for one of its fixtures by name: pytest links them though neither
    imports the other. A test file gives its fixtures only by import, so it is only ever on the asking side."""
    asked = {name: asks_for(module) for name, module in modules.items()}
    out: dict[str, set[str]] = {}
    for name, module in modules.items():
        if not is_helper(name):
            continue
        fixtures = {called for key, nodes in module.defs.items() for node in nodes if is_fixture(node)
                    for called in (key.rpartition(".")[2], *(asked_for(node) or ()))}
        out[name] = {user for user, wanted in asked.items() if user != name and wanted & fixtures}
    return out


@dataclass
class Use:
    """What one test file writes, and how it holds what it imports."""

    words: set[str]
    stars: set[str] = field(default_factory=set)                # the last names of the modules it star-imports
    aliases: dict[str, set[str]] = field(default_factory=dict)  # an imported name -> the local names bound to it
    bare: set[str] = field(default_factory=set)                 # names used as a value, not only for an attribute that is written out
    strings: set[str] = field(default_factory=set)
    computed: bool = False                                      # asks pytest for a fixture whose name it computes

    def hides(self, helpers: set[str]) -> bool:
        """Whether it can run a helper's code without writing the names it runs: a star import, a helper handed on as a value, a
        string that is a helper's name (``import_module``) or a computed fixture name. Declaring a helper in ``pytest_plugins`` is
        none of these: fixtures are asked for by name, and a change that reaches an autouse fixture or a hook is never narrowed."""
        held = {local for helper in helpers for local in self.aliases.get(helper, ())}
        return self.computed or bool(self.stars & helpers or held & self.bare or self.strings & helpers)


def use_of(tree: ast.Module) -> Use:
    """The :class:`Use` of a test file."""
    use = Use(written([tree]))
    excused: set[int] = set()
    declared: set[int] = set()
    for node in ast.walk(tree):    # breadth first: a statement is seen before the strings inside it
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            for alias in node.names:
                use.aliases.setdefault(alias.name.removeprefix("tests."), set()).add(alias.asname or alias.name)
                if alias.name == "*":
                    use.stars.add((node.module or "").split(".")[-1])
        elif isinstance(node, ast.Attribute):
            if node.attr != "__dict__":    # reading the namespace hands the module on
                excused.add(id(node.value))
        elif isinstance(node, ast.Call) and node.args:
            function = ast.unparse(node.func).split(".")[-1]
            if function == "getfixturevalue" and not isinstance(node.args[0], ast.Constant):
                use.computed = True
            elif function in ("getattr", "setattr", "delattr", "hasattr") and len(node.args) > 1 and isinstance(node.args[1], ast.Constant):
                excused.add(id(node.args[0]))    # the attribute is written out
        elif isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)) and node.value is not None and any(
                isinstance(t, ast.Name) and t.id == "pytest_plugins"
                for t in (node.targets if isinstance(node, ast.Assign) else [node.target])):
            declared |= {id(inner) for inner in ast.walk(node.value)}
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in declared:
            use.strings.add(node.value.removeprefix("tests."))
    use.bare = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name) and id(node) not in excused}
    return use


def text_before(root: Path, base: str) -> Callable[[str], str | None]:
    """A path's text where ``base`` and HEAD part (their merge base); None where git cannot say or the path was not there."""
    found: list[str] = []

    def before(rel: str) -> str | None:
        if not found:
            done = testprocess.run(["git", "merge-base", base, "HEAD"], cwd=root)
            found.append(done.stdout.strip() if done.returncode == 0 else "")
        if not found[0]:
            return None
        shown = subprocess.run(["git", "show", f"{found[0]}:{rel}"], cwd=root, capture_output=True, check=False)    # bytes: the locale must not decode source
        return shown.stdout.decode("utf-8", errors="replace").replace("\r\n", "\n") if shown.returncode == 0 else None

    return before


class Helpers:
    """The names a change reaches through the test helpers of one checkout."""

    def __init__(self, root: Path, known: dict[str, str], reverse: dict[str, set[str]], before: Callable[[str], str | None]) -> None:
        self.root, self.known, self.reverse, self.before = root, known, reverse, before
        self._tests: dict[str, Use | None] = {}
        self._helpers: dict[str, Module | None] = {}

    def text(self, module: str) -> str:
        return (self.root / self.known[module]).read_text(encoding="utf-8", errors="replace")

    @functools.cached_property
    def asked(self) -> set[str]:
        """The fixtures the conftest and the support modules ask for: a helper's fixture of one of these names stands in for theirs."""
        support = [name for name, rel in self.known.items() if name == CONFTEST or (rel.startswith("tests/") and rel.count("/") > 1)]
        return {wanted for name in support if (module := self.helper(name)) for wanted in asks_for(module)}

    @functools.cached_property
    def stand_ins(self) -> frozenset[str]:
        """Every method name the product gives a class (or a function nested in one of its functions)."""
        return frozenset(name for module in self.known if module.partition(".")[0] == "poolhouse"
                         for name in METHOD.findall(self.text(module)))

    def behind(self, module: str) -> set[str]:
        """What names pass through that is ``module`` or depends on it, directly or through more of the same (`carries`)."""
        out = {module} if carries(module, self.reverse) else set()
        todo = [module]
        while todo:
            for name in self.reverse.get(todo.pop(), ()):
                if carries(name, self.reverse) and name not in out:
                    out.add(name)
                    todo.append(name)
        return out

    def reached_names(self, module: str, helpers: set[str]) -> set[str] | None:
        """The names under which a change to the helper ``module`` can be run through ``helpers``; None where names cannot say, and
        for a module that is no test helper."""
        if not is_helper(module):
            return None
        rel = self.known[module]
        before = self.before(rel)
        if before is None or before == self.text(module) or rel.endswith("__init__.py"):
            return None
        old, new = split(before), split(self.text(module))
        changed = changed_definitions(old, new) if old and new else None
        if changed is None:
            return None
        names: set[str] = set()
        gone: set[str] = set()
        for key in changed:
            was, now = names_of(key, old, self.stand_ins), names_of(key, new, self.stand_ins)
            if was is None or now is None or calls([*old.defs.get(key, []), *new.defs.get(key, [])]):
                return None
            names |= was | now
            gone |= was - now if key in new.defs else was    # a fixture's old alias is gone with the text that gave it
        carriers = set(helpers)
        if any(CONFTEST in self.reverse.get(name, ()) for name in helpers):
            carriers.add(CONFTEST)
        modules = {name: self.helper(name) for name in carriers}
        if gone and any(held is None or takes_on_import(held, gone, module.removeprefix("tests.")) for held in modules.values()):
            return None
        grew = True
        while grew:
            grew = False
            for held in modules.values():
                got = closed(held, names, self.stand_ins) if held else None
                if got is None:
                    return None
                if got - names:
                    names |= got
                    grew = True
        return None if names & self.asked else names

    def helper(self, name: str) -> Module | None:
        if name not in self._helpers:
            self._helpers[name] = split(self.text(name))
        return self._helpers[name]

    def test(self, name: str) -> Use | None:
        if name not in self._tests:
            tree = parsed(self.text(name))
            self._tests[name] = use_of(tree) if tree else None
        return self._tests[name]

    def unreached(self, module: str, reached: set[str]) -> set[str]:
        """The test modules of ``reached``, for a change to the helper ``module``, that run nothing changed."""
        helpers = self.behind(module)
        candidates = {name for name in reached if name.startswith("tests.test_") and name != module}
        names = self.reached_names(module, helpers) if helpers and candidates else None
        if names is None:
            return set()
        stems = {stem for name in helpers for stem in (name.removeprefix("tests."), name.rsplit(".", 1)[-1])}
        out = set()
        for name in candidates:
            use = self.test(name)
            if use is not None and not use.words & names and not use.hides(stems):
                out.add(name)
        return out
