"""contracts/state-folders.toml names every folder poolhouse keeps under its state root, and says what each one holds.

The scan is an AST walk of `src/poolhouse` for `home.state("...")` and `home.guarded("...")` (the module, or the two functions
imported from it): the literal first part of the path is the folder. A folder the code starts using is not in the file until
someone writes down its concept, and a folder the file keeps after the code stopped using it is refused too.
"""

from __future__ import annotations

import ast
import tomllib
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SRC = REPO / "src" / "poolhouse"
CONTRACT = REPO / "contracts" / "state-folders.toml"
FUNCTIONS = ("state", "guarded")


def _imports(tree: ast.AST) -> tuple[set[str], dict[str, str]]:
    """The names the module is bound to, and the local name of each of its functions this file imported."""
    modules: set[str] = set()
    functions: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            for alias in node.names:
                if alias.name == "home" and (node.module or "").split(".")[-1] in ("poolhouse", ""):
                    modules.add(alias.asname or alias.name)
                elif (node.module or "").split(".")[-1] == "home" and alias.name in FUNCTIONS:
                    functions[alias.asname or alias.name] = alias.name
        elif isinstance(node, ast.Import):
            modules.update(a.asname for a in node.names if a.name == "poolhouse.home" and a.asname)
    return modules | {"home", "_home"}, functions


def folders(root: Path = SRC) -> dict[str, set[str]]:
    """Folder (the literal first part of a state path) -> the functions that name it (`state`, `guarded`)."""
    found: dict[str, set[str]] = {}
    for path in sorted(root.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        modules, functions = _imports(tree)
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or not node.args:
                continue
            func = node.func
            if isinstance(func, ast.Attribute) and func.attr in FUNCTIONS and isinstance(func.value, ast.Name) \
                    and func.value.id in modules:
                how = func.attr
            elif isinstance(func, ast.Name) and func.id in functions:
                how = functions[func.id]
            else:
                continue
            first = node.args[0]
            if isinstance(first, ast.Constant) and isinstance(first.value, str):
                found.setdefault(first.value, set()).add(how)
    return found


def recorded() -> dict[str, dict]:
    rows = tomllib.loads(CONTRACT.read_text(encoding="utf-8"))["folder"]
    assert len({r["name"] for r in rows}) == len(rows), "a folder is listed twice"
    return {r["name"]: r for r in rows}


def unnamed(held: dict[str, dict], seen: dict[str, set[str]]) -> list[str]:
    """The folders the file lists that no code names and that are not retired: a retired folder stays, with `via = []`, only for the install-time
    reset that removes it (docs/design-job-rename.md)."""
    return sorted(name for name in set(held) - set(seen) if not (held[name].get("retired") and held[name]["via"] == []))


def test_the_file_equals_the_folders_the_code_names() -> None:
    held, seen = recorded(), folders()
    assert sorted(set(seen) - set(held)) == [], "state folders the file does not list (add each with its concept)"
    assert unnamed(held, seen) == [], "state folders the file lists that no code names any more (a retired one keeps `via = []`)"


def test_each_folder_says_which_function_names_it_and_what_it_holds() -> None:
    seen = folders()
    for name, row in recorded().items():
        assert row["concept"].strip(), name
        assert sorted(row["via"]) == sorted(seen.get(name, ())), f"{name}: named through {sorted(seen.get(name, ()))}"
        assert isinstance(row.get("retired", False), bool), name


def test_a_retired_folder_that_no_code_names_may_stay_for_the_reset_and_no_other_may() -> None:
    held = {"old": {"retired": True, "via": []}, "kept": {"retired": True, "via": ["state"]}, "stale": {"via": []}, "stale-retired": {"retired": True, "via": ["state"]}}
    assert unnamed(held, {"kept": {"state"}}) == ["stale", "stale-retired"]


def test_a_folder_named_by_new_code_is_found(tmp_path: Path) -> None:
    (tmp_path / "one.py").write_text('from poolhouse import home\nhome.state("fresh", "x")\nhome.guarded("sealed")\n')
    (tmp_path / "two.py").write_text('from poolhouse.home import state as where\nwhere("loose.json")\nwhere(name)\n')
    (tmp_path / "three.py").write_text('def state(x):\n    return x\nstate("not-home")\n')
    assert folders(tmp_path) == {"fresh": {"state"}, "sealed": {"guarded"}, "loose.json": {"state"}}


def test_the_scan_reaches_the_folders_of_this_tree() -> None:
    assert {"jobs", "node", "authority.json"} <= set(folders())

