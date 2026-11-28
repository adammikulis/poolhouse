"""A source checkout's own environments (``.venv``, ``venv``) never keep a copy of Poolhouse: `poolhouse runtime ensure` replaces one
with an editable install of that checkout.

Everything is real and temporary: the checkout, the virtual environments, the wheels and the installer. The checkout and the other
distributions are small stand-ins with a build backend of their own that needs nothing from an index, so nothing is downloaded.
"""

from __future__ import annotations

import json
import os
import subprocess
import venv
import zipfile
from pathlib import Path

import authority_kit
import pytest
from test_runtime_deploy import agent, builder, commit, git, plan_for, world  # noqa: F401

from poolhouse import (
    authority,
    provision,
    runtime_checkout_env,
    runtime_cli,
    runtime_deploy,
    runtime_store,
    runtime_trust,
)
from poolhouse.net import uvinstall

pytestmark = pytest.mark.slow
pytest_plugins = ["node_kit"]

PYPROJECT = '[build-system]\nrequires = []\nbuild-backend = "backend"\nbackend-path = ["."]\n'
BACKEND = '''"""A build backend for the editable install of this stand-in checkout: no requirement, one path file."""
import zipfile
from pathlib import Path


def build_editable(wheel_directory, config_settings=None, metadata_directory=None):
    name = "poolhouse-9.0-py3-none-any.whl"
    files = {
        "_poolhouse.pth": str(Path(__file__).resolve().parent / "src") + "\\n",
        "poolhouse-9.0.dist-info/METADATA": "Metadata-Version: 2.1\\nName: poolhouse\\nVersion: 9.0\\n"
                                            "Requires-Dist: no-such-distribution-anywhere\\n",
        "poolhouse-9.0.dist-info/WHEEL": "Wheel-Version: 1.0\\nGenerator: t\\nRoot-Is-Purelib: true\\nTag: py3-none-any\\n",
    }
    record = "".join(f"{each},,\\n" for each in [*files, "poolhouse-9.0.dist-info/RECORD"])
    with zipfile.ZipFile(Path(wheel_directory) / name, "w") as archive:
        for path, text in {**files, "poolhouse-9.0.dist-info/RECORD": record}.items():
            archive.writestr(path, text)
    return name
'''
BROKEN = 'def build_editable(*given, **named):\n    raise RuntimeError("the stand-in backend cannot build this")\n'


def stand_in_wheel(folder: Path, name: str, version: str) -> Path:
    """A wheel of one package ``name`` whose module says it is a copy."""
    path = folder / f"{name}-{version}-py3-none-any.whl"
    info = f"{name}-{version}.dist-info"
    files = {f"{name}/__init__.py": "COPY = True\n",
             f"{info}/METADATA": f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n",
             f"{info}/WHEEL": "Wheel-Version: 1.0\nGenerator: t\nRoot-Is-Purelib: true\nTag: py3-none-any\n"}
    record = "".join(f"{each},,\n" for each in [*files, f"{info}/RECORD"])
    with zipfile.ZipFile(path, "w") as archive:
        for each, text in {**files, f"{info}/RECORD": record}.items():
            archive.writestr(each, text)
    return path


def python_of(environment: Path) -> Path:
    return environment / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def make_environment(where: Path, wheels: Path, *, stale: bool = True) -> Path:
    """A real virtual environment holding another distribution and, ``stale``, a wheel of Poolhouse."""
    venv.create(where, with_pip=True, symlinks=os.name != "nt")
    held = [stand_in_wheel(wheels, "bystander", "1.0"), *([stand_in_wheel(wheels, "poolhouse", "0.1")] if stale else [])]
    subprocess.run([str(python_of(where)), "-I", "-m", "pip", "install", "--no-index", "--no-deps", *map(str, held)],
                   check=True, capture_output=True, timeout=120)
    return where


def imported(environment: Path) -> Path:
    """The file the environment's own interpreter imports as ``poolhouse``."""
    done = subprocess.run([str(python_of(environment)), "-I", "-B", "-c", "import poolhouse;print(poolhouse.__file__)"],
                          check=True, capture_output=True, text=True, timeout=60)
    return Path(done.stdout.strip()).resolve()


def distributions(environment: Path) -> list[str]:
    return sorted(path.name for path in environment.rglob("*.dist-info"))


def untouched(environment: Path) -> dict[str, tuple[bytes, int]]:
    """The bytes and change time of every file of the distributions that are not Poolhouse."""
    return {str(path): (path.read_bytes(), path.stat().st_mtime_ns)
            for path in environment.rglob("*") if path.is_file() and "bystander" in str(path.relative_to(environment))}


def make_checkout(repo: Path, backend: str = BACKEND) -> Path:
    (repo / "src" / "poolhouse").mkdir(parents=True, exist_ok=True)
    (repo / "src" / "poolhouse" / "__init__.py").write_text("")
    (repo / "pyproject.toml").write_text(PYPROJECT)
    (repo / "backend.py").write_text(backend)
    return repo


@pytest.fixture
def wheels(tmp_path):
    folder = tmp_path / "wheels"
    folder.mkdir()
    return folder


@pytest.fixture(params=["uv", "pip"])
def installer(request, monkeypatch):
    """Both installers a repair uses, uv when this device has it and pip when it does not; the one under test is the one that ran."""
    monkeypatch.delenv(provision.SWITCH, raising=False)
    monkeypatch.setenv("PIP_NO_INDEX", "1")
    if request.param == "pip":
        monkeypatch.setattr(uvinstall, "program", lambda path=None: None)
    else:
        found = uvinstall.program()
        if found is None or subprocess.run([found, "--version"], capture_output=True, timeout=30).returncode:
            pytest.skip("uv is not runnable on this device")
        monkeypatch.delenv("PIP_NO_INDEX")  # a redirect in the environment sends the install to pip
    ran, real = [], uvinstall.install

    def seen(*given, **named):
        ran.append(real(*given, **named))
        return ran[-1]

    monkeypatch.setattr(uvinstall, "install", seen)
    yield request.param
    assert all((done is None) == (request.param == "pip") for done in ran), ran


@pytest.mark.parametrize("name", [".venv", "venv"])
def test_a_stale_copy_is_replaced_by_an_editable_install_and_nothing_else_is_touched(tmp_path, wheels, installer, name):
    checkout = make_checkout(tmp_path / "checkout")
    environment = make_environment(checkout / name, wheels)
    assert imported(environment).is_relative_to(environment.resolve()), "the copy is what the environment imports before"
    before, listed = untouched(environment), distributions(environment)
    [done] = runtime_checkout_env.repair(checkout)
    assert done.ok, done.line
    assert str(environment) in done.line and "editable install" in done.line and "0.1" in done.line and "\n" not in done.line
    assert imported(environment) == (checkout / "src" / "poolhouse" / "__init__.py").resolve()
    [info] = environment.rglob("poolhouse-*.dist-info")
    assert json.loads((info / "direct_url.json").read_text())["dir_info"] == {"editable": True}
    assert untouched(environment) == before
    assert distributions(environment) == sorted({*listed, "poolhouse-9.0.dist-info"} - {"poolhouse-0.1.dist-info"}), \
        "no dependency of the checkout was resolved or installed"
    assert runtime_checkout_env.repair(checkout) == [], "a repaired environment needs nothing"


def test_with_nothing_to_do_nothing_is_run_or_written(tmp_path, wheels, monkeypatch):
    checkout = make_checkout(tmp_path / "checkout")
    monkeypatch.setattr(provision, "editable", lambda *given: pytest.fail("installed with nothing to repair"))
    assert runtime_checkout_env.repair(checkout) == []
    environment = make_environment(checkout / ".venv", wheels, stale=False)
    held = sorted(str(path) for path in environment.rglob("*"))
    monkeypatch.setattr(subprocess, "Popen", lambda *given, **named: pytest.fail("started a process with nothing to repair"))
    assert runtime_checkout_env.repair(checkout) == []
    assert sorted(str(path) for path in environment.rglob("*")) == held


def test_only_the_checkouts_own_environments_are_looked_at(tmp_path, wheels, monkeypatch):
    checkout = make_checkout(tmp_path / "checkout")
    other = make_environment(tmp_path / "another-project" / ".venv", wheels)
    managed = make_environment(checkout / "env", wheels)
    (checkout / ".venv").symlink_to(other, target_is_directory=True)
    plain = checkout / "venv" / "lib" / "python3.13" / "site-packages" / "poolhouse-0.1.dist-info"
    plain.mkdir(parents=True)  # no pyvenv.cfg: not a virtual environment
    (plain / "METADATA").write_text("Metadata-Version: 2.1\nName: poolhouse\nVersion: 0.1\n")
    monkeypatch.setattr(provision, "editable", lambda *given: pytest.fail(f"installed into {given[0]}"))
    assert runtime_checkout_env.repair(checkout) == []
    assert all(imported(each).is_relative_to(each.resolve()) for each in (other, managed))


def test_a_repair_that_fails_says_why_and_keeps_the_environment(tmp_path, wheels, installer):
    checkout = make_checkout(tmp_path / "checkout", BROKEN)
    environment = make_environment(checkout / ".venv", wheels)
    [done] = runtime_checkout_env.repair(checkout)
    assert not done.ok and "was not replaced" in done.line and "cannot build this" in done.line and "\n" not in done.line, done.line
    assert imported(environment).is_relative_to(environment.resolve())


def test_an_environment_with_no_interpreter_is_reported(tmp_path, wheels, installer):
    checkout = make_checkout(tmp_path / "checkout")
    environment = make_environment(checkout / ".venv", wheels)
    python_of(environment).unlink()
    [done] = runtime_checkout_env.repair(checkout)
    assert not done.ok and "was not replaced" in done.line, done.line


@pytest.fixture
def deployed(world, wheels, monkeypatch):  # noqa: F811
    """The deploy world with its runtime already current and a stale copy of Poolhouse in the recorded checkout's ``.venv``."""
    repo, launchers, _ = world
    make_checkout(repo)
    git(repo, "add", "pyproject.toml", "backend.py")
    head = commit(repo, "a")
    assert runtime_deploy.ensure(plan_for(repo, launchers), builder=builder()).action == "switched"
    monkeypatch.delenv(provision.SWITCH, raising=False)
    return repo, make_environment(repo / ".venv", wheels), head


def test_ensure_repairs_the_checkouts_environment_when_the_runtime_is_already_current(deployed, capsys):
    repo, environment, head = deployed
    assert runtime_cli.main(["ensure", "--no-update"]) == 0, capsys.readouterr().err
    said = capsys.readouterr().out
    assert f"current {head[:7]}" in said
    [line] = [line for line in said.splitlines() if "editable install" in line]
    assert str(environment.resolve()) in line
    assert imported(environment) == (repo / "src" / "poolhouse" / "__init__.py").resolve()
    assert runtime_cli.main(["ensure", "--no-update"]) == 0
    again = capsys.readouterr()
    assert "editable" not in again.out + again.err and "stale copy" not in again.out + again.err


def test_a_background_ensure_repairs_it_too(deployed, capsys):
    repo, environment, _ = deployed
    assert runtime_cli.main(["ensure", "--background"]) == 0, capsys.readouterr().err
    assert "editable install" in capsys.readouterr().out
    assert imported(environment) == (repo / "src" / "poolhouse" / "__init__.py").resolve()


def test_a_failed_repair_is_reported_and_does_not_fail_the_runtime_update(deployed, capsys):
    repo, environment, _ = deployed
    (repo / "backend.py").write_text(BROKEN)
    head = commit(repo, "b")
    with pytest.MonkeyPatch.context() as patch:
        real = runtime_deploy.ensure
        patch.setattr(runtime_deploy, "ensure", lambda plan, **kw: real(plan, builder=builder(), **kw))
        assert runtime_cli.main(["ensure", "--no-update"]) == 0, capsys.readouterr().err
    assert runtime_store.selection()["commit"] == head, "the runtime moved"
    said = capsys.readouterr()
    assert "was not replaced" in said.err and "cannot build this" in said.err, said.err
    assert imported(environment).is_relative_to(environment.resolve())


def test_an_agent_repairs_only_while_it_may_deploy(deployed, monkeypatch, capsys):
    repo, environment, _ = deployed
    monkeypatch.setenv("CLAUDECODE", "1")
    monkeypatch.delenv("POOLHOUSE_AUTHORITY_FLOOR", raising=False)
    monkeypatch.setattr(runtime_trust, "ignore_redirects", lambda: [])
    authority.set_state(["runtime.deploy"], authority.PERSON, by="lead")
    assert runtime_cli.main(["ensure", "--no-update"]) == 1
    assert "refused to an agent" in capsys.readouterr().err
    assert imported(environment).is_relative_to(environment.resolve())
    authority_kit.delegate(["runtime.deploy"])
    assert runtime_cli.main(["ensure", "--no-update"]) == 0, capsys.readouterr().err
    assert imported(environment) == (repo / "src" / "poolhouse" / "__init__.py").resolve()
