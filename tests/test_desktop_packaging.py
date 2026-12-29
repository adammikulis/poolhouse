"""Native bundles require artifacts, verified signing and a runnable installer."""

import importlib.util
import json
import os
import re
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def builder(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("desktop_builder", ROOT / "packaging/build.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "APP", tmp_path / "app")
    monkeypatch.setattr(module, "DIST", tmp_path / "dist")
    monkeypatch.setattr(module, "target_triple", lambda: "test-host")
    monkeypatch.setattr(module, "tauri_cli", lambda: Path("cargo-tauri"))
    return module


def test_window_refuses_empty_native_build(builder, tmp_path, monkeypatch):
    sidecar = tmp_path / "daemon"
    sidecar.write_bytes(b"daemon")
    monkeypatch.setattr(builder, "run", lambda *args, **kwargs: None)
    with pytest.raises(SystemExit, match="no application bundle"):
        builder.window(sidecar)


def test_the_window_is_bundled_with_the_pinned_tauri_command_line_and_no_node(builder, tmp_path, monkeypatch):
    sidecar = tmp_path / "daemon"
    sidecar.write_bytes(b"daemon")
    calls = []
    monkeypatch.setattr(builder, "run", lambda argv, **kwargs: calls.append((argv, kwargs.get("cwd"))))
    monkeypatch.setattr(builder.shutil, "which", lambda _: pytest.fail("looked for a program on PATH"))
    with pytest.raises(SystemExit, match="no application bundle"):
        builder.window(sidecar)
    (argv, cwd), = calls
    assert argv[:3] == ["cargo-tauri", "build", "--config"] and len(argv) == 4 and cwd == builder.APP
    resources = json.loads(argv[3])["bundle"]["resources"]
    (source, installed), = resources.items()
    assert installed == "tailscale-notices.txt"
    assert (builder.APP / "src-tauri" / source).resolve() == (builder.DIST / "carried" / "tailnet" / "NOTICES.txt").resolve()


def test_the_frozen_daemon_is_built_after_the_tailscale_library_it_carries(builder, tmp_path, monkeypatch):
    calls = []

    def run(argv, **kwargs):
        calls.append([Path(argv[0]).stem, *argv[1:]])
        if "host" in argv:
            out = Path(argv[argv.index("--out") + 1])
            out.mkdir(parents=True, exist_ok=True)
            for name in ("poolhousetail.dll", "poolhousetail.h", "NOTICES.txt"):
                (out / name).write_text(name, encoding="utf-8")
        if Path(argv[0]).stem == "pyinstaller":
            made = builder.DIST / "bundle" / ("poolhouse-headless.exe" if sys.platform == "win32" else "poolhouse-headless")
            made.write_bytes(b"frozen")

    monkeypatch.setattr(builder, "ROOT", tmp_path)
    monkeypatch.setattr(builder, "run", run)
    monkeypatch.setattr(builder, "built_from", lambda python: None)
    node = tmp_path / "node"
    node.write_bytes(b"node")
    monkeypatch.setattr(builder, "node", lambda: node)
    builder.daemon()
    order = [argv[0] if argv[0] == "pyinstaller" else "tail" for argv in calls if argv[0] == "pyinstaller" or "host" in argv]
    assert order == ["tail", "pyinstaller"]
    carried = builder.DIST / "carried" / "tailnet"
    assert sorted(p.name for p in carried.iterdir()) == ["NOTICES.txt", "poolhousetail.dll"]
    assert (builder.DIST / "bundle" / "tailscale-notices.txt").read_text(encoding="utf-8") == "NOTICES.txt"


@pytest.mark.parametrize("library", ["poolhousetail.dll", "libpoolhousetail.dylib", "libpoolhousetail.so"])
def test_the_frozen_bundle_carries_the_tailscale_library_and_its_notices(library, tmp_path, monkeypatch):
    import runpy
    from types import SimpleNamespace

    hooks = type(sys)("PyInstaller.utils.hooks")
    hooks.collect_dynamic_libs = hooks.collect_submodules = hooks.collect_data_files = lambda name: []
    hooks.copy_metadata = lambda name, **kwargs: []
    monkeypatch.setitem(sys.modules, "PyInstaller.utils.hooks", hooks)
    carried = tmp_path / "dist" / "carried" / "tailnet"
    carried.mkdir(parents=True)
    (carried / library).write_bytes(b"library")
    (carried / "NOTICES.txt").write_text("notices", encoding="utf-8")
    (tmp_path / "packaging").mkdir()
    monkeypatch.chdir(tmp_path / "packaging")
    execute = runpy.run_path
    monkeypatch.setattr(runpy, "run_path", lambda path: {"collect_project": lambda: ([], [])})
    captured = {}

    def analysis(scripts, **kwargs):
        captured.update(kwargs)
        return SimpleNamespace(pure=[], scripts=[], binaries=[], datas=[])

    execute(str(ROOT / "packaging/poolhouse.spec"), init_globals={
        "SPECPATH": str(ROOT / "packaging"), "Analysis": analysis, "PYZ": lambda pure: None, "EXE": lambda *a, **k: None})
    taken = {(Path(source).name, into) for source, into in [*captured["binaries"], *captured["datas"]]}
    assert {(library, "tailnet"), ("NOTICES.txt", "tailnet")} <= taken


def test_the_tauri_command_line_is_the_pinned_one_kept_in_the_builds_own_folder(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("desktop_builder_cli", ROOT / "packaging/build.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.syspath_prepend(str(ROOT / "app" / "android"))
    import android_tools

    asked = []
    monkeypatch.setattr(android_tools, "provide_tauri_cli", lambda root, refused: asked.append(root) or root / "cargo-tauri")
    assert module.tauri_cli() == ROOT / ".build-work" / "tauri-cli" / "cargo-tauri"
    assert asked == [ROOT / ".build-work" / "tauri-cli"]


def test_the_windows_installer_stops_the_daemon_and_installs_the_poolhouse_command():
    config = json.loads((ROOT / "app/src-tauri/tauri.windows.conf.json").read_text(encoding="utf-8"))["bundle"]
    (source, installed), = config["resources"].items()
    assert installed == "poolhouse.cmd"
    command = (ROOT / "app/src-tauri" / source).read_bytes()
    assert command == b'@"%~dp0poolhouse-headless.exe" --cli %*\r\n'
    hooks = (ROOT / "app/src-tauri" / config["windows"]["nsis"]["installerHooks"]).read_text(encoding="utf-8")
    for hook in ("NSIS_HOOK_PREINSTALL", "NSIS_HOOK_PREUNINSTALL"):
        assert f"!macro {hook}\n  !insertmacro PoolhouseStop\n!macroend" in hooks
    stop = hooks.split("!macro PoolhouseStop")[1]
    # the setup is a 32-bit program, so its PowerShell is too and Get-Process shows it no path of a 64-bit program; Windows' own process table does
    assert "Get-CimInstance Win32_Process | Where-Object ExecutablePath -eq $$env:POOLHOUSE_SETUP_STOPS |" in stop
    assert "Stop-Process -Id $$_.ProcessId" in stop and "Get-Process" not in stop and "taskkill" not in stop


def test_built_desktop_wheel_carries_full_commit_and_distribution_metadata(builder, monkeypatch):
    def build(argv, **kwargs):
        if argv[0] == 'git':
            subprocess.run(argv, cwd=builder.ROOT, check=True, capture_output=True)
            return
        assert argv[1:4] == ["-m", "build", "--wheel"]
        assert Path(argv[-1]) != builder.ROOT
        subprocess.run([sys.executable, "-c",
                        "import hatchling.build; hatchling.build.build_wheel(" + repr(str(builder.DIST)) + ")"],
                       cwd=argv[-1], check=True, capture_output=True, text=True)

    monkeypatch.setattr(builder, "run", build)
    expected = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    made = builder.wheels()
    assert len(made) == 2
    base = next(wheel for wheel in made if wheel.name.startswith("poolhouse-"))
    from poolhouse.fleet import compute_artifact
    manifest = compute_artifact.from_wheel(base)
    compute_artifact.verify(base.with_name(manifest["filename"]), manifest, expected)
    with zipfile.ZipFile(base) as archive:
        assert archive.read("poolhouse/fleet/built-from").decode().strip() == expected
        assert len(expected) == 40
        metadata = next(name for name in archive.namelist() if name.endswith(".dist-info/METADATA"))
        assert "Name: poolhouse\n" in archive.read(metadata).decode()
        assert "poolhouse/fleet/daemon.py" in archive.namelist()


def test_desktop_builder_bootstraps_without_an_installed_project(tmp_path):
    from tests.test_runtime_wheel import _dependency_wheels

    manifest = tmp_path / "requirements.whl"
    with zipfile.ZipFile(manifest, "w") as archive:
        archive.writestr("bootstrap.dist-info/METADATA", "Requires-Dist: packaging\n")
    house = _dependency_wheels(manifest, tmp_path / "dependencies")
    python_home = tmp_path / "python"
    subprocess.run([sys.executable, "-m", "venv", str(python_home)], check=True, capture_output=True)
    python = python_home / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
    subprocess.run([str(python), "-m", "pip", "install", "--no-index", "--no-deps",
                    "--find-links", str(house), "packaging"], check=True, capture_output=True)
    script = ("import runpy, sys; "
              f"builder = runpy.run_path({str(ROOT / 'packaging/build.py')!r}); "
              "assert callable(builder['STAMP']); assert 'poolhouse' not in sys.modules")
    subprocess.run([str(python), "-I", "-c", script], check=True, capture_output=True, text=True)


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS application bundles")
def test_window_signs_the_built_application_name(builder, tmp_path, monkeypatch):
    sidecar = tmp_path / "daemon"
    sidecar.write_bytes(b"daemon")
    artifact = builder.APP / "target/release/bundle/macos/Poolhouse.app"
    (artifact / "Contents/MacOS").mkdir(parents=True)
    (artifact / "Contents/MacOS/app").write_bytes(b"native")
    calls = []
    monkeypatch.setattr(builder, "run", lambda argv, **kwargs: calls.append(argv))
    made = builder.window(sidecar)
    assert made == [builder.DIST / "bundle/Poolhouse.app"]
    assert [argv for argv in calls if argv[0] == "codesign"] == [
        ["codesign", "--force", "--deep", "--sign", "-", str(made[0])],
        ["codesign", "--verify", "--deep", "--strict", str(made[0])],
    ]


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS installer")
def test_offline_app_install_preserves_quarantine_and_opens_poolhouse(tmp_path):
    archive = tmp_path / "demo.zip"
    with zipfile.ZipFile(archive, "w") as zipped:
        zipped.writestr("Poolhouse.app/Contents/MacOS/app", "native")
        own = zipfile.ZipInfo("Poolhouse.app/Contents/MacOS/poolhouse-headless")
        own.external_attr = 0o100755 << 16
        zipped.writestr(own, '#!/bin/sh\nprintf "%s " "$@" >> "$OPEN_LOG.ran"\n')
    tools = tmp_path / "tools"
    tools.mkdir()
    log = tmp_path / "opened"
    for name, text in {
        "open": '#!/bin/sh\nprintf "%s" "$1" > "$OPEN_LOG"\n',
        "xattr": '#!/bin/sh\nexit 91\n',
    }.items():
        tool = tools / name
        tool.write_text(text)
        tool.chmod(0o755)
    destination = tmp_path / "Applications"
    destination.mkdir()
    done = subprocess.run(["sh", str(ROOT / "packaging/install.sh"), "--app"],
        capture_output=True, text=True, timeout=30, env={
            **os.environ, "HOME": str(tmp_path), "PATH": f"{tools}:/usr/bin:/bin",
            "POOLHOUSE_OFFLINE_ZIP": str(archive), "POOLHOUSE_DEST": str(destination),
            "OPEN_LOG": str(log),
        })
    assert done.returncode == 0, done.stdout + done.stderr
    assert (destination / "Poolhouse.app/Contents/MacOS/app").read_text() == "native"
    assert log.read_text() == str(destination / "Poolhouse.app")
    assert not Path(f"{log}.ran").exists(), "the installer ran the daemon program"
    assert "xattr" not in (ROOT / "packaging/install.sh").read_text()


@pytest.fixture
def frozen_collector():
    spec = importlib.util.spec_from_file_location("desktop_frozen", ROOT / "packaging/frozen.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_frozen_collects_wheel_modules_and_dynamic_entrypoints(frozen_collector, monkeypatch):
    from pathlib import PurePosixPath
    from types import SimpleNamespace

    hooks = type(sys)("PyInstaller.utils.hooks")
    calls = []

    def collect_entry_point(group):
        calls.append(group)
        return [("plugin-metadata", group)], ["plugin_provider.routes"]

    hooks.collect_entry_point = collect_entry_point
    monkeypatch.setitem(sys.modules, "PyInstaller.utils.hooks", hooks)
    entries = [
        SimpleNamespace(group="console_scripts", module="poolhouse.fleet.daemon"),
        SimpleNamespace(group="poolhouse.device_report", module="poolhouse.fleet.accelerator"),
        SimpleNamespace(group="poolhouse.ui_routes", module="poolhouse.workspace.agent_routes"),
        SimpleNamespace(group="poolhouse.ui_routes", module="poolhouse.workspace.job_routes"),
    ]
    installed = SimpleNamespace(files=[PurePosixPath(path) for path in [
        "poolhouse/__init__.py", "poolhouse/world/__init__.py", "poolhouse/bench/cli.py",
        "poolhouse/ingest/cli.py", "poolhouse/fleet/accelerator.py",
        "poolhouse/ui/assets/index.html", "poolhouse-1.0.dist-info/METADATA",
        "../bin/poolhouse", "poolhouse/non-module.py", "poolhouse/data/credential-home-dirs.json", "poolhouse/__pycache__/x.pyc",
    ]], entry_points=entries, locate_file=lambda file: ROOT / "src" / str(file))
    monkeypatch.setattr(frozen_collector, "distribution", lambda name: installed)
    datas, modules = frozen_collector.collect_project()
    datas = [(source, Path(into).as_posix()) for source, into in datas]
    assert calls == ["poolhouse.device_report", "poolhouse.ui_routes"]
    assert (str(ROOT / "src/poolhouse/fleet/accelerator.py"), "poolhouse/fleet") in datas
    # a data file a module reads at import (the frozen daemon died without this one) is carried, and compiled files are not
    assert (str(ROOT / "src/poolhouse/data/credential-home-dirs.json"), "poolhouse/data") in datas
    assert not any(source.endswith(".pyc") for source, _ in datas)
    assert datas[-2:] == [("plugin-metadata", group) for group in calls]
    assert modules == [
        "plugin_provider.routes", "poolhouse", "poolhouse.bench.cli", "poolhouse.fleet.accelerator",
        "poolhouse.fleet.daemon", "poolhouse.ingest.cli", "poolhouse.workspace.agent_routes",
        "poolhouse.workspace.job_routes", "poolhouse.world",
    ]


def test_frozen_leaves_the_build_machines_markers_out(frozen_collector, monkeypatch, tmp_path):
    from pathlib import PurePosixPath
    from types import SimpleNamespace

    hooks = type(sys)("PyInstaller.utils.hooks")
    hooks.collect_entry_point = lambda group: ([], [])
    monkeypatch.setitem(sys.modules, "PyInstaller.utils.hooks", hooks)
    files = [PurePosixPath(path) for path in ("poolhouse/data/credential-home-dirs.json", "poolhouse/secretpaths.py",
                                              "poolhouse/__pycache__/secretpaths.cpython-313.pyc",
                                              "poolhouse/fleet/built-from", "poolhouse/fleet/source-checkout")]
    monkeypatch.setattr(frozen_collector, "distribution",
                        lambda name: SimpleNamespace(files=files, entry_points=[], locate_file=lambda path: ROOT / "src" / str(path)))
    datas, _ = frozen_collector.collect_project()
    datas = [(source, Path(into).as_posix()) for source, into in datas]
    assert datas == [(str(ROOT / "src/poolhouse/data/credential-home-dirs.json"), "poolhouse/data"),
                     (str(ROOT / "src/poolhouse/secretpaths.py"), "poolhouse")]


def test_frozen_leaves_out_the_source_a_wheel_builds_the_tailscale_library_from(frozen_collector, monkeypatch):
    from pathlib import PurePosixPath
    from types import SimpleNamespace

    hooks = type(sys)("PyInstaller.utils.hooks")
    hooks.collect_entry_point = lambda group: ([], [])
    monkeypatch.setitem(sys.modules, "PyInstaller.utils.hooks", hooks)
    files = [PurePosixPath(path) for path in ("poolhouse/secretpaths.py", "poolhouse/_tail/tail_build.py", "poolhouse/_tail/go.mod")]
    monkeypatch.setattr(frozen_collector, "distribution",
                        lambda name: SimpleNamespace(files=files, entry_points=[], locate_file=lambda path: ROOT / "src" / str(path)))
    datas, modules = frozen_collector.collect_project()
    assert modules == ["poolhouse.secretpaths"] and [Path(source).name for source, _ in datas] == ["secretpaths.py"]


def test_frozen_source_claim_git_module_is_available_for_parsing(frozen_collector, monkeypatch, tmp_path):
    import ast
    import shutil
    from pathlib import PurePosixPath
    from types import SimpleNamespace

    hooks = type(sys)("PyInstaller.utils.hooks")
    hooks.collect_entry_point = lambda group: ([], [])
    monkeypatch.setitem(sys.modules, "PyInstaller.utils.hooks", hooks)
    file = PurePosixPath("poolhouse/net/git.py")
    installed = SimpleNamespace(files=[file], entry_points=[],
                                locate_file=lambda path: ROOT / "src" / str(path))
    monkeypatch.setattr(frozen_collector, "distribution", lambda name: installed)
    datas, _ = frozen_collector.collect_project()
    for source, destination in datas:
        target = tmp_path / destination / Path(source).name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
    extracted = tmp_path / str(file)
    tree = ast.parse(extracted.read_text(), filename=str(extracted))
    assert any(isinstance(node, ast.FunctionDef) and node.name == "source_index"
               for node in tree.body)
    assert extracted.read_bytes() == (ROOT / "src" / str(file)).read_bytes()


def test_frozen_spec_includes_project_modules_without_project_exclusions(monkeypatch):
    import runpy
    from types import SimpleNamespace

    hooks = type(sys)("PyInstaller.utils.hooks")
    hooks.collect_dynamic_libs = lambda name: []
    hooks.collect_submodules = lambda name: []
    prompt = ("installed/agents/sandbox/memory/prompts/memory_consolidation_prompt.md",
              "agents/sandbox/memory/prompts")
    data_calls = []
    def collect_data_files(name):
        data_calls.append(name)
        return [prompt]
    hooks.collect_data_files = collect_data_files
    metadata_calls = []
    def copy_metadata(name, *, recursive=False):
        metadata_calls.append((name, recursive))
        return []
    hooks.copy_metadata = copy_metadata
    monkeypatch.setitem(sys.modules, "PyInstaller.utils.hooks", hooks)
    native_modules = [
        "poolhouse.workspace.agent_routes", "poolhouse.world", "poolhouse.bench", "poolhouse.ingest",
    ]
    execute = runpy.run_path
    monkeypatch.setattr(runpy, "run_path", lambda path: {
        "collect_project": lambda: ([], native_modules),
    })
    captured = {}

    def analysis(scripts, **kwargs):
        captured.update(kwargs)
        return SimpleNamespace(pure=[], scripts=[], binaries=[], datas=[])

    execute(str(ROOT / "packaging/poolhouse.spec"), init_globals={
        "SPECPATH": str(ROOT / "packaging"),
        "Analysis": analysis,
        "PYZ": lambda pure: None,
        "EXE": lambda *args, **kwargs: None,
    })
    assert set(native_modules) <= set(captured["hiddenimports"])
    assert {"keyring.backends.macOS", "keyring.backends.Windows",
            "keyring.backends.SecretService"} <= set(captured["hiddenimports"])
    assert not any(name.startswith("poolhouse") for name in captured["excludes"])
    assert ("openai-agents", True) in metadata_calls
    assert data_calls == ["agents"]
    assert prompt in captured["datas"]
    by_name = {name for source in (ROOT / "src/poolhouse").rglob("*.py")   # no static import shows the bundler these
               for name in re.findall(r"""provision\.module\(["'](cryptography[\w.]*)["']""", source.read_text(encoding="utf-8"))}
    assert by_name and by_name <= set(captured["hiddenimports"])
