"""The installed-app proof removes no state, and runs only where Poolhouse has never been."""

import importlib.util
import os
import sys
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


class Reached(Exception):
    """The proof got as far as installing."""


def reached(*args):
    raise Reached


@pytest.fixture
def proof(tmp_path, monkeypatch):
    """packaging/windows_proof.py as a CI Windows runner runs it, with everything that would touch this machine replaced."""
    browser = types.ModuleType("playwright.sync_api")
    browser.Browser = browser.Error = browser.Page = browser.sync_playwright = Exception
    walked = types.ModuleType("smoke")
    walked.every_screen = walked.first_run = walked.watch = None
    for name, module in (("playwright", types.ModuleType("playwright")), ("playwright.sync_api", browser), ("smoke", walked)):
        monkeypatch.setitem(sys.modules, name, module)
    spec = importlib.util.spec_from_file_location("windows_proof_under_test", ROOT / "packaging/windows_proof.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    (bundle / "x-setup.exe").write_bytes(b"")
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(sys, "argv", ["windows_proof.py", str(bundle)])
    monkeypatch.setenv("CI", "true")
    for name in ("USERPROFILE", "HOME"):
        monkeypatch.setenv(name, str(tmp_path / "account"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))   # after the profile, which the test kit moves it with
    for name in ("PYTHONPATH", "POOLHOUSE_HOME"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(module, "STATE", tmp_path / "account" / ".poolhouse")
    module.ended = []
    monkeypatch.setattr(module, "end_what_runs_from", lambda *folders: module.ended.append(folders))
    for name in ("run", "install", "uninstall"):
        monkeypatch.setattr(module, name, reached)
    monkeypatch.setattr(module, "logs", lambda: None)
    return module


@pytest.mark.parametrize("already", ["account/.poolhouse", "local/Poolhouse"])
def test_a_machine_that_already_has_poolhouse_is_left_as_it_is(proof, tmp_path, already):
    kept = tmp_path / already / "kept"
    kept.parent.mkdir(parents=True)
    kept.write_text("mine")
    with pytest.raises(SystemExit, match="already here"):
        proof.main()
    assert kept.read_text() == "mine" and proof.ended == []


def test_a_clean_machine_ends_only_what_the_build_started_and_gives_the_app_a_persons_environment(proof, tmp_path, monkeypatch):
    earlier = tmp_path / "account" / ".poolhouse-build"
    monkeypatch.setenv("POOLHOUSE_HOME", str(earlier))
    with pytest.raises(Reached):
        proof.main()
    assert proof.ended == [(tmp_path.resolve() / "bundle", earlier)]
    assert "POOLHOUSE_HOME" not in os.environ


def test_the_release_build_keeps_the_earlier_windows_steps_state_out_of_the_accounts(proof):
    workflow = (ROOT / ".github/workflows/release-build.yml").read_text(encoding="utf-8")
    kept = f'echo "POOLHOUSE_HOME=$USERPROFILE/{proof.EARLIER}" >> "$GITHUB_ENV"'
    assert kept in workflow and workflow.index(kept) < workflow.index("python packaging/build.py --bundle")
