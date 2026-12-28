"""contracts/state-folders.toml names every folder poolhouse keeps under its state root, and says what each one holds.

The scan is an AST walk of `src/poolhouse` for `home.state(...)` and `accountroots.guarded(...)` (the module, or the function
imported from it): the first part of the path is the folder, written as a literal or as a string constant of the module or of
`home`. A folder the code starts using is not in the file until someone writes down its concept, and a folder the file keeps
after the code stopped using it is refused too.
"""

from __future__ import annotations

import ast
import tomllib
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SRC = REPO / "src" / "poolhouse"
CONTRACT = REPO / "contracts" / "state-folders.toml"
FUNCTIONS = {"state": "home", "guarded": "accountroots"}
"""Each function that names a state folder, and the module of `poolhouse` it is in."""


def _imports(tree: ast.AST) -> tuple[dict[str, str], dict[str, str]]:
    """The local names of `home` and `accountroots` in this file, and of each of their functions it imported."""
    modules = {"home": "home", "_home": "home", "accountroots": "accountroots"}
    functions: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            package = (node.module or "").split(".")[-1]
            for alias in node.names:
                if alias.name in FUNCTIONS.values() and package in ("poolhouse", ""):
                    modules[alias.asname or alias.name] = alias.name
                elif FUNCTIONS.get(alias.name) == package:
                    functions[alias.asname or alias.name] = alias.name
        elif isinstance(node, ast.Import):
            modules.update({a.asname: a.name.split(".")[-1] for a in node.names
                            if a.asname and a.name.removeprefix("poolhouse.") in FUNCTIONS.values()})
    return modules, functions


def _constants(tree: ast.Module) -> dict[str, str]:
    """The module-level names bound to a string literal, with the string."""
    return {target.id: node.value.value for node in tree.body
            if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str)
            for target in node.targets if isinstance(target, ast.Name)}


HOME = _constants(ast.parse((SRC / "home.py").read_text(encoding="utf-8")))


def _folder(first: ast.expr, own: dict[str, str], modules: dict[str, str]) -> str | None:
    """The folder a call's first argument names: a literal, a constant of the module or one of `home`'s; None when computed."""
    if isinstance(first, ast.Constant) and isinstance(first.value, str):
        return first.value
    if isinstance(first, ast.Name):
        return own.get(first.id)
    if isinstance(first, ast.Attribute) and isinstance(first.value, ast.Name) and modules.get(first.value.id) == "home":
        return HOME.get(first.attr)
    return None


def folders(root: Path = SRC) -> dict[str, set[str]]:
    """Folder (the first part of a state path) -> the functions that name it (`state`, `guarded`)."""
    found: dict[str, set[str]] = {}
    for path in sorted(root.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        modules, functions = _imports(tree)
        own = _constants(tree)
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or not node.args:
                continue
            func = node.func
            if isinstance(func, ast.Attribute) and func.attr in FUNCTIONS and isinstance(func.value, ast.Name) \
                    and modules.get(func.value.id) == FUNCTIONS[func.attr]:
                how = func.attr
            elif isinstance(func, ast.Name) and func.id in functions:
                how = functions[func.id]
            else:
                continue
            if (name := _folder(node.args[0], own, modules)) is not None:
                found.setdefault(name, set()).add(how)
    return found


def recorded() -> dict[str, dict]:
    rows = tomllib.loads(CONTRACT.read_text(encoding="utf-8"))["folder"]
    assert len({r["name"] for r in rows}) == len(rows), "a folder is listed twice"
    return {r["name"]: r for r in rows}


def test_the_file_equals_the_folders_the_code_names() -> None:
    held, seen = recorded(), folders()
    assert sorted(set(seen) - set(held)) == [], "state folders the file does not list (add each with its concept)"
    assert sorted(set(held) - set(seen)) == [], "state folders the file lists that no code names any more"


def test_each_folder_says_which_function_names_it_and_what_it_holds() -> None:
    seen = folders()
    for name, row in recorded().items():
        assert row["concept"].strip(), name
        assert sorted(row["via"]) == sorted(seen.get(name, ())), f"{name}: named through {sorted(seen.get(name, ()))}"


def test_a_folder_named_by_new_code_is_found(tmp_path: Path) -> None:
    (tmp_path / "one.py").write_text('from poolhouse import accountroots, home\nhome.state("fresh", "x")\naccountroots.guarded("sealed")\n')
    (tmp_path / "two.py").write_text('from poolhouse.home import state as where\nwhere("loose.json")\nwhere(name)\n')
    (tmp_path / "three.py").write_text('def state(x):\n    return x\nstate("not-home")\n')
    (tmp_path / "four.py").write_text('from poolhouse import accountroots, home\nKEPT = "held"\naccountroots.guarded(KEPT, "x")\nhome.state(home.DAEMON)\n')
    assert folders(tmp_path) == {"fresh": {"state"}, "sealed": {"guarded"}, "loose.json": {"state"}, "held": {"guarded"},
                                 "traind": {"state"}}


def test_the_scan_reaches_the_folders_of_this_tree() -> None:
    assert {"jobs", "node", "authority.json"} <= set(folders())

