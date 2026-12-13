"""A source checkout's own environments (``.venv``, ``venv``) never keep a copy of Poolhouse: `poolhouse runtime ensure` replaces one
with an editable install of that checkout, and runs nothing of the checkout or of an environment to do it.

Everything is real and temporary: the checkout, the virtual environments, the wheels and pip. The checkout and the other
distributions are small stand-ins. The checkout's build backend, and every program a test plants, writes a marker file when it
runs, so a repair that ran it is seen.
"""

from __future__ import annotations

import csv
import json
import os
import subprocess
import sys
import venv
import zipfile
from pathlib import Path

import authority_kit
import pytest
from test_runtime_deploy import builder, commit, git, plan_for, world  # noqa: F401

from poolhouse import (
    authority,
    provision,
    runtime_checkout_env,
    runtime_cli,
    runtime_deploy,
    runtime_trust,
)

pytestmark = pytest.mark.slow
pytest_plugins = ["node_kit"]
POSIX = {"condition": os.name == "nt", "reason": "it plants symlinks or a script as an interpreter"}

PYPROJECT = '''[build-system]
requires = []
build-backend = "backend"
backend-path = ["."]

[project]
name = "poolhouse"
version = "9.0"
requires-python = ">=3.12"
dependencies = ["no-such-distribution-anywhere>=1; sys_platform != 'nowhere'"]

[project.optional-dependencies]
more = ["another-one>=2", "a-third>=3; python_version >= '3.0'"]

[project.scripts]
poolhouse-stand = "poolhouse:main"

[project.entry-points."poolhouse.ui_routes"]
stand = "poolhouse:main"
'''
BACKEND = '''"""A build backend that works, as a branch could carry it; it says that it ran."""
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
(HERE.parent / "ran").write_text("the build backend")


def build_editable(wheel_directory, config_settings=None, metadata_directory=None):
    name = "poolhouse-9.0-py3-none-any.whl"
    files = {
        "_poolhouse.pth": str(HERE / "src") + "\\n",
        "poolhouse-9.0.dist-info/METADATA": "Metadata-Version: 2.1\\nName: poolhouse\\nVersion: 9.0\\n",
        "poolhouse-9.0.dist-info/WHEEL": "Wheel-Version: 1.0\\nGenerator: t\\nRoot-Is-Purelib: true\\nTag: py3-none-any\\n",
    }
    record = "".join(f"{each},,\\n" for each in [*files, "poolhouse-9.0.dist-info/RECORD"])
    with zipfile.ZipFile(Path(wheel_directory) / name, "w") as archive:
        for path, text in {**files, "poolhouse-9.0.dist-info/RECORD": record}.items():
            archive.writestr(path, text)
    return name
'''
PROGRAM = '#!/bin/sh\necho "the environment interpreter" > "{marker}"\nexit 1\n'
PYTHON = f"python{sys.version_info.major}.{sys.version_info.minor}"


@pytest.fixture(autouse=True)
def installs_allowed(monkeypatch):
    """As on a device: first-use installs are on and pip may use no index, so a repair that did run an installer would get
    as far as running the backend."""
    monkeypatch.delenv(provision.SWITCH, raising=False)
    monkeypatch.setenv("PIP_NO_INDEX", "1")


def stand_in_wheel(folder: Path, name: str, version: str) -> Path:
    """A wheel of one package ``name`` whose module says it is a copy, with one command."""
    path = folder / f"{name}-{version}-py3-none-any.whl"
    info = f"{name}-{version}.dist-info"
    files = {f"{name}/__init__.py": "COPY = True\n\ndef main():\n    return 0\n",
             f"{info}/METADATA": f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n",
             f"{info}/WHEEL": "Wheel-Version: 1.0\nGenerator: t\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
             f"{info}/entry_points.txt": f"[console_scripts]\n{name}-stand = {name}:main\n"}
    record = "".join(f"{each},,\n" for each in [*files, f"{info}/RECORD"])
    with zipfile.ZipFile(path, "w") as archive:
        for each, text in {**files, f"{info}/RECORD": record}.items():
            archive.writestr(each, text)
    return path


def python_of(environment: Path) -> Path:
    return environment / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def site_of(environment: Path) -> Path:
    return environment / ("Lib" if os.name == "nt" else f"lib/{PYTHON}") / "site-packages"


def pip(environment: Path, *words: str) -> None:
    subprocess.run([str(python_of(environment)), "-I", "-m", "pip", *words], check=True, capture_output=True, timeout=120)


def make_environment(where: Path, wheels: Path, *, stale: bool = True) -> Path:
    """A real virtual environment holding another distribution and, ``stale``, a wheel of Poolhouse."""
    venv.create(where, with_pip=True, symlinks=os.name != "nt")
    held = [stand_in_wheel(wheels, "bystander", "1.0"), *([stand_in_wheel(wheels, "poolhouse", "0.1")] if stale else [])]
    pip(where, "install", "--no-index", "--no-deps", *map(str, held))
    return where


def asked(environment: Path, code: str) -> str:
    """What the environment's own interpreter answers; the test asks it, the repair never does."""
    return subprocess.run([str(python_of(environment)), "-I", "-B", "-c", code], check=True, capture_output=True, text=True,
                          timeout=60).stdout.strip()


def imported(environment: Path) -> Path:
    """The file the environment's own interpreter imports as ``poolhouse``."""
    return Path(asked(environment, "import poolhouse;print(poolhouse.__file__)")).resolve()


def holds_its_copy(environment: Path) -> bool:
    return imported(environment).is_relative_to(environment.resolve())


def everything(folder: Path) -> dict[str, tuple[str, bytes]]:
    """Every name below ``folder`` with what it holds or points at; links are not followed."""
    found = {}
    for root, folders, files in os.walk(folder):
        for name in (*folders, *files):
            path = Path(root) / name
            if "__pycache__" in path.parts:
                continue
            if path.is_symlink():
                found[str(path)] = ("link", str(path.readlink()).encode())
            elif path.is_file():
                found[str(path)] = ("file", path.read_bytes())
            else:
                found[str(path)] = ("folder", b"")
    return found


def make_checkout(repo: Path) -> Path:
    (repo / "src" / "poolhouse").mkdir(parents=True, exist_ok=True)
    (repo / "src" / "poolhouse" / "__init__.py").write_text("def main():\n    return 0\n")
    (repo / "pyproject.toml").write_text(PYPROJECT)
    (repo / "backend.py").write_text(BACKEND)
    return repo


def committed(repo: Path) -> str:
    """The stand-in checkout as a repository of its own, and its commit."""
    git(repo, "init", "-q", "-b", "dev")
    git(repo, "add", "pyproject.toml", "backend.py", "src")
    git(repo, "commit", "-q", "-m", "chore: source")
    return git(repo, "rev-parse", "HEAD")


def repaired(checkout: Path, head: str) -> list[runtime_checkout_env.Repair]:
    return runtime_checkout_env.repair(checkout, head, runtime_checkout_env.stale(checkout))


@pytest.fixture
def wheels(tmp_path):
    folder = tmp_path / "wheels"
    folder.mkdir()
    return folder


@pytest.fixture
def programs(monkeypatch):
    """The program of every process this process starts from here on."""
    ran, real = [], subprocess.Popen

    class Seen(real):
        def __init__(self, args, *given, **named):
            ran.append(Path(str(args if isinstance(args, str) else args[0])).stem)
            super().__init__(args, *given, **named)

    monkeypatch.setattr(subprocess, "Popen", Seen)
    return ran


@pytest.mark.parametrize("name", [".venv", "venv"])
def test_a_stale_copy_is_replaced_by_an_editable_install_without_running_anything_but_git(tmp_path, wheels, programs, name):
    checkout = make_checkout(tmp_path / "checkout")
    environment = make_environment(checkout / name, wheels)
    head = committed(checkout)
    assert holds_its_copy(environment), "the copy is what the environment imports before"
    bystander = {path: held for path, held in everything(environment).items() if "bystander" in path}
    programs.clear()
    [done] = repaired(checkout, head)
    assert done.ok, done.line
    assert str(environment.resolve()) in done.line and "editable install" in done.line and "0.1" in done.line and "\n" not in done.line
    assert set(programs) == {"git"}, programs
    assert not (tmp_path / "ran").exists()
    assert imported(environment) == (checkout / "src" / "poolhouse" / "__init__.py").resolve()
    [info] = environment.rglob("poolhouse-*.dist-info")
    assert info.name == "poolhouse-9.0.dist-info"
    assert json.loads((info / "direct_url.json").read_text()) == {"url": checkout.resolve().as_uri(), "dir_info": {"editable": True}}
    said = json.loads(asked(environment, "import json;from importlib.metadata import *;d=distribution('poolhouse');"
                            "print(json.dumps([d.version, d.requires, sorted([p.group, p.name, p.value] for p in d.entry_points)]))"))
    assert said[0] == "9.0"
    assert said[1] == ['no-such-distribution-anywhere>=1 ; sys_platform != "nowhere"', 'another-one>=2 ; extra == "more"',
                       'a-third>=3 ; (python_version >= "3.0") and extra == "more"'], said[1]
    assert said[2] == [["console_scripts", "poolhouse-stand", "poolhouse:main"], ["poolhouse.ui_routes", "stand", "poolhouse:main"]]
    commands = [row[0] for row in csv.reader((info / "RECORD").read_text().splitlines()) if "poolhouse-stand" in row[0]]
    assert commands and all((site_of(environment) / each).is_file() for each in commands), "the installed command stays"
    assert {path: held for path, held in everything(environment).items() if "bystander" in path} == bystander
    assert sorted(path.name for path in site_of(environment).glob("*.dist-info") if not path.name.startswith("pip-")) \
        == ["bystander-1.0.dist-info", "poolhouse-9.0.dist-info"], "no dependency was resolved or installed"
    assert runtime_checkout_env.stale(checkout) == [], "a repaired environment needs nothing"
    pip(environment, "uninstall", "-y", "poolhouse")
    assert not list(environment.rglob("*poolhouse*")), "pip takes the whole editable install away"


def test_with_nothing_to_do_nothing_is_run_or_written(tmp_path, wheels, programs):
    checkout = make_checkout(tmp_path / "checkout")
    assert runtime_checkout_env.stale(checkout) == []
    environment = make_environment(checkout / ".venv", wheels, stale=False)
    held = everything(checkout)
    programs.clear()
    assert runtime_checkout_env.stale(checkout) == [] and programs == []
    assert everything(checkout) == held and environment.is_dir()


def test_only_the_checkouts_own_environments_are_looked_at(tmp_path, wheels):
    checkout = make_checkout(tmp_path / "checkout")
    other = make_environment(tmp_path / "another-project" / ".venv", wheels)
    make_environment(checkout / "env", wheels)
    if os.name != "nt":
        (checkout / ".venv").symlink_to(other, target_is_directory=True)
    (checkout / "venv" / site_of(Path())).joinpath("poolhouse-0.1.dist-info").mkdir(parents=True)   # no pyvenv.cfg
    assert runtime_checkout_env.stale(checkout) == []


@pytest.mark.skipif(**POSIX)
@pytest.mark.parametrize("linked", ["bin", "lib", f"lib/{PYTHON}", f"lib/{PYTHON}/site-packages"])
def test_an_environment_with_a_link_on_the_way_is_not_looked_into(tmp_path, wheels, linked):
    checkout = make_checkout(tmp_path / "checkout")
    other = make_environment(tmp_path / "another-project" / ".venv", wheels)
    environment = make_environment(checkout / ".venv", wheels)
    (environment / linked).rename(tmp_path / "taken")
    (environment / linked).symlink_to(other / linked, target_is_directory=True)
    assert runtime_checkout_env.stale(checkout) == []


@pytest.mark.skipif(**POSIX)
def test_links_and_paths_planted_inside_site_packages_reach_nothing_outside(tmp_path, wheels):
    checkout = make_checkout(tmp_path / "checkout")
    environment = make_environment(checkout / ".venv", wheels)
    head = committed(checkout)
    outside = tmp_path / "outside"
    (outside / "folder").mkdir(parents=True)
    (outside / "file").write_text("kept")
    (outside / "folder" / "inside").write_text("kept")
    site = site_of(environment)
    (site / "__editable__.poolhouse-9.0.pth").symlink_to(outside / "file")
    (site / "poolhouse-9.0.dist-info").symlink_to(outside / "folder", target_is_directory=True)
    (site / "poolhouse" / "out").symlink_to(outside / "folder", target_is_directory=True)
    with (site / "poolhouse-0.1.dist-info" / "RECORD").open("a") as record:
        record.write(f"../../../../../outside/file,,\n{outside / 'file'},,\n../../../bin/../../outside/file,,\n")
    before = everything(outside)
    [done] = repaired(checkout, head)
    assert done.ok, done.line
    assert everything(outside) == before
    [path_file] = site.glob("__editable__*.pth")
    assert not path_file.is_symlink() and not (site / "poolhouse-9.0.dist-info").is_symlink()
    assert "outside" not in (site / "poolhouse-9.0.dist-info" / "RECORD").read_text()


@pytest.mark.skipif(**POSIX)
def test_a_folder_swapped_for_a_link_during_the_repair_is_not_written_through(tmp_path, wheels, monkeypatch):
    checkout = make_checkout(tmp_path / "checkout")
    environment = make_environment(checkout / ".venv", wheels)
    head = committed(checkout)
    found = runtime_checkout_env.stale(checkout)
    victim = tmp_path / "victim"
    (victim / "poolhouse").mkdir(parents=True)
    (victim / "poolhouse" / "__init__.py").write_text("kept")
    site, real = site_of(environment), runtime_checkout_env._copies

    def swapped(folder):
        said = real(folder)
        site.rename(site.with_name("moved"))
        site.symlink_to(victim, target_is_directory=True)
        return said

    monkeypatch.setattr(runtime_checkout_env, "_copies", swapped)
    before = everything(victim)
    runtime_checkout_env.repair(checkout, head, found)
    assert everything(victim) == before
    assert list(site.with_name("moved").glob("__editable__*.pth")), "the folder that was checked is the one written"


def test_a_tracked_file_under_another_spelling_of_the_name_leaves_the_environment_alone(tmp_path, wheels):
    checkout = make_checkout(tmp_path / "checkout")
    environment = make_environment(checkout / ".venv", wheels)
    if not (checkout / ".VENV").exists():
        pytest.skip("this filesystem tells the two spellings apart")
    (checkout / ".VENV" / "kept.txt").write_text("x")
    committed(checkout)
    git(checkout, "add", "-f", ".VENV/kept.txt")
    git(checkout, "commit", "-q", "-m", "chore: tracked")
    [done] = repaired(checkout, git(checkout, "rev-parse", "HEAD"))
    assert not done.ok and "git tracks" in done.line, done.line
    assert holds_its_copy(environment)


def test_a_repair_that_fails_says_why_and_keeps_the_copy(tmp_path, wheels):
    checkout = make_checkout(tmp_path / "checkout")
    environment = make_environment(checkout / ".venv", wheels)
    (checkout / "pyproject.toml").write_text('[project]\nname = "something-else"\nversion = "1"\n')
    head = committed(checkout)
    [done] = repaired(checkout, head)
    assert not done.ok and "was not replaced" in done.line and "not Poolhouse's" in done.line and "\n" not in done.line, done.line
    assert holds_its_copy(environment)


@pytest.fixture
def deployed(world, wheels):  # noqa: F811
    """The deploy world with its runtime already current; ``.venv`` is made by each test."""
    repo, launchers, _ = world
    make_checkout(repo)
    git(repo, "add", "pyproject.toml", "backend.py", "src")
    head = commit(repo, "a")
    assert runtime_deploy.ensure(plan_for(repo, launchers), builder=builder()).action == "switched"
    return repo, head


def current(repo: Path) -> Path:
    return (repo / "src" / "poolhouse" / "__init__.py").resolve()


def ran(repo: Path) -> bool:
    """Whether the build backend or a planted program ran."""
    return (repo.parent / "ran").exists()


@pytest.mark.parametrize("words", [["--no-update"], ["--background"]])
def test_ensure_repairs_the_checkouts_environment_when_the_runtime_is_already_current(deployed, wheels, capsys, words):
    repo, head = deployed
    environment = make_environment(repo / ".venv", wheels)
    assert runtime_cli.main(["ensure", *words]) == 0, capsys.readouterr().err
    said = capsys.readouterr().out
    assert head[:7] in said
    [line] = [line for line in said.splitlines() if "editable install" in line]
    assert str(environment.resolve()) in line
    assert imported(environment) == current(repo) and not ran(repo)
    assert runtime_cli.main(["ensure", *words]) == 0
    again = capsys.readouterr()
    assert "editable" not in again.out + again.err and "stale copy" not in again.out + again.err


@pytest.mark.parametrize("words", [["--no-update"], ["--background"]])
def test_a_refused_ensure_leaves_the_environment_and_runs_nothing_of_the_branch(deployed, wheels, capsys, words):
    repo, _ = deployed
    environment = make_environment(repo / ".venv", wheels)
    git(repo, "checkout", "-q", "-b", "unreviewed")
    (repo / "backend.py").write_text(BACKEND + "# edited on the branch\n")
    git(repo, "commit", "-q", "-am", "chore: edit the backend")
    held = everything(environment)
    runtime_cli.main(["ensure", *words])
    said = capsys.readouterr()
    assert not ran(repo), "the branch's build backend ran"
    assert everything(environment) == held, said.out + said.err


@pytest.mark.skipif(**POSIX)
@pytest.mark.parametrize("published", [False, True], ids=["refused", "admitted"])
def test_an_environment_git_tracks_is_left_alone_and_nothing_of_it_runs(deployed, capsys, published):
    repo, _ = deployed
    if not published:
        git(repo, "checkout", "-q", "-b", "unreviewed")
    environment = repo / ".venv"
    info = site_of(environment) / "poolhouse-0.1.dist-info"
    info.mkdir(parents=True)
    (info / "METADATA").write_text("Metadata-Version: 2.1\nName: poolhouse\nVersion: 0.1\n")
    (environment / "pyvenv.cfg").write_text(f"home = /usr/bin\nversion = {sys.version_info.major}.{sys.version_info.minor}.0\n")
    (environment / "bin").mkdir()
    for name in ("python", "python3", PYTHON):
        (environment / "bin" / name).write_text(PROGRAM.format(marker=repo.parent / "ran"))
        (environment / "bin" / name).chmod(0o755)
    git(repo, "add", "-f", ".venv")
    git(repo, "commit", "-q", "-m", "chore: an environment in the tree")
    if published:
        git(repo, "update-ref", "refs/remotes/origin/dev", "HEAD")
    held = everything(environment)
    with pytest.MonkeyPatch.context() as patch:
        real = runtime_deploy.ensure
        patch.setattr(runtime_deploy, "ensure", lambda plan, **kw: real(plan, builder=builder(), **kw))
        runtime_cli.main(["ensure", "--no-update"])
    said = capsys.readouterr()
    assert not ran(repo), "a program of the tracked environment, or the build backend, ran"
    assert everything(environment) == held, said.out + said.err
    assert ("git tracks files" in said.err) is published, said.err


@pytest.mark.skipif(**POSIX)
def test_an_environment_linked_to_another_projects_leaves_that_one_alone(deployed, wheels, capsys, tmp_path):
    repo, _ = deployed
    other = make_environment(tmp_path / "another-project" / ".venv", wheels, stale=False)
    environment = make_environment(repo / ".venv", wheels, stale=False)
    (environment / "lib" / PYTHON).rename(tmp_path / "taken")
    (environment / "lib" / PYTHON).symlink_to(other / "lib" / PYTHON, target_is_directory=True)
    decoy = environment / "lib" / "python0.0" / "site-packages" / "poolhouse-0.1.dist-info"
    decoy.mkdir(parents=True)
    (decoy / "METADATA").write_text("Metadata-Version: 2.1\nName: poolhouse\nVersion: 0.1\n")
    held, mine = everything(other), everything(environment)
    assert runtime_cli.main(["ensure", "--no-update"]) == 0, capsys.readouterr().err
    assert everything(other) == held and everything(environment) == mine and not ran(repo)


@pytest.mark.parametrize("moved", [False, True], ids=["current", "building"])
def test_an_agent_the_gate_holds_back_replaces_nothing_in_the_background_or_the_foreground(deployed, wheels, monkeypatch, capsys, moved):
    repo, _ = deployed
    environment = make_environment(repo / ".venv", wheels)
    if moved:
        commit(repo, "b")
    started = []
    monkeypatch.setattr(runtime_cli, "_start_background", started.append)
    monkeypatch.setattr(runtime_cli, "_with_node", lambda outcome, *given: outcome)   # this world has no node to move
    real = runtime_deploy.ensure
    monkeypatch.setattr(runtime_deploy, "ensure", lambda plan, **kw: real(plan, builder=builder(), **kw))
    monkeypatch.setattr(runtime_trust, "ignore_redirects", lambda: [])
    monkeypatch.delenv("POOLHOUSE_AUTHORITY_FLOOR", raising=False)
    authority.set_state(["runtime.deploy"], authority.PERSON, by="lead")
    monkeypatch.setenv("CLAUDECODE", "1")
    assert runtime_cli.main(["ensure", "--background"]) == 0, capsys.readouterr().err
    said = capsys.readouterr()
    assert holds_its_copy(environment), said.out + said.err
    assert "was left" in said.err and "runtime.deploy" in said.err, said.err
    assert len(started) == moved
    monkeypatch.delenv("CLAUDECODE")
    for words in started:   # the detached build carries no agent: it must not repair for the agent that started it
        assert runtime_cli.main(words) == 0, capsys.readouterr()
        assert holds_its_copy(environment)
    monkeypatch.setenv("CLAUDECODE", "1")
    assert runtime_cli.main(["ensure", "--no-update"]) == 0, capsys.readouterr().err
    assert holds_its_copy(environment)
    authority_kit.delegated(["runtime.deploy"])
    assert runtime_cli.main(["ensure", "--background"]) == 0, capsys.readouterr().err
    assert imported(environment) == current(repo) and not ran(repo)


@pytest.mark.skipif(**POSIX)
def test_a_failed_repair_is_reported_and_does_not_change_the_result(deployed, wheels, capsys):
    repo, _ = deployed
    environment = make_environment(repo / ".venv", wheels)
    site_of(environment).chmod(0o500)
    try:
        assert runtime_cli.main(["ensure", "--no-update"]) == 0, capsys.readouterr().err
    finally:
        site_of(environment).chmod(0o755)
    assert "was not replaced" in capsys.readouterr().err
    assert holds_its_copy(environment)
