"""Everything an installer names exists, and the dev install links every console script the project declares."""

from __future__ import annotations

import ast
import os
import re
import subprocess
import tomllib
from pathlib import Path

import pytest

from poolhouse import runtime_cli

REPO = Path(__file__).resolve().parent.parent
SOURCE = REPO / "src"
INSTALLERS = {"install.sh": REPO / "packaging" / "install.sh", "install.ps1": REPO / "packaging" / "install.ps1"}
APP_PROGRAMS = {"poolhouse-headless"}   # the app's own program: frozen into the bundle, not a console script of the project
DECLARED = set(tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))["project"]["scripts"])


def module_file(name: str) -> Path | None:
    base = SOURCE.joinpath(*name.split("."))
    return next((path for path in (base.with_suffix(".py"), base / "__init__.py") if path.is_file()), None)


def defined_in(path: Path) -> set[str]:
    """The names a module defines or imports at its top level, under an ``if`` too: a package that binds its names on first use
    (`poolhouse.hub`) lists them under ``TYPE_CHECKING``."""
    names: set[str] = set()
    todo = list(ast.parse(path.read_text(encoding="utf-8")).body)
    while todo:
        node = todo.pop()
        if isinstance(node, ast.If):
            todo += [*node.body, *node.orelse]
        elif isinstance(node, ast.FunctionDef | ast.ClassDef):
            names.add(node.name)
        elif isinstance(node, ast.Assign):
            names.update(target.id for target in node.targets if isinstance(target, ast.Name))
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            names.add(node.target.id)
        elif isinstance(node, ast.Import | ast.ImportFrom):
            names.update((alias.asname or alias.name).split(".")[0] for alias in node.names)
    return names


def flags_of(command: str) -> set[str]:
    sub = next(action for action in runtime_cli.GROUP.parser()._actions if getattr(action, "choices", None)).choices[command]
    return {option for action in sub._actions for option in action.option_strings}


@pytest.mark.parametrize("installer", sorted(INSTALLERS))
def test_every_module_a_python_m_command_of_the_installer_names_exists(installer):
    named = re.findall(r"-m (poolhouse(?:\.\w+)+)", INSTALLERS[installer].read_text(encoding="utf-8"))
    assert named
    assert [name for name in named if module_file(name) is None] == []


@pytest.mark.parametrize("installer", sorted(INSTALLERS))
def test_every_name_an_installer_imports_from_poolhouse_is_defined_there(installer):
    text = INSTALLERS[installer].read_text(encoding="utf-8")
    missing = []
    for module, names in re.findall(r"from (poolhouse(?:\.\w+)*) import ([\w, ]+?)(?:[;'\n])", text):
        path = module_file(module)
        for name in (part.strip() for part in names.split(",")):
            if path is None or (name not in defined_in(path) and module_file(f"{module}.{name}") is None):
                missing.append(f"{module}.{name}")
    assert missing == []


@pytest.mark.parametrize("installer", sorted(INSTALLERS))
def test_every_console_script_an_installer_runs_is_declared_by_the_project(installer):
    text = INSTALLERS[installer].read_text(encoding="utf-8")
    named = set(re.findall(r"\$BIN/(poolhouse[\w-]*)", text)) | set(re.findall(r'"(poolhouse[\w-]*)\.exe"', text))
    assert named
    assert named - DECLARED - APP_PROGRAMS == set()


@pytest.mark.parametrize("installer", sorted(INSTALLERS))
def test_every_runtime_command_and_flag_an_installer_runs_is_one_the_runtime_command_takes(installer):
    lines = [line for line in INSTALLERS[installer].read_text(encoding="utf-8").splitlines() if "poolhouse.runtime_cli" in line]
    assert lines
    for line in lines:
        command = re.search(r"poolhouse\.runtime_cli\s+(\w[\w-]*)", line)
        assert command and flags_of(command[1]), line
        assert set(re.findall(r"\s(--[a-z-]+)", line)) <= flags_of(command[1]), line


def function_text(name: str) -> str:
    found = re.search(rf"^{name}\(\) \{{\n.*?^\}}\n", INSTALLERS["install.sh"].read_text(encoding="utf-8"), re.M | re.S)
    assert found, f"install.sh defines no {name}"
    return found[0]


def run_functions(tmp_path: Path, *calls: str) -> subprocess.CompletedProcess[str]:
    script = "say() { :; }\n" + function_text("link_scripts") + function_text("unlink_scripts") + "\n".join(calls) + "\n"
    env = {"PATH": os.defpath, "HOME": str(tmp_path / "home"), "POOLHOUSE_DEST": str(tmp_path / "bin"), "MODE": "dev"}
    return subprocess.run(["sh", "-c", script], capture_output=True, text=True, timeout=60, env=env)


@pytest.fixture
def venv_bin(tmp_path):
    folder = tmp_path / "venv" / "bin"
    folder.mkdir(parents=True)
    for name in (*DECLARED, "pip", "python"):
        (folder / name).write_text("#!/bin/sh\n")
        (folder / name).chmod(0o755)
    (folder / "poolhouse-not-a-program").write_text("data")
    (tmp_path / "bin").mkdir()
    return folder


def test_the_dev_install_links_every_console_script_the_project_declares_and_nothing_else(tmp_path, venv_bin):
    done = run_functions(tmp_path, f"link_scripts '{venv_bin}'")
    assert done.returncode == 0, done.stderr
    linked = {path.name for path in (tmp_path / "bin").iterdir()}
    assert linked == DECLARED
    assert all((tmp_path / "bin" / name).resolve() == (venv_bin / name).resolve() for name in DECLARED)


def test_a_command_file_that_is_already_there_stays_and_a_stale_link_is_replaced(tmp_path, venv_bin):
    bridge, stale = tmp_path / "bin" / "poolhouse-workspace", tmp_path / "bin" / "poolhouse-traind"
    bridge.write_text("#!/bin/sh\nexec launcher\n")
    stale.symlink_to(tmp_path / "gone" / "poolhouse-traind")
    assert run_functions(tmp_path, f"link_scripts '{venv_bin}'").returncode == 0
    assert not bridge.is_symlink() and bridge.read_text() == "#!/bin/sh\nexec launcher\n"
    assert stale.resolve() == (venv_bin / "poolhouse-traind").resolve()


def test_the_links_an_earlier_install_made_are_taken_away_before_the_runtime_writes_its_own_commands(tmp_path, venv_bin):
    run_functions(tmp_path, f"link_scripts '{venv_bin}'")
    other, mine = tmp_path / "elsewhere", tmp_path / "bin" / "poolhouse-mine"
    other.write_text("x")
    mine.symlink_to(other)
    (tmp_path / "bin" / "poolhouse-kept").write_text("a regular file")
    assert run_functions(tmp_path, f"unlink_scripts '{venv_bin}'").returncode == 0
    assert sorted(path.name for path in (tmp_path / "bin").iterdir()) == ["poolhouse-kept", "poolhouse-mine"]


def test_a_link_to_a_command_the_package_no_longer_declares_is_removed_on_upgrade(tmp_path, venv_bin):
    gone, elsewhere = tmp_path / "bin" / "poolhouse-serve", tmp_path / "bin" / "poolhouse-mine"
    gone.symlink_to(venv_bin / "poolhouse-serve")   # an earlier install's link; the upgraded venv has no such script
    elsewhere.symlink_to(tmp_path / "not-there")
    assert run_functions(tmp_path, f"link_scripts '{venv_bin}'").returncode == 0
    assert not gone.is_symlink() and elsewhere.is_symlink()
