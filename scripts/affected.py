"""Which test files a set of changed paths can reach, from the import graph.

A module's tests are the test files whose imports lead to it, directly or through other
modules, and the test files that name it in a string (``import_module``, ``-m`` arguments,
``monkeypatch.setattr("poolhouse.x.y", ...)``). Where only a test helper leads there, the test
must also write a name the change reaches (``affected_symbols``). A path nothing here can place is
reported as unmapped; the caller names it and leaves the whole suite to the release run.
"""

from __future__ import annotations

import ast
import functools
import hashlib
import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

import affected_rules as rules
import affected_symbols as symbols
import testprocess

PACKAGE_ROOTS = (("src", "poolhouse"), ("scripts", "gates"))
SCRIPT_TABLE = re.compile(r'''\[["']project["']\]\[["']scripts["']\]''')
DOTTED = re.compile(r"\b((?:poolhouse|gates|testkit|tests)(?:\.\w+)+|poolhouse|gates|testkit)\b")
INERT = {"CHANGELOG.md", "HANDOFF.md", "README.md", "LICENSE", "NOTICE", "CLAUDE.md",
         "AGENTS.md", "release-please-config.json", "version.txt", ".gitignore"}
EVERYTHING = {"pyproject.toml", "budgets.json", "tests/conftest.py", "tests/known-fixtures.txt"}
DEPTH = 1
LIMIT = 150
"""Past this many test files only those that cover the change run (`bounded`), however many those are."""
REAL_DEVICE = frozenset({"tests/test_fleet_ui.py", "tests/test_fleet_uninstall.py"})
"""Tests that delete the scheduled task of the device they run on."""
HOOK_TESTS = ("tests/test_hookcheck.py", "tests/test_bash_guard.py", "tests/test_harness_guards.py", "tests/test_subagent_register.py")
"""The tests that run the hooks: a change a hook reaches is theirs, though they name no such path."""
GUARDS = ("test_layers.py", "test_wiring.py", "test_conftest_guard.py", "test_isolation_guard.py",
          "test_one_python.py", "test_suite.py")


@dataclass
class Selection:
    """The test files to run, why each was chosen, and the paths that forced a full run."""

    files: set[str] = field(default_factory=set)
    firm: set[str] = field(default_factory=set)
    why: dict[str, list[str]] = field(default_factory=dict)
    unmapped: list[str] = field(default_factory=list)
    ignored: list[str] = field(default_factory=list)
    reasons: dict[str, str] = field(default_factory=dict)
    changed: list[str] = field(default_factory=list)
    unreached: set[str] = field(default_factory=set)
    """Test files a helper leads to that run nothing a changed path's names reach."""
    checks: set[str] = field(default_factory=set)
    """Test files a rule picked because they read a changed path themselves; `bounded` keeps them."""

    def unmap(self, rel: str, because: str) -> None:
        """Record a path no rule can place, and say why."""
        self.unmapped.append(rel)
        self.reasons[rel] = because

    def add(self, test: str, because: str, firm: bool = True, check: bool = False) -> None:
        """Select ``test``; ``firm=False`` says the only reason is a bare word in a string or a directory listing, and ``check``
        that it reads the changed path itself (`checks`)."""
        if check:
            self.checks.add(test)
        self.files.add(test)
        self.why.setdefault(test, []).append(because)
        if firm:
            self.firm.add(test)

    @property
    def loose(self) -> set[str]:
        """The selected test files that only a bare word in a string or a directory listing reaches."""
        return self.files - self.firm


def module_of(rel: str) -> str | None:
    """The dotted name of a repo-relative .py path under a package root, else None."""
    path = Path(rel)
    for base, package in PACKAGE_ROOTS:
        if path.parts[:1] == (base,) and path.suffix == ".py":
            parts = list(path.with_suffix("").parts[1:])
            if parts and parts[-1] == "__init__":
                parts.pop()
            if parts and (base == "scripts" or parts[0] == package):
                return ".".join(parts)
    if path.parts[:1] == ("tests",) and path.suffix == ".py" and len(path.parts) == 2:
        return f"tests.{path.stem}"
    return None


def index(root: Path) -> dict[str, str]:
    """Every importable module in the repo, dotted name to repo-relative path."""
    out: dict[str, str] = {}
    for base, _ in PACKAGE_ROOTS:
        for path in sorted(testprocess.checked((root / base).rglob("*.py"))):
            rel = path.relative_to(root).as_posix()
            name = module_of(rel)
            if name:
                out[name] = rel
    for path in sorted(testprocess.checked((root / "tests").glob("*.py"))):
        rel = path.relative_to(root).as_posix()
        out[module_of(rel) or path.stem] = rel
    return out


def resolve(name: str, known: dict[str, str]) -> str | None:
    """The longest module in ``known`` that is ``name`` or a package prefix of it."""
    for candidate in (name, f"tests.{name}"):
        parts = candidate.split(".")
        while parts:
            if ".".join(parts) in known:
                return ".".join(parts)
            parts.pop()
    return None


def parents(name: str, known: dict[str, str]) -> set[str]:
    """``name`` and every package above it that importing it runs."""
    parts = name.split(".")
    return {".".join(parts[:i]) for i in range(1, len(parts) + 1) if ".".join(parts[:i]) in known}


def absolute(node: ast.ImportFrom, module: str, is_package: bool) -> str:
    """The dotted base a ``from`` import names, with relative levels resolved."""
    if not node.level:
        return node.module or ""
    base = module.split(".")
    if not is_package:
        base = base[:-1]
    base = base[: len(base) - (node.level - 1)] if node.level > 1 else base
    return ".".join([*base, *([node.module] if node.module else [])])


def plugin_names(node: ast.AST) -> list[str]:
    """The module names a ``pytest_plugins`` assignment (plain, annotated or ``+=``) lists; empty for any other node."""
    if isinstance(node, ast.Assign):
        targets = node.targets
    elif isinstance(node, (ast.AnnAssign, ast.AugAssign)):
        targets = [node.target]
    else:
        return []
    if node.value is None or not any(isinstance(t, ast.Name) and t.id == "pytest_plugins" for t in targets):
        return []
    return [c.value for c in ast.walk(node.value) if isinstance(c, ast.Constant) and isinstance(c.value, str)]


def reexports(root: Path, known: dict[str, str]) -> dict[tuple[str, str], str]:
    """For each package ``__init__`` that imports a name from a module, ``(package, name)`` to that module.

    ``from poolhouse.serve import ServerManager`` depends on the module that defines ``ServerManager``,
    not only on the package that forwards it, so a change there reaches the importer in one step.
    """
    out: dict[tuple[str, str], str] = {}
    for name, rel in testprocess.checked(known.items()):
        if not rel.endswith("__init__.py"):
            continue
        try:
            tree = ast.parse((root / rel).read_text(encoding="utf-8", errors="replace"))
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                base = absolute(node, name, True)
                if base in known:
                    out.update({(name, a.asname or a.name): base for a in node.names if f"{base}.{a.name}" not in known})
    return out


def forwarded(package: str, name: str, forwards: dict[tuple[str, str], str]) -> str | None:
    """The module that finally defines ``name`` as ``package`` exposes it, following forwarding packages."""
    found, seen = None, set()
    while (package, name) in forwards and package not in seen:
        seen.add(package)
        package = found = forwards[(package, name)]
    return found


Raw = tuple[list[str], list[list[str]]]
"""What a source names before any index is consulted: dotted names, and the ``[package, name]`` couples a package may forward."""


def raw_references(source: str, module: str, is_package: bool) -> Raw:
    """The dotted names ``source`` imports or mentions in a string, and the ``(package, name)`` couples it imports from a package."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return [], []
    wanted: set[str] = set()
    asked: set[tuple[str, str]] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            wanted.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = absolute(node, module, is_package)
            wanted.add(base)
            wanted.update(f"{base}.{alias.name}" for alias in node.names)
            asked.update((base, alias.name) for alias in node.names)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            wanted.update(m.group(1) for m in DOTTED.finditer(node.value))
        elif isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
            wanted.update(plugin_names(node))
    return sorted(wanted), [list(couple) for couple in sorted(asked)]


def resolved(raw: Raw, module: str, known: dict[str, str], forwards: dict[tuple[str, str], str] | None = None) -> set[str]:
    """The modules in ``known`` that a source's raw names reach, through the packages that forward them."""
    wanted = set(raw[0])
    wanted.update(d for base, name in raw[1] if (d := forwarded(base, name, forwards or {})))
    found: set[str] = set()
    for name in wanted:
        hit = resolve(name, known)
        if hit:
            found |= parents(hit, known)
    found.discard(module)
    return found


def bound_from(source: str, helper: str, module: str, known: dict[str, str], forwards: dict[tuple[str, str], str]) -> set[str]:
    """The names the imports of the test helper ``helper`` bind from ``module``, and the module's own last name."""
    out = {module.rsplit(".", 1)[-1]}
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            out |= {a.asname for a in node.names if a.asname and resolve(a.name, known) == module}
        elif isinstance(node, ast.ImportFrom):
            base = absolute(node, helper, False)
            out |= {a.asname or a.name for a in node.names
                    if resolve(f"{base}.{a.name}", known) == module or forwarded(base, a.name, forwards) == module}
    return out


def references(source: str, module: str, is_package: bool, known: dict[str, str],
               forwards: dict[tuple[str, str], str] | None = None) -> set[str]:
    """The modules in ``known`` that ``source`` imports or names in a string."""
    return resolved(raw_references(source, module, is_package), module, known, forwards)


MEMO_NAME = "affected-references.json"
MEMO_VERSION = 1
MEMO_SLACK = 3


def memo_path(root: Path) -> Path | None:
    """Where the parsed references of ``root``'s sources are kept: beside the objects every worktree of it shares; None outside one."""
    try:
        done = testprocess.run(["git", "rev-parse", "--path-format=absolute", "--git-common-dir"], cwd=root)
    except OSError:
        return None
    return Path(done.stdout.strip()) / MEMO_NAME if done.returncode == 0 and done.stdout.strip() else None


def memo_key(module: str, is_package: bool, text: str) -> str:
    """The name of one source's parse: a function of its module name, whether it is a package and its text."""
    return hashlib.blake2b(f"{MEMO_VERSION}\0{module}\0{is_package}\0{text}".encode(), digest_size=16).hexdigest()


def load_memo(path: Path | None) -> dict[str, Raw]:
    """The parses kept at ``path``; a file that is missing or unreadable keeps none, and every source is parsed again."""
    try:
        data = json.loads(path.read_text(encoding="utf-8")) if path else {}
    except (OSError, ValueError):
        return {}
    return {k: (v[0], v[1]) for k, v in data.items() if isinstance(v, list) and len(v) == 2} if isinstance(data, dict) else {}


def save_memo(path: Path | None, memo: dict[str, Raw]) -> None:
    """Replace the file at ``path`` with ``memo`` in one rename; a failure to write only costs the next run its parses."""
    if path is None:
        return
    try:
        scratch = path.with_name(f"{path.name}.{os.getpid()}")
        scratch.write_text(json.dumps(memo), encoding="utf-8")
        scratch.replace(path)
    except OSError:
        pass


def graph(root: Path, known: dict[str, str], memo: dict[str, Raw] | None = None,
          raws: dict[str, Raw] | None = None) -> dict[str, set[str]]:
    """Module to the modules it depends on, over the whole index.

    ``memo`` (key to parse) is read and filled in place; ``raws``, when given, is filled with each module's parse.
    """
    edges: dict[str, set[str]] = {}
    forwards = reexports(root, known)
    used: dict[str, Raw] = {}
    for name, rel in testprocess.checked(known.items()):
        if name == "tests.conftest":
            edges[name] = set()
            continue
        text = (root / rel).read_text(encoding="utf-8", errors="replace")
        is_package = rel.endswith("__init__.py")
        key = memo_key(name, is_package, text)
        raw = used[key] = (memo or {}).get(key) or raw_references(text, name, is_package)
        edges[name] = resolved(raw, name, known, forwards)
        if raws is not None:
            raws[name] = raw
    if memo is not None:
        memo.update(used)
        if len(memo) > MEMO_SLACK * len(used):    # the sources that moved on: drop their parses
            memo.clear()
            memo.update(used)
    return edges


def dependants(edges: dict[str, set[str]]) -> dict[str, set[str]]:
    """The reverse of ``edges``: module to the modules that depend on it."""
    out: dict[str, set[str]] = {name: set() for name in edges}
    for name, deps in edges.items():
        for dep in deps:
            out.setdefault(dep, set()).add(name)
    return out


def helper_dependants(step: set[str], reverse: dict[str, set[str]], seen: set[str]) -> None:
    """Add to ``step`` what depends on the test helper modules in it, and on those, without using up a step."""
    queue = [y for y in step if y.startswith("tests.") and not y.startswith("tests.test_")]
    while queue:
        for y in reverse.get(queue.pop(), ()):
            if y not in seen and y not in step:
                step.add(y)
                if not y.startswith("tests.test_"):
                    queue.append(y)


def reach(start: set[str], reverse: dict[str, set[str]], depth: int) -> set[str]:
    """``start`` and what depends on it within ``depth`` steps; a test file ends a path and a test helper module is no step."""
    seen, frontier = set(start), set(start)
    for _ in range(depth):
        step = {y for x in frontier for y in reverse.get(x, ()) if y not in seen}
        helper_dependants(step, reverse, seen)
        seen |= step
        frontier = {y for y in step if not y.startswith("tests.")}
    return seen


def test_files(root: Path) -> list[str]:
    """Every collected test file, repo-relative."""
    return sorted(p.relative_to(root).as_posix() for p in (root / "tests").glob("test_*.py"))


def runs_a_chosen_module(node: ast.AST) -> bool:
    """Whether this node reads the console-script table or imports a module whose name is computed."""
    if isinstance(node, ast.Subscript):
        return bool(SCRIPT_TABLE.search(ast.unparse(node)))
    return (isinstance(node, ast.Call) and ast.unparse(node.func).endswith(("import_module", "__import__"))
            and bool(node.args) and not isinstance(node.args[0], ast.Constant))


def dynamic_tests(root: Path, tests: list[str]) -> list[str]:
    """Test files that import a module chosen at run time or read the console-script table, in code and not in a string's text."""
    out = []
    for rel in tests:
        text = (root / rel).read_text(encoding="utf-8", errors="replace")
        if not (SCRIPT_TABLE.search(text) or "import_module" in text or "__import__" in text):
            continue                              # only these can import a module chosen at run time
        if any(map(runs_a_chosen_module, ast.walk(ast.parse(text)))):
            out.append(rel)
    return out


def add_dynamic(out: Selection, root: Path, changed: list[str], tests: list[str]) -> None:
    """The tests that import a module chosen at run time, for a change under the package."""
    if any(Path(c).parts[:2] == ("src", "poolhouse") for c in changed):
        for rel in dynamic_tests(root, tests):
            out.add(rel, "imports a module chosen at run time", check=True)


def mentioning(root: Path, rel: str, tests: list[str]) -> list[str]:
    """Test files whose text contains the changed path or its base name."""
    needles = {rel, Path(rel).name}
    return [t for t in tests if any(n in (root / t).read_text(encoding="utf-8", errors="replace")
                                    for n in needles)]


def package_dir_modules(rel: str, known: dict[str, str]) -> set[str]:
    """Modules that live beside a non-Python file under a package root."""
    folder = Path(rel).parent.as_posix() + "/"
    return {name for name, path in known.items() if path.startswith(folder)}


@dataclass
class Importers:
    """The tests that import a changed module, and what a test helper between them and it carries."""

    reverse: dict[str, set[str]]
    tests: list[str]
    depth: int
    helpers: symbols.Helpers

    def add(self, out: Selection, rel: str, module: str, narrow: bool = True) -> None:
        """Select the tests that import ``module``; of those only a test helper leads to, ``narrow`` keeps the ones that run a change."""
        hit = reach({module}, self.reverse, self.depth)
        if narrow and self.depth == DEPTH:
            idle = self.helpers.unreached(module, hit)
            out.unreached.update(f"tests/{name[6:]}.py" for name in idle)
            hit -= idle
        for dependant in sorted(hit):
            if dependant.startswith("tests.") and f"tests/{dependant[6:]}.py" in self.tests:
                out.add(f"tests/{dependant[6:]}.py", f"{rel} -> {module}")


def helpers_of(root: Path, known: dict[str, str], reverse: dict[str, set[str]], base: str) -> symbols.Helpers:
    """What a change since ``base`` reaches through this checkout's test helpers.

    The graph has no edges from the conftest or from a module in a folder of ``tests``, and names pass through both, so what
    they use is added here."""
    support = {".".join(path.relative_to(root).with_suffix("").parts).removesuffix(".__init__"): path.relative_to(root).as_posix()
               for path in sorted(testprocess.checked((root / "tests").glob("*/**/*.py")))}
    if symbols.CONFTEST in known:
        support[symbols.CONFTEST] = known[symbols.CONFTEST]
    seen = {**known, **support}
    forwards = functools.cache(lambda: reexports(root, seen))
    reverse = dict(reverse)
    for name, rel in support.items():
        text = (root / rel).read_text(encoding="utf-8", errors="replace")
        for used in references(text, name, rel.endswith("__init__.py"), seen, forwards()):
            reverse[used] = reverse.get(used, set()) | {name}
    return symbols.Helpers(root, seen, reverse, symbols.text_before(root, base),
                           lambda source, helper, module: bound_from(source, helper, module, seen, forwards()))


def add_script_tests(out: Selection, scripts: rules.ReferenceIndex, rel: str, reverse: dict[str, set[str]],
                     tests: list[str]) -> None:
    """Select the tests that import, run or name the script ``rel``, through helpers too."""
    why, modules, shared = scripts.script_tests(rel)
    if shared:
        out.unmap(rel, shared)
        return
    firm_tests, firm_modules = scripts.firm(rel)
    direct = {n for n in why if not why[n].endswith("enumerates scripts/")}
    for test, reason in why.items():
        out.add(test, f"{rel}: {reason}", firm=test in firm_tests)
    names = {m for m in (module_of(x) for x in modules) if m}
    firm_names = {m for m in (module_of(x) for x in firm_modules) if m}
    for is_firm, group in ((True, firm_names), (False, names - firm_names)):
        for dependant in sorted(reach(group, reverse, DEPTH)):
            if dependant.startswith("tests.") and f"tests/{dependant[6:]}.py" in tests:
                out.add(f"tests/{dependant[6:]}.py", f"{rel} -> a source module that names it", firm=is_firm)
    if not (direct or names or rel.endswith(".py")):
        out.unmap(rel, "no test imports, runs or names it, so nothing says which tests it affects")


def users_of_deleted(root: Path, rel: str, raws: dict[str, Raw], reverse: dict[str, set[str]], tests: list[str]) -> set[str]:
    """The test files that import a deleted module (or something below it), directly or through one module, or name its path."""
    module = module_of(rel)
    users = {m for m, raw in raws.items() if module and any(w == module or w.startswith(f"{module}.") for w in raw[0])}
    reached = {f"tests/{d[6:]}.py" for d in reach(users, reverse, DEPTH) if d.startswith("tests.")}
    return (reached & set(tests)) | set(mentioning(root, rel, tests))


GLOSSARY_TEST = "tests/test_glossary.py"


def glossary_reads(root: Path, changed: list[str], deleted: frozenset[str]) -> list[str]:
    """Changed paths the glossary scan reads, any language: a banned word can arrive in a file no test names.

    The scan's own exclusions decide; where they cannot be loaded, every kept path counts.
    """
    kept = [c for c in changed if c not in deleted]
    try:
        import nomenclature
        vocab = nomenclature.Vocabulary(root=root)
        return [c for c in kept if not vocab.excluded(c) and nomenclature.text_of(c, root) is not None]
    except (ImportError, ValueError):  # unsure selects more
        return kept


ENV_TEST = "tests/test_documented_env_vars.py"
ENV_READS = ("src/", "scripts/", "packaging/", "app/src/", "app/src-tauri/src/", "app/poolhouse-node/src/", "contracts/",
             "tests/pool_check/", "docs/", "pyproject.toml", "README.md", "CHANGELOG.md")
"""The paths the switch-table test scans (its SOURCE_DIRS and SOURCE_FILES, and the docs it reads): a variable can arrive in any of them."""


def add_tree_wide(out: Selection, root: Path, changed: list[str], deleted: frozenset[str], tests: list[str]) -> None:
    """The tests that read the whole tree: the glossary scan for what it reads, the guards once anything runs."""
    read = glossary_reads(root, changed, deleted) if GLOSSARY_TEST in tests else []
    if read:
        out.add(GLOSSARY_TEST, f"{read[0]} is read by the glossary scan", check=True)
    scanned = [c for c in changed if c.startswith(ENV_READS)]
    if scanned and ENV_TEST in tests:
        out.add(ENV_TEST, f"{scanned[0]} is scanned for POOLHOUSE_ variables", check=True)
    if out.files and not all(c.endswith(".md") or c in rules.GENERATED for c in changed):    # prose and generated pages: no layer or import
        for guard in GUARDS:
            if f"tests/{guard}" in tests:
                out.add(f"tests/{guard}", "tree-wide guard")


CANDIDATE_BUILDER = "poolhouse.fleet.runtime_wheel"
CANDIDATE_BUILDER_TEST = "tests/test_runtime_candidate_builder.py"
"""The module `poolhouse runtime ensure` imports from inside the built wheel, and the test that does the same."""
CLOSURE_DEPTH = 64


def add_candidate_build(out: Selection, changed: list[str], reverse: dict[str, set[str]], tests: list[str]) -> None:
    """The candidate-builder test for a change the built wheel carries into the builder's own import.

    The builder imports the package from inside the wheel (a zip), so a module it reaches at any depth, or a data file the
    package reads, can fail there while every test that imports it from the source tree passes. The import graph reaches a
    test only one step from a module, so this reaches it from the builder's whole closure.
    """
    if CANDIDATE_BUILDER_TEST not in tests:
        return
    for rel in changed:
        if not rel.startswith("src/poolhouse/") or rel.endswith((".md", ".rs")):
            continue
        module = module_of(rel)
        if module is None or CANDIDATE_BUILDER in reach({module}, reverse, CLOSURE_DEPTH):
            out.add(CANDIDATE_BUILDER_TEST, f"{rel} is imported or read by the candidate builder from inside the wheel", check=True)
            return


def reverse_graph(root: Path, known: dict[str, str], memo_file: Path | None) -> tuple[dict[str, set[str]], dict[str, Raw]]:
    """Module to the modules that depend on it, and each module's parse; the parses are kept in ``memo_file`` between calls."""
    memo = load_memo(memo_file)
    before = set(memo)
    raws: dict[str, Raw] = {}
    reverse = dependants(graph(root, known, memo, raws))
    if memo_file is not None and memo.keys() != before:
        save_memo(memo_file, memo)
    return reverse, raws


COMMAND_DOCS = "docs/commands.md"


def add_command_docs(out: Selection, root: Path, changed: list[str], deleted: frozenset[str], tests: list[str]) -> None:
    """A changed source that defines command-line arguments moves what the command reference documents: the tests that read it run."""
    parsers = [c for c in changed if c.endswith(".py") and c not in deleted and c.startswith(("src/", "scripts/"))
               and "add_argument(" in (root / c).read_text(encoding="utf-8", errors="replace")]
    if not parsers:
        return
    because = f"{parsers[0]} defines command-line arguments that {COMMAND_DOCS} documents"
    for test in mentioning(root, COMMAND_DOCS, tests):
        out.add(test, because, check=True)


def select(root: Path, changed: list[str], deleted: frozenset[str] = frozenset(),
           depth: int = DEPTH, base: str = "HEAD") -> Selection:
    """The test files within ``depth`` imports of ``changed``; ``unmapped`` names the paths no rule places.

    Each source's parse is kept between calls in the repository's directory of ``root`` (:func:`memo_path`), named by the
    source's text, so a call parses only what moved; a ``root`` outside a repository keeps nothing.
    """
    out = Selection(changed=list(changed))
    known = index(root)
    tests = test_files(root)
    reverse, raws = reverse_graph(root, known, memo_path(root))
    scripts = None
    importers = Importers(reverse, tests, depth, helpers_of(root, known, reverse, base))
    for rel in changed:
        name = Path(rel).name
        module = module_of(rel)
        script = rel.startswith("scripts/") and not rel.startswith("scripts/gates/")
        if rel in deleted and (module or script):
            out.unmap(rel, "a deleted module: anything may have used it")
            for test in sorted(users_of_deleted(root, rel, raws, reverse, tests)):
                out.add(test, f"{rel} was deleted and the test imports or names it", check=True)
        elif rel == "budgets.json":
            for test, why in rules.budget_tests(rules.corpus(root)).items():
                out.add(test, f"{rel}: {why}", check=True)
        elif rel in EVERYTHING:
            out.unmap(rel, "shared by every test")
        elif name in INERT or ((rel.endswith(".md") or rel.startswith(".github/")) and not mentioning(root, rel, tests)):
            out.ignored.append(rel)               # no test names it, so it cannot change a result (CI config, CODEOWNERS ...)
        elif rel in rules.GENERATED:
            checks = rules.generated_tests(rules.corpus(root), rel)
            for test, why in checks.items():
                out.add(test, f"{rel} is generated: {why}", check=True)
            if not checks:
                out.ignored.append(rel)           # only the gate (--check) reads it
        elif script:
            if scripts is None:
                scripts = rules.ReferenceIndex(rules.corpus(root))
            add_script_tests(out, scripts, rel, reverse, tests)
            if module:
                importers.add(out, rel, module, narrow=False)
        elif module:
            importers.add(out, rel, module)
        elif rel.startswith(("src/poolhouse/", "scripts/gates/")):
            near = package_dir_modules(rel, known)
            for dependant in sorted(reach(near, reverse, depth)):
                if dependant.startswith("tests.") and f"tests/{dependant[6:]}.py" in tests:
                    out.add(f"tests/{dependant[6:]}.py", f"{rel} -> its package")
        else:
            said = mentioning(root, rel, tests)
            for t in said:
                out.add(t, f"{rel} named in the test")
            if not said:
                out.unmap(rel, "not source, a test or prose, and no test names it")
    add_dynamic(out, root, changed, tests)
    add_candidate_build(out, changed, reverse, tests)
    add_command_docs(out, root, changed, deleted, tests)
    add_tree_wide(out, root, changed, deleted, tests)
    return out


def runnable(root: Path, picked: Selection) -> list[str]:
    """The test files ``quick`` runs: those the change reaches firmly, and the tree-wide guards where a path maps to nothing."""
    files = set(picked.files) - picked.loose
    if picked.unmapped:
        files.update(f"tests/{g}" for g in GUARDS if (root / "tests" / g).is_file())
    return bounded(root, picked, files)[0]


def covering(root: Path, picked: Selection) -> set[str]:
    """The tests that cover a changed path itself: a changed test, one that imports or names the path, a hook guard where a hook
    reaches it, one named after it, and the tree-wide guards."""
    tests = test_files(root)
    known = index(root)
    reverse, _raws = reverse_graph(root, known, memo_path(root))
    scripts = None
    out = {f"tests/{name}" for name in GUARDS}
    for rel in picked.changed:
        out.update([rel] if rel in tests else [])
        module = module_of(rel)
        if module:
            out.update(f"tests/{name[6:]}.py" for name in reverse.get(module, ()) if name.startswith("tests."))
        said = mentioning(root, rel, tests)
        if Path(rel).stem in ("__init__", "__main__"):    # every package has one: only the whole path names this one
            said = [name for name in said if rel in (root / name).read_text(encoding="utf-8", errors="replace")]
        out.update(said)
        if rel.startswith("scripts/"):
            scripts = scripts or rules.ReferenceIndex(rules.corpus(root))
            users = [name for name, _reason in scripts.referrers(rel)]
            out.update(name for name in users if name in tests)
            if rel.startswith("scripts/hooks/") or any(name.startswith("scripts/hooks/") for name in users):
                out.update(HOOK_TESTS)
        stem = Path(rel).stem.removeprefix("test_")
        if stem not in ("__init__", "__main__"):
            out.update(name for name in tests if re.fullmatch(rf"test_{re.escape(stem)}(_.*)?\.py", Path(name).name))
    return out


def bounded(root: Path, picked: Selection, files: set[str]) -> tuple[list[str], str]:
    """What runs of the selected ``files``, and a note naming what is left out ("" when nothing is).

    A test of `REAL_DEVICE` changes the device it runs on, so only CI picks it. Past `LIMIT` files only those that cover the change
    itself run (`covering`, and those a rule picked to check it), every one of them: what is left out reaches the change only
    through something else, and no covering test is dropped for where its name sorts."""
    notes = []
    if not os.environ.get("CI") and (real := sorted(files & REAL_DEVICE)):
        files = files - REAL_DEVICE
        notes.append(f"left out, since they change the real device they run on and only CI picks them: {' '.join(real)}")
    kept = sorted(files)
    if len(files) > LIMIT:
        kept = sorted(files & (covering(root, picked) | picked.checks))
        notes.append(f"the change reaches {len(files)} test files, over {LIMIT}: the {len(kept)} that cover it run, and the rest, which "
                     f"only a release runs, are left out: {' '.join(sorted(files - set(kept)))}. "
                     "Name any the change needs: poolhouse test all tests/<file>.py")
    return kept, ". ".join(notes)


def lines(root: Path, *args: str) -> list[str]:
    """Output lines of a git command run in ``root``."""
    done = testprocess.run(["git", *args], cwd=root)
    if done.returncode:
        raise RuntimeError(f"git {' '.join(args)}: {done.stderr.strip()}")
    return [x for x in done.stdout.splitlines() if x]


def changed_since(root: Path, base: str) -> tuple[list[str], frozenset[str]]:
    """Paths changed against the merge-base with ``base``, working tree and untracked included.

    The second value is the subset that no longer exists.
    """
    mb = lines(root, "merge-base", base, "HEAD")[0]
    paths = set(lines(root, "diff", "--name-only", "--no-renames", mb))
    paths |= set(lines(root, "ls-files", "--others", "--exclude-standard"))
    gone = frozenset(p for p in paths if not (root / p).exists())
    return sorted(paths), gone
