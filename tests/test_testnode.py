"""The node binary a test run starts is built once by the runner, outside every checkout, under a key of the sources that make it."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import time
from argparse import Namespace
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

import node_kit
import pytest
import testnode
import yaml
from conftest import REPO
from test_gatescope import load_runner

MAIN = "fn main() { println!(\"{} node\", env!(\"CARGO_PKG_NAME\")); }\n"


@dataclass
class Site:
    """A checkout holding a cargo workspace with a node crate that has no dependencies, and the recorder standing in for cargo."""

    root: Path
    log: Path
    shim: Path

    @property
    def source(self) -> Path:
        return self.root / "app" / "poolhouse-node" / "src" / "main.rs"

    def build(self, cache: Path) -> Path:
        return testnode.ensure(self.root, cache=cache, cargo=str(self.shim))

    def builds(self) -> int:
        return sum(line.startswith("build ") for line in self.log.read_text().splitlines()) if self.log.exists() else 0

    def files(self) -> dict[str, tuple[int, int]]:
        return {p.relative_to(self.root).as_posix(): (p.stat().st_mtime_ns, p.stat().st_size) for p in self.root.rglob("*") if p.is_file()}


@pytest.fixture
def site(tmp_path):
    root = tmp_path / "checkout"
    (root / "app" / "poolhouse-node" / "src").mkdir(parents=True)
    (root / "app" / "Cargo.toml").write_text('[workspace]\nmembers = ["poolhouse-node"]\nresolver = "2"\n')
    (root / "app" / "poolhouse-node" / "Cargo.toml").write_text('[package]\nname = "poolhouse-node"\nversion = "0.0.0"\nedition = "2021"\n')
    (root / "app" / "poolhouse-node" / "src" / "main.rs").write_text(MAIN)
    log, shim = tmp_path / "cargo-calls", tmp_path / "cargo"
    shim.write_text(f'#!/bin/sh\necho "$@" >> "{log}"\nexec "{testnode.tool("cargo")}" "$@"\n')
    shim.chmod(0o755)
    subprocess.run([testnode.tool("cargo"), "generate-lockfile", "--offline"], cwd=root / "app", check=True, capture_output=True,
                   env=testnode.account_environment())
    (root / ".gitignore").write_text("app/target/\napp/src-tauri/binaries/\napp/src-tauri/gen/\n")
    subprocess.run(["git", "init", "-q"], cwd=root, check=True, capture_output=True)
    return Site(root, log, shim)


def says(binary: Path) -> str:
    return subprocess.run([binary], capture_output=True, text=True, check=True).stdout


def test_a_build_writes_nothing_under_the_checkout_and_makes_a_working_binary(site, tmp_path):
    before = site.files()
    binary = site.build(tmp_path / "cache")
    assert says(binary) == "poolhouse-node node\n"
    assert site.files() == before and not (site.root / "app" / "target").exists()
    assert tmp_path / "cache" in binary.parents


def test_the_same_sources_reuse_the_binary_in_this_checkout_and_in_another(site, tmp_path):
    cache = tmp_path / "cache"
    first = site.build(cache)
    assert site.build(cache) == first and site.builds() == 1
    other = tmp_path / "another-worktree"
    shutil.copytree(site.root, other)
    assert testnode.ensure(other, cache=cache, cargo=str(site.shim)) == first and site.builds() == 1


def test_two_runs_that_need_the_same_binary_build_it_once(site, tmp_path):
    with ThreadPoolExecutor(2) as pool:
        found = list(pool.map(lambda _: site.build(tmp_path / "cache"), range(2)))
    assert found[0] == found[1] and site.builds() == 1


@pytest.mark.skipif(sys.platform != "darwin", reason="a copy-on-write clone of a folder is APFS's")
def test_a_folder_of_ones_own_takes_the_seeds_binary_builds_what_changed_and_never_writes_the_seed(site, tmp_path, monkeypatch):
    """A fenced run may not write the account's build folder, which others execute from: what its own lacks is cloned from it."""
    seed, mine = tmp_path / "seed", tmp_path / "mine"
    monkeypatch.delenv(testnode.SEED_ENV, raising=False)
    monkeypatch.setenv(testnode.CARGO_ENV, str(seed))
    first = testnode.ensure(site.root, cargo=str(site.shim))
    before = {path: path.stat().st_mtime_ns for path in seed.rglob("*") if path.is_file()}
    monkeypatch.setenv(testnode.CARGO_ENV, str(mine))
    monkeypatch.setenv(testnode.SEED_ENV, str(seed))
    found = testnode.ensure(site.root, cargo=str(site.shim))
    assert found.is_relative_to(mine) and says(found) == says(first) and site.builds() == 1, "the seed's binary, not a build"
    site.source.write_text(MAIN.replace("node", "node again"))
    second = testnode.ensure(site.root, cargo=str(site.shim))
    assert second.is_relative_to(mine) and says(second) == "poolhouse-node node again\n" and site.builds() == 2
    assert not (seed / "test-node" / second.parent.name).exists()
    assert {path: path.stat().st_mtime_ns for path in seed.rglob("*") if path.is_file()} == before


def test_changed_sources_get_another_key_and_a_new_build(site, tmp_path):
    cache = tmp_path / "cache"
    first = site.build(cache)
    site.source.write_text(MAIN.replace("node", "node again"))
    second = site.build(cache)
    assert second != first and site.builds() == 2 and first.is_file()
    assert says(second) == "poolhouse-node node again\n"
    (site.root / "app" / "Cargo.toml").write_text((site.root / "app" / "Cargo.toml").read_text() + "# more\n")
    assert site.build(cache) not in (first, second)


def test_files_outside_the_cargo_workspace_do_not_change_the_key(site, tmp_path):
    first = site.build(tmp_path / "cache")
    (site.root / "app" / "android").mkdir()
    (site.root / "app" / "android" / "build.gradle").write_text("x")
    (site.root / "app" / "target").mkdir()
    (site.root / "app" / "target" / "stale").write_text("x")
    (site.root / "README.md").write_text("x")
    assert site.build(tmp_path / "cache") == first and site.builds() == 1


def test_what_git_ignores_below_the_app_crate_is_in_neither_the_key_nor_the_staged_build(site, tmp_path):
    first = site.build(tmp_path / "cache")
    tauri = site.root / "app" / "src-tauri"
    (tauri / "binaries").mkdir(parents=True)
    (tauri / "binaries" / "poolhouse-headless-aarch64-apple-darwin").write_text("a sidecar built by packaging")
    (tauri / "gen" / "schemas").mkdir(parents=True)
    (tauri / "gen" / "schemas" / "desktop.json").write_text("{}")
    (tauri / "Cargo.toml").write_text('[package]\nname = "poolhouse-app"\nversion = "0.0.0"\nedition = "2021"\n')
    assert site.build(tmp_path / "cache") != first, "a tracked or new file of the crate is in the key"
    again = site.build(tmp_path / "cache")
    (tauri / "binaries" / "poolhouse-headless-aarch64-apple-darwin").write_text("rebuilt by packaging")
    (tauri / "gen" / "schemas" / "desktop.json").write_text('{"changed": true}')
    assert site.build(tmp_path / "cache") == again
    staged = tmp_path / "cache" / testnode.FOLDER / "workspace" / "app" / "src-tauri"
    assert not (staged / "binaries").exists() and not (staged / "gen").exists()


def test_another_compiler_is_another_key(site):
    app = site.root / "app"
    files = testnode.sources(app)
    assert testnode.key_of(app, files, "rustc 1.94.0") != testnode.key_of(app, files, "rustc 1.95.0")
    assert testnode.key_of(app, files, "rustc 1.94.0") == testnode.key_of(app, files, "rustc 1.94.0")


def test_a_binary_nothing_has_asked_for_in_days_is_removed_and_the_current_one_is_not(site, tmp_path):
    cache = tmp_path / "cache"
    old = site.build(cache)
    site.source.write_text(MAIN.replace("node", "newer"))
    long_ago = time.time() - testnode.IDLE_S - 60
    os.utime(old.parent, (long_ago, long_ago))
    current = site.build(cache)
    assert current.is_file() and not old.exists()


def test_a_binary_another_run_prunes_while_this_one_looks_is_not_an_error(site, tmp_path, monkeypatch):
    cache = tmp_path / "cache"
    current = site.build(cache)
    base = cache / testnode.FOLDER
    real = Path.iterdir
    monkeypatch.setattr(Path, "iterdir", lambda self: [*real(self), self / ("a" * testnode.KEY_LENGTH)] if self == base else real(self))
    assert site.build(cache) == current


def test_a_binary_pruned_between_the_look_and_the_touch_is_built_again(site, tmp_path, monkeypatch):
    cache = tmp_path / "cache"
    first = site.build(cache)
    touched = []
    real = os.utime

    def utime(path, *a, **k):
        touched.append(path)
        if len(touched) == 1:
            shutil.rmtree(first.parent)
            raise FileNotFoundError(path)
        return real(path, *a, **k)

    monkeypatch.setattr(os, "utime", utime)
    assert site.build(cache).is_file() and site.builds() == 2


def test_a_build_that_fails_says_so_and_leaves_no_binary(site, tmp_path):
    site.source.write_text("fn main( {\n")
    with pytest.raises(testnode.BuildError, match="cargo build -p poolhouse-node failed"):
        site.build(tmp_path / "cache")
    assert not list((tmp_path / "cache" / testnode.FOLDER).glob("?" * testnode.KEY_LENGTH))


def test_the_workspace_compiler_wrapper_hands_cargo_s_hyphenated_variables_to_the_compiler(tmp_path):
    """Cargo names a test's path to a hyphenated binary ``CARGO_BIN_EXE_poolhouse-node``; a wrapper run by ``dash`` (``/bin/sh`` on Linux) dropped
    it, so every Rust integration test of the node failed to compile there."""
    testnode.workspace_wrapper(tmp_path)
    environment = {**os.environ, "CARGO_BIN_EXE_poolhouse-node": "/the/node"}
    program = "import os; print(os.environ.get('CARGO_BIN_EXE_poolhouse-node'))"
    done = subprocess.run([str(testnode.wrapper_path(tmp_path)), sys.executable, "-c", program], capture_output=True, text=True, env=environment, check=True)
    assert done.stdout.strip() == "/the/node"


def test_the_node_fixture_uses_the_runners_binary_and_never_runs_cargo(tmp_path, monkeypatch):
    made = tmp_path / "poolhouse-node"
    made.write_text("binary")
    monkeypatch.setenv(testnode.ENV, str(made))
    monkeypatch.setenv("PATH", str(tmp_path / "no-tools"))
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail(f"the fixture started {a}"))
    assert node_kit.runner_binary() == made
    assert "cargo" not in Path(node_kit.__file__).read_text()


def test_no_test_builds_the_node_inside_the_checkout():
    built_here = re.compile(r"node_binary(?:_module)?\.build\(ROOT|cargo.{0,60}ROOT / .app.")
    elsewhere = {Path(__file__).name, "test_node_windows.py"}
    files = [p for p in sorted(Path(__file__).parent.glob("*.py")) if p.name not in elsewhere]
    assert [p.name for p in files if built_here.search(p.read_text())] == []
    assert [p.name for p in files if 'packaging["node"]' in p.read_text() and "CARGO_TARGET_DIR" not in p.read_text()] == []


def test_a_run_the_runner_did_not_start_has_no_node_and_is_told_to_use_the_runner(tmp_path, monkeypatch):
    monkeypatch.delenv(testnode.ENV, raising=False)
    with pytest.raises(pytest.fail.Exception, match=r"poolhouse test"):
        node_kit.runner_binary()
    monkeypatch.setenv(testnode.ENV, str(tmp_path / "gone"))
    with pytest.raises(pytest.fail.Exception, match=r"poolhouse test"):
        node_kit.runner_binary()


def keep_app_tests_unbuilt(runner, monkeypatch, tmp_path):
    """The runner prepares the native app tests before the node; a source snapshot new to the cache would build them for real (and
    ask the broker for a lease inside this test's own lease), which these tests are not about."""
    monkeypatch.setitem(os.environ, runner.testapp.ENV, "")
    monkeypatch.setattr(runner.testapp, "ensure", lambda *a, **k: tmp_path / "app-tests")


def test_the_runner_builds_the_node_before_the_gate_runs_a_step_and_names_it_for_pytest(tmp_path, monkeypatch):
    runner = load_runner()
    order = []
    keep_app_tests_unbuilt(runner, monkeypatch, tmp_path)
    monkeypatch.setattr(runner.testnode, "ensure", lambda *a, **k: order.append("build") or tmp_path / "node")
    monkeypatch.setattr(runner.gatescope, "unreached", lambda root, base: "")
    monkeypatch.setattr(runner, "gate_steps", lambda workers, rest: order.append("steps") or [])
    monkeypatch.setitem(os.environ, testnode.ENV, "")
    assert runner.gate(Namespace(full=False, base="0.2dev", workers=0, artifact_output=False), []) == 0
    assert order == ["build", "steps"] and os.environ[testnode.ENV] == str(tmp_path / "node")


def test_a_quick_run_builds_the_node_for_the_files_the_change_reaches_and_not_only_the_words_named(tmp_path, monkeypatch):
    """The words named need no node, and a file the change reaches does: its tests failed in setup for want of the binary."""
    runner = load_runner()
    keep_app_tests_unbuilt(runner, monkeypatch, tmp_path)
    monkeypatch.setitem(os.environ, testnode.ENV, "")
    monkeypatch.setenv("DEV_TEST_ID", "a-job")        # the process a job runs: nothing is queued
    monkeypatch.setattr(runner.testnode, "ensure", lambda *a, **k: tmp_path / "node")
    monkeypatch.setattr(runner.testboard, "acting", lambda: None)
    monkeypatch.setattr(runner, "set_session", lambda *a: None)
    monkeypatch.setattr(runner.testprelude, "begin", lambda *a: None)
    monkeypatch.setattr(runner, "doctor_admits", lambda *a: None)
    monkeypatch.setattr(runner, "reused_files", lambda command: set())
    monkeypatch.setattr(runner, "reuse_store", lambda: SimpleNamespace(folder=tmp_path))
    monkeypatch.setattr(runner.affected, "changed_since", lambda root, base: (["tests/test_hookcheck.py"], []))
    started = []
    monkeypatch.setattr(runner, "run", lambda command, tier="": started.append((command, os.environ[testnode.ENV])) or 0)
    assert runner.main(["quick", "tests/test_layers.py"]) == 0
    (command, named), = started
    assert "tests/test_hookcheck.py" in command and named == str(tmp_path / "node")


def test_a_gate_the_diff_does_not_reach_builds_nothing(monkeypatch):
    runner = load_runner()
    monkeypatch.setattr(runner.testnode, "ensure", lambda *a, **k: pytest.fail("built for a skipped gate"))
    monkeypatch.setattr(runner.gatescope, "unreached", lambda root, base: "the change reaches no test (x)")
    assert runner.gate(Namespace(full=False, base="0.2dev", workers=0, artifact_output=False), []) == 0


def test_a_failed_build_stops_the_run_before_any_test_with_the_cargo_error(tmp_path, monkeypatch, capsys):
    runner = load_runner()
    keep_app_tests_unbuilt(runner, monkeypatch, tmp_path)

    def broken(*a, **k):
        raise testnode.BuildError("cargo build -p poolhouse-node failed:\nerror[E0432]")

    monkeypatch.setattr(runner.testnode, "ensure", broken)
    assert runner.build_node() == 4
    assert "error[E0432]" in capsys.readouterr().err


def test_the_build_command_prints_the_binary_for_a_run_the_runner_does_not_start(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(testnode, "ensure", lambda root, **k: tmp_path / "poolhouse-node")
    assert testnode.main(["build"]) == 0 and capsys.readouterr().out.strip() == str(tmp_path / "poolhouse-node")
    assert testnode.main(["nonsense"]) == 2


def ci_node_steps() -> list[str]:
    workflow = yaml.safe_load((REPO / ".github" / "workflows" / "ci.yml").read_text())
    return [step["run"] for job in workflow["jobs"].values() for step in job.get("steps", []) if step.get("name") == "build the node the tests start"]


def run_ci_step(script: str, tmp_path: Path, python: str) -> tuple[int, str, str]:
    tools = tmp_path / "tools"
    tools.mkdir(exist_ok=True)
    (tools / "python").write_text(python)
    (tools / "python").chmod(0o755)
    (tools / "cargo").write_text("#!/bin/sh\n# PLUMBING: a step's later cargo line (a fetch) takes nothing here\n")
    (tools / "cargo").chmod(0o755)
    env = tmp_path / "github-env"
    env.write_text("")
    done = subprocess.run(["bash", "-e", "-c", script], capture_output=True, text=True, check=False, cwd=tmp_path,
                          env={"PATH": f"{tools}:/usr/bin:/bin", "GITHUB_ENV": str(env)})
    return done.returncode, env.read_text(), done.stderr


def test_the_ci_step_that_builds_the_node_fails_when_the_build_fails_and_names_it_otherwise(tmp_path):
    steps = ci_node_steps()
    assert len(steps) == 5
    for script in steps:
        code, exported, said = run_ci_step(script, tmp_path, "#!/bin/sh\necho 'testnode: cargo build -p poolhouse-node failed' >&2\nexit 1\n")
        assert code != 0 and exported == "" and "cargo build -p poolhouse-node failed" in said
        code, exported, _ = run_ci_step(script, tmp_path, "#!/bin/sh\necho /cache/test-node/key/poolhouse-node\n")
        assert code == 0 and exported == "DEV_TEST_NODE_BINARY=/cache/test-node/key/poolhouse-node\n"


@pytest.mark.parametrize(("tool_name", "result"), [
    ("rustc", subprocess.CompletedProcess([], 1, "", "no default toolchain")),
    ("rustc", subprocess.CompletedProcess([], 0, "", "")),
    ("rustc", subprocess.CompletedProcess([], 0, "not a Rust version", "")),
    ("cargo", subprocess.CompletedProcess([], 1, "", "token=fictional-secret")),
    ("cargo", subprocess.CompletedProcess([], 1, "", "raw-fixture-secret")),
    ("cargo", subprocess.CompletedProcess([], 0, "cargo nonsense", "")),
])
def test_unusable_tools_fail_before_cache_writes_or_build_admission(tmp_path, monkeypatch, tool_name, result):
    def probe(command, **kwargs):
        assert kwargs["timeout"] == testnode.PROBE_TIMEOUT_S
        assert command[0] in {"rustc", "chosen-cargo"}
        if command[0] == ("rustc" if tool_name == "rustc" else "chosen-cargo"):
            return result
        return subprocess.CompletedProcess(command, 0, "rustc 1.95.0\nhost: test-host\n", "")

    monkeypatch.setenv("EXAMPLE_TOKEN", "raw-fixture-secret")
    monkeypatch.setattr(testnode, "tool", lambda name: name)
    monkeypatch.setattr(testnode.testprocess, "run", probe)
    cache = tmp_path / "cache"
    with pytest.raises(testnode.BuildError, match=f"{tool_name} could not report its version") as error:
        testnode.ensure(tmp_path / "absent-checkout", cache=cache, cargo="chosen-cargo",
                        admit=lambda: pytest.fail("admitted an unusable toolchain"))
    assert not cache.exists()
    assert "fictional-secret" not in str(error.value)
    assert "raw-fixture-secret" not in str(error.value)
    assert "rustup.rs" in str(error.value)


@pytest.mark.parametrize("error", [FileNotFoundError("missing tool"), subprocess.TimeoutExpired("rustc", 15)])
def test_missing_or_stalled_tools_report_a_fix_before_admission(tmp_path, monkeypatch, error):
    def broken(*_args, **_kwargs):
        raise error

    monkeypatch.setattr(testnode.testprocess, "run", broken)
    with pytest.raises(testnode.BuildError, match="install or select a Rust toolchain"):
        testnode.ensure(tmp_path, cache=tmp_path / "cache", admit=lambda: pytest.fail("admitted a failed probe"))
    assert not (tmp_path / "cache").exists()


def test_every_crate_of_the_cargo_workspace_is_staged_for_the_node_build():
    listed = re.search(r"members = \[(.*?)\]", (REPO / "app" / "Cargo.toml").read_text(encoding="utf-8"), re.S).group(1)
    assert set(re.findall(r'"([^"]+)"', listed)) <= set(testnode.MEMBERS)
