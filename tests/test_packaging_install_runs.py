"""Running `install.sh --headless`, end to end, on this machine.

Everything else about the installers is read rather than run. This one executes the
script against a scratch prefix with a locally built wheel, so the path a first-time
user takes is one this suite has actually walked: a virtualenv appears, the console
scripts are linked, and every step after the install exits without a traceback.

`POOLHOUSE_OFFLINE_ZIP` keeps it off the network. `POOLHOUSE_MODELS=none` keeps it off
the disk. No terminal means `join_fleet` asks for nothing. `POOLHOUSE_OFFLINE_WHEELS`
points the extras at wheels on the disk; the ones built here stand in for the real
distributions, which are tens of megabytes and on the network.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tomllib
import zipfile
from pathlib import Path

import pytest
from packaging.requirements import Requirement
from packaging.utils import parse_wheel_filename
from packaging.version import Version
from wheel_support import fresh_wheel

from poolhouse.fleet.launch import already_running
from poolhouse.installed import STANDARD, extras

REPO = Path(__file__).resolve().parent.parent
SH = REPO / "packaging" / "install.sh"
SCRIPTS = ("poolhouse", "poolhouse-traind", "poolhouse-mcp", "poolhouse-workspace")

pytestmark = pytest.mark.slow

# Parses install.ps1 and reads its syntax tree: every switch the header documents is in the
# param block, something assigns each of the four modes, and every step after the install is
# called rather than only defined.
READS_THE_PS1 = r"""
$errors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile(
    $env:POOLHOUSE_PS1, [ref]$null, [ref]$errors)
if ($errors) { $errors | ForEach-Object { $_.Message }; exit 1 }
$switches = @($ast.ParamBlock.Parameters | ForEach-Object { $_.Name.VariablePath.UserPath })
foreach ($want in 'Headless', 'Dev', 'System', 'Uninstall') {
    if ($switches -notcontains $want) { "no -$want switch"; exit 1 }
}
$modes = @($ast.FindAll({
    param($node)
    $node -is [System.Management.Automation.Language.AssignmentStatementAst] -and
    $node.Left.Extent.Text -eq '$mode'
}, $true) | ForEach-Object { $_.Right.Extent.Text.Trim('"') })
foreach ($want in 'app', 'headless', 'dev', 'system') {
    if ($modes -notcontains $want) { "nothing sets the $want mode"; exit 1 }
}
$calls = @($ast.FindAll({
    param($node)
    $node -is [System.Management.Automation.Language.CommandAst]
}, $true) | ForEach-Object { $_.GetCommandName() })
foreach ($want in 'Show-Sizing', 'Build-Llama', 'Fetch-Models', 'Join-Fleet',
                  'Show-WhatCameWithIt', 'Check-Over', 'Last-Screen', 'Install-Offline') {
    if ($calls -notcontains $want) { "nothing calls $want"; exit 1 }
}
"""


def wheel() -> Path:
    """The wheel in dist/, built first unless it was built from the current sources."""
    return fresh_wheel(REPO)


def run_installer(root: Path, *args: str, **extra: str) -> subprocess.CompletedProcess[str]:
    home = root / "home"
    home.mkdir(parents=True, exist_ok=True)
    python_bin = root / "python-bin"
    python_bin.mkdir(exist_ok=True)
    interpreter = python_bin / "python3.13"
    if not interpreter.exists():
        interpreter.symlink_to(Path(sys.executable).resolve(strict=True))
    env = {
        "PATH": str(python_bin) + os.pathsep + os.environ.get("PATH", os.defpath),
        "HOME": str(home),
        "POOLHOUSE_PREFIX": str(root / "prefix"),
        "POOLHOUSE_DEST": str(root / "bin"),
        "POOLHOUSE_MODELS": "none",
        "POOLHOUSE_OFFLINE_ZIP": str(wheel()),
        **extra,
    }
    for keep in ("PYENV_ROOT", "PYENV_VERSION", "SSL_CERT_FILE", "TMPDIR"):
        if keep in os.environ:
            env[keep] = os.environ[keep]
    return subprocess.run(["sh", str(SH), *args], stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, text=True,
                          timeout=900, stdin=subprocess.DEVNULL, env=env, cwd=root)


@pytest.mark.skipif(sys.platform == "win32", reason="install.sh uses POSIX executable discovery")
def test_installer_fixture_uses_the_test_interpreter_with_an_unusable_host_shim(tmp_path, monkeypatch):
    inherited = tmp_path / "inherited-bin"
    inherited.mkdir()
    shim = inherited / "python3.13"
    shim.write_text("#!/bin/sh\nprintf 'unusable host shim\\n'\nexit 19\n")
    shim.chmod(0o755)
    probe = tmp_path / "interpreter-probe.sh"
    probe.write_text("#!/bin/sh\nexec python3.13 -I -S -c 'import pathlib,sys; print(pathlib.Path(sys.executable).resolve())'\n")
    monkeypatch.setenv("PATH", str(inherited) + os.pathsep + os.defpath)
    monkeypatch.setattr(sys.modules[__name__], "SH", probe)
    monkeypatch.setattr(sys.modules[__name__], "wheel", lambda: tmp_path / "unused.whl")
    done = run_installer(tmp_path / "install", "--headless")
    assert done.returncode == 0, done.stdout
    assert Path(done.stdout.strip()) == Path(sys.executable).resolve()
    assert "unusable host shim" not in done.stdout


@pytest.mark.skipif(sys.platform == "win32", reason="install.ps1 is the Windows installer")
@pytest.mark.real_port   # one health read of the app's port: the installer's last screen differs where the app already runs
def test_the_headless_installer_leaves_a_machine_that_works(tmp_path):
    done = run_installer(tmp_path, "--headless")
    assert done.returncode == 0, f"install.sh --headless exited {done.returncode}\n{done.stdout}"

    venv = tmp_path / "prefix" / "venv"
    assert (venv / "bin" / "python").is_file(), "no virtualenv where POOLHOUSE_PREFIX said"
    linked = {name for name in SCRIPTS if (tmp_path / "bin" / name).exists()}
    assert linked == set(SCRIPTS), f"not linked into POOLHOUSE_DEST: {sorted(set(SCRIPTS) - linked)}"
    declared = set(tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))["project"]["scripts"])
    assert {path.name for path in (tmp_path / "bin").iterdir()} >= declared, "a console script of pyproject.toml was not linked"

    # Every step after the install runs under `|| true`, so a crash is printed to
    # stderr rather than returned; the run merges it into stdout for that reason.
    assert "Traceback (most recent call last)" not in done.stdout, done.stdout
    assert "ModuleNotFoundError" not in done.stdout, done.stdout
    for step in ("== headless", "== what this machine can do", "== models",
                 "== checking it over", "== done"):
        assert step in done.stdout, f"{step} never ran:\n{done.stdout}"

    assert "is not a git repository" not in done.stdout, done.stdout
    page = "open        http://127.0.0.1:8770/ui/"
    if already_running(8770) is None:
        assert page not in done.stdout, done.stdout
        assert "starts it and opens http://127.0.0.1:8770/ui/" in done.stdout, done.stdout
    else:
        assert page in done.stdout, done.stdout


@pytest.mark.skipif(sys.platform == "win32", reason="install.ps1 is the Windows installer")
def test_the_installed_machine_says_which_version_it_runs(tmp_path):
    done = run_installer(tmp_path, "--headless")
    assert done.returncode == 0, done.stdout
    python = tmp_path / "prefix" / "venv" / "bin" / "python"
    said = subprocess.run(
        [str(python), "-c",
         "from poolhouse.fleet import updates; print(updates.state()['version'])"],
        capture_output=True, text=True, timeout=120)
    assert said.stdout.strip(), "an installed machine reports no version at all"
    assert Version(said.stdout.strip()) == parse_wheel_filename(wheel().name)[1]


@pytest.mark.skipif(sys.platform == "win32", reason="install.ps1 is the Windows installer")
def test_uninstall_takes_the_venv_away(tmp_path):
    assert run_installer(tmp_path, "--headless").returncode == 0
    venv = tmp_path / "prefix" / "venv"
    assert venv.is_dir()
    gone = run_installer(tmp_path, "--headless", "--uninstall")
    assert gone.returncode == 0, gone.stdout
    assert not venv.exists(), f"the venv survived --uninstall\n{gone.stdout}"


# Pulls the offline install out of install.ps1 by name and runs it against a real pip: the
# wheelhouse it picks, the file:// URL it builds, and the extras that land in the venv.
DRIVES_THE_PS1 = r"""
$ErrorActionPreference = "Stop"
$ast = [System.Management.Automation.Language.Parser]::ParseFile(
    $env:POOLHOUSE_PS1, [ref]$null, [ref]$null)
$all = $ast.FindAll({ param($node)
    $node -is [System.Management.Automation.Language.FunctionDefinitionAst] }, $true)
foreach ($want in 'Find-Wheelhouse', 'Local-Uri', 'Install-Offline') {
    $fn = @($all | Where-Object { $_.Name -eq $want })
    if (-not $fn) { "install.ps1 has no $want"; exit 1 }
    Invoke-Expression $fn[0].Extent.Text
}
$extras = $env:POOLHOUSE_EXTRAS
$offZip = $env:POOLHOUSE_OFFLINE_ZIP
$offWhl = $env:POOLHOUSE_OFFLINE_WHEELS
"windows uri: " + (Local-Uri "C:\dir\pkg.whl")
"wheelhouse: " + (Find-Wheelhouse $offZip)
Install-Offline $env:POOLHOUSE_PIP
"""


@pytest.mark.skipif(not shutil.which("pwsh"), reason="pwsh is not on this machine")
def test_the_windows_installer_takes_its_extras_from_the_wheels_on_the_disk(tmp_path):
    """The Windows offline path installed poolhouse alone, where the online one installs
    every extra. pwsh runs the functions that changed that; the venv and pip are this
    machine's, and the paths are checked in the Windows shape the machine cannot run."""
    venv = tmp_path / "venv"
    subprocess.run([sys.executable, "-m", "venv", str(venv)], check=True, timeout=300)
    pip = venv / ("Scripts/pip.exe" if sys.platform == "win32" else "bin/pip")
    done = subprocess.run(
        ["pwsh", "-NoProfile", "-Command", DRIVES_THE_PS1],
        capture_output=True, text=True, timeout=900,
        env={**os.environ,
             "POOLHOUSE_PS1": str(REPO / "packaging" / "install.ps1"),
             "POOLHOUSE_PIP": str(pip),
             "POOLHOUSE_EXTRAS": extras(),
             "POOLHOUSE_OFFLINE_ZIP": str(wheel()),
             "POOLHOUSE_OFFLINE_WHEELS": str(wheelhouse(tmp_path / "wheels"))})
    assert done.returncode == 0, done.stdout + done.stderr
    assert "windows uri: file:///C:/dir/pkg.whl" in done.stdout, done.stdout
    assert "extras from the wheels in" in done.stdout, done.stdout
    python = venv / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
    for one in STANDARD:
        got = subprocess.run([str(python), "-c", f"import {one.module}"],
                             capture_output=True, text=True, timeout=120)
        assert got.returncode == 0, f"{one.extra} did not install: {got.stderr}"
    said = subprocess.run([str(python), "-m", "poolhouse.installed"],
                          capture_output=True, text=True, timeout=120)
    assert said.returncode == 0, said.stdout + said.stderr


@pytest.mark.skipif(not shutil.which("pwsh"), reason="pwsh is not on this machine")
def test_the_windows_installer_falls_back_to_poolhouse_alone_without_the_wheels(tmp_path):
    """A wheelhouse missing one distribution used to be the whole install failing. It
    installs poolhouse and says which parts it did not get."""
    venv = tmp_path / "venv"
    subprocess.run([sys.executable, "-m", "venv", str(venv)], check=True, timeout=300)
    pip = venv / ("Scripts/pip.exe" if sys.platform == "win32" else "bin/pip")
    half = tmp_path / "wheels"
    stand_in_wheel(half, "numpy", "1.26.0", "numpy")
    done = subprocess.run(
        ["pwsh", "-NoProfile", "-Command", DRIVES_THE_PS1],
        capture_output=True, text=True, timeout=900,
        env={**os.environ,
             "POOLHOUSE_PS1": str(REPO / "packaging" / "install.ps1"),
             "POOLHOUSE_PIP": str(pip),
             "POOLHOUSE_EXTRAS": extras(),
             "POOLHOUSE_OFFLINE_ZIP": str(wheel()),
             "POOLHOUSE_OFFLINE_WHEELS": str(half)})
    assert done.returncode == 0, done.stdout + done.stderr
    assert "does not hold every wheel" in done.stdout, done.stdout
    python = venv / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
    said = subprocess.run([str(python), "-m", "poolhouse.installed"],
                          capture_output=True, text=True, timeout=120)
    assert said.returncode == 1, "a fallback install reports nothing missing"
    for one in optional_capabilities():
        assert f"{one.name}: not installed" in said.stdout, said.stdout


@pytest.mark.skipif(not shutil.which("pwsh"), reason="pwsh is not on this machine")
def test_the_windows_installer_parses_and_offers_every_mode_and_step():
    done = subprocess.run(["pwsh", "-NoProfile", "-Command", READS_THE_PS1],
                          capture_output=True, text=True, timeout=120,
                          env={**os.environ,
                               "POOLHOUSE_PS1": str(REPO / "packaging" / "install.ps1")})
    assert done.returncode == 0, done.stdout + done.stderr


# Runs Open-Firewall by name as an administrator would, with no rule yet, and shows each command it hands to cmd.
OPENS_THE_FIREWALL = r"""
$ErrorActionPreference = "Stop"
$ast = [System.Management.Automation.Language.Parser]::ParseFile($env:POOLHOUSE_PS1, [ref]$null, [ref]$null)
$open = $ast.Find({ param($node)
    $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq 'Open-Firewall' }, $true)
Invoke-Expression $open.Extent.Text
function Test-Admin { $true }
function Get-NetFirewallRule { }
function cmd { "ran: " + $args[1] }
Open-Firewall
"""


@pytest.mark.skipif(not shutil.which("pwsh"), reason="pwsh is not on this machine")
def test_the_windows_installer_adds_each_firewall_rule_with_its_own_command():
    done = subprocess.run(["pwsh", "-NoProfile", "-Command", OPENS_THE_FIREWALL], capture_output=True, text=True,
                          timeout=120, env={**os.environ, "POOLHOUSE_PS1": str(REPO / "packaging" / "install.ps1")})
    assert done.returncode == 0, done.stdout + done.stderr
    ran = [line for line in done.stdout.splitlines() if line.startswith("ran: ")]
    assert [line.count("netsh advfirewall firewall add rule") for line in ran] == [1, 1, 1], done.stdout
    assert [line.split("localport=")[1] for line in ran] == ["8770", "7447", "7448"]


# The installer's closing step for a developer install, with a python that shows what it is handed.
ENDS_THE_INSTALL = r"""
$ErrorActionPreference = "Stop"
$ast = [System.Management.Automation.Language.Parser]::ParseFile($env:POOLHOUSE_PS1, [ref]$null, [ref]$null)
$last = $ast.Find({ param($node)
    $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq 'Last-Screen' }, $true)
Invoke-Expression $last.Extent.Text
function Step($what) { }
function Join-Path($folder, $name) { "Show-Arguments" }
function Test-Path($path) { $true }
function Show-Arguments { "args: " + ($args -join "|") }
$script:track = "0.3dev"
Last-Screen
"""


@pytest.mark.skipif(not shutil.which("pwsh"), reason="pwsh is not on this machine")
def test_the_windows_installer_ends_a_developer_install_without_a_branch_to_track():
    done = subprocess.run(["pwsh", "-NoProfile", "-Command", ENDS_THE_INSTALL], capture_output=True, text=True, timeout=120,
                          env={**os.environ, "POOLHOUSE_PS1": str(REPO / "packaging" / "install.ps1"), "COMPUTERNAME": "here",
                               "POOLHOUSE_NAME": ""})
    assert done.returncode == 0, done.stdout + done.stderr
    assert "args: -m|poolhouse.fleet.autostart|done|--name|here\n" in done.stdout, done.stdout


def stand_in_wheel(into: Path, name: str, version: str, module: str) -> Path:
    """A wheel holding one empty module, named so pip reads it as ``name==version``."""
    dist = name.replace("-", "_")
    info = f"{dist}-{version}.dist-info"
    files = {
        f"{module}.py": f"__version__ = {version!r}\n",
        f"{info}/METADATA": f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n",
        f"{info}/WHEEL": ("Wheel-Version: 1.0\nGenerator: tests\n"
                          "Root-Is-Purelib: true\nTag: py3-none-any\n"),
    }
    into.mkdir(parents=True, exist_ok=True)
    path = into / f"{dist}-{version}-py3-none-any.whl"
    with zipfile.ZipFile(path, "w") as whl:
        for at, body in files.items():
            whl.writestr(at, body)
        whl.writestr(f"{info}/RECORD",
                     "".join(f"{at},,\n" for at in [*files, f"{info}/RECORD"]))
    return path


def wheel_of_installed(into: Path, name: str) -> Path:
    """A wheel built out of the copy of ``name`` this interpreter already holds."""
    import importlib.util
    from importlib.metadata import version as installed_version

    where = Path(importlib.util.find_spec(name).origin).parent
    version = installed_version(name)
    info = f"{name}-{version}.dist-info"
    into.mkdir(parents=True, exist_ok=True)
    path = into / f"{name}-{version}-py3-none-any.whl"
    written = []
    with zipfile.ZipFile(path, "w") as whl:
        for one in sorted(where.rglob("*.py")):
            at = f"{name}/{one.relative_to(where).as_posix()}"
            whl.writestr(at, one.read_text(encoding="utf-8"))
            written.append(at)
        for at, body in (
                (f"{info}/METADATA",
                 f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n"),
                (f"{info}/WHEEL", "Wheel-Version: 1.0\nGenerator: tests\n"
                                  "Root-Is-Purelib: true\nTag: py3-none-any\n")):
            whl.writestr(at, body)
            written.append(at)
        whl.writestr(f"{info}/RECORD",
                     "".join(f"{at},,\n" for at in [*written, f"{info}/RECORD"]))
    return path


def wheelhouse(into: Path) -> Path:
    """A directory holding a wheel for every distribution a full install asks pip for, the library's own
    requirements and every extra's, each at the lowest version its pin allows.

    Read from the built wheel, not listed here: a list kept by hand went stale each time a pin moved, and
    `--no-index` then resolved nothing and the install quietly fell back to poolhouse alone.
    """
    lowest: dict[str, Version | None] = {}
    for requirement in full_install_requirements(wheel()):
        floors = [Version(each.version) for each in requirement.specifier if each.operator in (">=", "==", "~=")]
        name = requirement.name.lower().replace("_", "-")
        lowest[name] = max([*floors, *filter(None, [lowest.get(name)])], default=None)
    for name, version in lowest.items():
        if name != "packaging":   # a requirement with no floor takes any version
            stand_in_wheel(into, name, str(version or "1.0"), MODULES.get(name, name.replace("-", "_")))
    wheel_of_installed(into, "packaging")   # real: `poolhouse.installed` reads the pins with it
    return into


# the distributions whose import is not their own name
MODULES = {"openai-agents": "agents", "py-machineid": "machineid", "pyjwt": "jwt"}


def requirements_of(built: Path) -> list[Requirement]:
    """Every requirement the built wheel declares."""
    with zipfile.ZipFile(built) as whl:
        meta = next(n for n in whl.namelist() if n.endswith(".dist-info/METADATA"))
        text = whl.read(meta).decode("utf-8")
    return [Requirement(line.split(":", 1)[1].strip())
            for line in text.splitlines() if line.startswith("Requires-Dist:")]


def core_requirements(built: Path) -> list[Requirement]:
    """The requirements the built wheel has no extra for."""
    return [r for r in requirements_of(built) if r.marker is None]


def full_install_requirements(built: Path) -> list[Requirement]:
    """What pip is asked for by a full install on this machine: the core and every extra of `STANDARD`."""
    asked = ["", *(one.extra for one in STANDARD)]
    return [r for r in requirements_of(built) if r.marker is None or any(r.marker.evaluate({"extra": e}) for e in asked)]


def optional_capabilities():
    core = {requirement.name.lower().replace('_', '-') for requirement in core_requirements(wheel())}
    return [capability for capability in STANDARD if capability.module.lower().replace('_', '-') not in core]


@pytest.mark.skipif(sys.platform == "win32", reason="install.ps1 is the Windows installer")
def test_an_offline_install_says_which_parts_it_did_not_get(tmp_path):
    """No wheels on the disk means no store, no downloads and no graph maths. A machine
    that is quietly missing half of what the online one has is worse than one that says
    so, because nothing it does later names the reason."""
    done = run_installer(tmp_path, "--headless")
    assert done.returncode == 0, done.stdout
    assert "== what came with it" in done.stdout, done.stdout
    for one in optional_capabilities():
        assert f"{one.name}: not installed" in done.stdout, done.stdout
    said = done.stdout.split("== what came with it")[1]
    assert "it is installed the first time it is needed" in said or "it cannot be installed here" in said, said
    assert "pip install 'poolhouse[" not in said, said
    assert "POOLHOUSE_OFFLINE_WHEELS" in done.stdout, done.stdout


@pytest.mark.skipif(sys.platform == "win32", reason="install.ps1 is the Windows installer")
def test_an_offline_install_takes_its_extras_from_the_wheels_beside_it(tmp_path):
    """With them it is the machine the online path produces: every extra installed, from
    the disk, with no index consulted."""
    done = run_installer(tmp_path, "--headless",
                         POOLHOUSE_OFFLINE_WHEELS=str(wheelhouse(tmp_path / "wheels")))
    assert done.returncode == 0, done.stdout
    assert "every part of a full install is here" in done.stdout, done.stdout
    python = tmp_path / "prefix" / "venv" / "bin" / "python"
    for one in STANDARD:
        got = subprocess.run([str(python), "-c", f"import {one.module}"],
                             capture_output=True, text=True, timeout=120)
        assert got.returncode == 0, f"{one.extra} did not install: {got.stderr}"


# The installer's app mode from an offline zip, with the setup it starts recorded in place of running it.
INSTALLS_THE_APP = r"""
$ErrorActionPreference = "Stop"
$ast = [System.Management.Automation.Language.Parser]::ParseFile($env:POOLHOUSE_PS1, [ref]$null, [ref]$null)
$app = $ast.Find({ param($node)
    $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq 'Install-App' }, $true)
Invoke-Expression $app.Extent.Text
function Step($what) { }
function Show-PathHint($dir) { "hint: $dir" }
function Open-Firewall { }
function Start-Process($FilePath, $ArgumentList, [switch]$Wait, [switch]$PassThru) {
    Write-Host ("ran: " + (Split-Path -Leaf $FilePath) + " " + ($ArgumentList -join " "))
    return [pscustomobject]@{ ExitCode = [int]$env:POOLHOUSE_SETUP_EXIT }
}
$offZip = $env:POOLHOUSE_OFFLINE_ZIP
Install-App
"""


@pytest.mark.skipif(not shutil.which("pwsh"), reason="pwsh is not on this machine")
@pytest.mark.parametrize("named, exit_code", [("", 0), ("chosen", 0), ("", 2)], ids=["default", "named", "setup fails"])
def test_the_windows_app_install_runs_the_installer_and_copies_nothing_beside_it(tmp_path, named, exit_code):
    """The installer carries the daemon and the `poolhouse` command, so the script runs it and adds no second daemon."""
    archive = tmp_path / "release.zip"
    with zipfile.ZipFile(archive, "w") as zipped:
        zipped.writestr("Poolhouse_1.0.0_x64-setup.exe", "stands for the installer")
        zipped.writestr("poolhouse-headless.exe", "the daemon alone")
    local = tmp_path / "local"
    local.mkdir()
    chosen = str(tmp_path / named) if named else ""
    done = subprocess.run(["pwsh", "-NoProfile", "-Command", INSTALLS_THE_APP], capture_output=True, text=True, timeout=300,
                          env={**os.environ, "POOLHOUSE_PS1": str(REPO / "packaging" / "install.ps1"), "LOCALAPPDATA": str(local),
                               "TEMP": str(tmp_path), "POOLHOUSE_OFFLINE_ZIP": str(archive), "POOLHOUSE_DEST": chosen,
                               "POOLHOUSE_SETUP_EXIT": str(exit_code)})
    wanted = chosen or str(local / "Poolhouse")
    assert f"ran: Poolhouse_1.0.0_x64-setup.exe /S{f' /D={chosen}' if chosen else ''}" in done.stdout, done.stdout + done.stderr
    assert not (local / "Programs").exists() and not (Path(wanted) / "poolhouse-headless.exe").exists()
    if exit_code:
        assert done.returncode != 0 and "exited with 2" in done.stdout + done.stderr, done.stdout + done.stderr
    else:
        assert done.returncode == 0 and f"hint: {wanted}" in done.stdout, done.stdout + done.stderr
