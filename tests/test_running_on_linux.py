"""What makes a branch's green mean something on a platform nobody here runs.

A macOS-only suite cannot see a graph read that returns a different order on Linux, or a
process that is reapable a couple of milliseconds later there. `scripts/test-on-linux`
runs the suite in a container, one matrix entry runs it in a single process, and CI runs
`docs/verify_release.py`, which nothing ran for nine days.
"""

from __future__ import annotations

import ast
import os
import re
import stat
import subprocess
import sys
from pathlib import Path
from types import CodeType, FunctionType

import yaml

from poolhouse import pinned

REPO = Path(__file__).resolve().parents[1]
RUNNER = REPO / "scripts" / "test-on-linux"
VERIFIER = REPO / "docs" / "verify_release.py"


def workflows() -> dict:
    loaded = yaml.safe_load((REPO / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
    loaded["on"] = loaded.pop(True, loaded.get("on"))
    return loaded


def ci() -> dict:
    return workflows()["jobs"]["shards"]


def steps() -> list[dict]:
    return ci()["steps"]


def test_the_runner_is_executable():
    assert RUNNER.exists(), "there is no way to run the suite on Linux from a Mac"
    assert RUNNER.stat().st_mode & stat.S_IXUSR


def test_the_runner_never_lets_the_credential_helper_be_consulted():
    """A pull through the macOS desktop helper can hang until it is killed."""
    assert "credsStore" in RUNNER.read_text(encoding="utf-8"), "--help has to say why"
    launch = (REPO / "scripts" / "testkit" / "container_launch.py").read_text(encoding="utf-8")
    assert '{"auths":{}}' in launch, "the config directory holds no credential helper"
    assert "--config" in launch


def test_the_runner_installs_what_ci_installs():
    text = (RUNNER.parent / "test-on-linux-setup").read_text(encoding="utf-8")
    install = next(s["run"] for s in steps() if s.get("name") == "install test dependencies")
    for package in ("pytest-xdist", "pytest-timeout", "numpy", "psutil", "pillow", "networkx", "gguf",
                    "safetensors"):
        assert package in text, f"the container does not install {package}, and CI does"
    extras = re.search(r'-e "(\.\[[^\]]*\])"', install).group(1)
    assert f"EXTRAS='{extras[1:]}'" in text, f"the container does not install {extras}, and CI does"
    assert "spacy download en_core_web_sm" in text and "spacy download en_core_web_sm" in install


def test_a_machine_without_docker_is_refused_before_anything_starts(monkeypatch):
    import pytest

    monkeypatch.syspath_prepend(str(REPO / "scripts"))
    monkeypatch.setenv("PATH", os.defpath)
    monkeypatch.setattr("shutil.which", lambda name: None)
    from testkit.container_launch import ContainerRun

    with pytest.raises(RuntimeError, match="Docker is required"):
        ContainerRun([sys.executable, "-m", "pytest", "tests/test_layers.py"], {})


def test_the_runner_passes_pytest_arguments_through():
    text = RUNNER.read_text(encoding="utf-8")
    assert 'PYTEST_ARGS=("$@")' in text
    assert '[ -n "$SINGLE" ] && WANT=1' in text, "--single has to reach the scheduler as one process"
    assert 'POOLHOUSE_LINUX_SINGLE="$SINGLE"' in text


def test_every_shard_runs_the_slow_tests_on_ubuntu():
    run = next(s["run"] for s in steps() if s.get("name") == "tests")
    assert "--slow" in run.split()
    assert ci()["runs-on"] == "ubuntu-latest"


def test_no_push_waits_on_macos():
    """A macOS run outlasts the gap between two pushes, so one that a later push cancels never reports. macOS runs for a release (a pull
    request into `main` and a push to `main`) and by hand, never on the schedule, and a run of a push to `main` is left to finish."""
    assert ci()["runs-on"] == "ubuntu-latest"
    when = workflows()["jobs"]["macos"]["if"]
    assert when == ("github.event_name != 'schedule' && (github.base_ref == 'main' || github.ref == 'refs/heads/main' || "
                    "github.event_name == 'workflow_dispatch')")
    assert "refs/heads/main" not in workflows()["concurrency"]["cancel-in-progress"]
    assert "inputs.ref" not in when, "a caller's ref never reaches a run that can be dispatched"


def test_macos_has_a_nightly_to_run_on():
    schedule = workflows()["on"]["schedule"]
    assert [entry["cron"] for entry in schedule] == ["30 4 * * *"]


def test_macos_runs_the_slow_tests_on_the_wheels_it_built():
    steps = workflows()["jobs"]["macos"]["steps"]
    assert any("packaging/build.py" in str(s.get("run", "")) for s in steps)
    tests = [s for s in steps if s.get("name") == "tests"]
    assert tests and "--slow" in tests[0]["run"].split()
    assert workflows()["on"]["workflow_dispatch"]["inputs"]["macos-pytest"]["default"] == ""


def test_ci_runs_the_release_verifier():
    named = [s for s in steps() if "verify_release.py" in str(s.get("run", ""))]
    assert named, "FEATURES.md points at a file nothing runs"
    assert "--offline" in named[0]["run"], "CI cannot wait on Hugging Face"


def test_offline_skips_the_checks_that_reach_the_internet():
    text = VERIFIER.read_text(encoding="utf-8")
    tree = ast.parse(text)
    network_checks = []
    for node in ast.walk(tree):
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "check"
                and any(kw.arg == "network" and isinstance(kw.value, ast.Constant) and kw.value.value is True
                        for kw in node.keywords)):
            network_checks.append(tuple(ast.literal_eval(arg) for arg in node.args[:2]))
    helper = ast.parse(VERIFIER.with_name("verify_services.py").read_text(encoding="utf-8"))
    registry = next(node.value for node in helper.body if isinstance(node, ast.Assign)
                    and any(isinstance(target, ast.Name) and target.id == "CHECKS" for target in node.targets))
    assert isinstance(registry, ast.Tuple)
    for row in registry.elts:
        assert isinstance(row, ast.Tuple) and len(row.elts) == 4
        network = ast.literal_eval(row.elts[2])
        assert isinstance(network, bool)
        if network:
            network_checks.append(tuple(ast.literal_eval(arg) for arg in row.elts[:2]))
    assert len(network_checks) == 3, (
        "a check that reaches a host outside this machine has to say so, or CI runs it")
    assert 'OFFLINE = "--offline" in sys.argv' in text

    callback = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "check")
    scope = {"OFFLINE": True, "RESULTS": []}
    module = compile(ast.Module(body=[callback], type_ignores=[]), str(VERIFIER), "exec")
    code = next(value for value in module.co_consts if isinstance(value, CodeType))
    offline_check = FunctionType(code, scope)

    def external_check():
        raise AssertionError("an offline run executed a network check")

    for area, claim in network_checks:
        offline_check(area, claim, network=True)(external_check)
    assert scope["RESULTS"] == [(area, claim, None, "needs the internet") for area, claim in network_checks]


def test_ci_installs_the_claude_agent_sdk_the_lock_holds():
    """CI reads the version out of the lock, so a lock upgrade moves every job with it and none keeps an old pin."""
    held = next(e.version for e in pinned.entries() if e.name == "claude-agent-sdk")
    lines = [line.strip() for job in workflows()["jobs"].values() for step in job.get("steps", [])
             for line in str(step.get("run", "")).splitlines()
             if "pip install" in line and "claude-agent-sdk" in line]
    assert len(lines) == 4, lines
    for line in lines:
        asked = re.search(r'"\$\((.*)\)"', line)
        assert asked, f"CI writes its own version instead of reading the lock: {line}"
        ran = subprocess.run(["bash", "-c", asked.group(1)], cwd=REPO, capture_output=True, text=True, check=True)
        assert ran.stdout.strip() == f"claude-agent-sdk=={held}", line
