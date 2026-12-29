"""The release build refuses a bundle whose Tailscale library is absent or does not load, or that ships without its licence notices.

The bundle's programs are stand-ins here: what is checked is that each one is asked and that a bad answer ends the build.
"""

import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def check(monkeypatch):
    spec = importlib.util.spec_from_file_location("bundle_check_under_test", ROOT / "packaging/bundle_check.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module.sys, "platform", "win32")
    return module


def bundle(tmp_path: Path, *programs: str) -> Path:
    for name in programs:
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text("tailscale.com v1 BSD 3-Clause", encoding="utf-8")
    return tmp_path


def answers(check, monkeypatch, code: int) -> list:
    asked = []

    def run(argv, **kwargs):
        asked.append(argv)
        return SimpleNamespace(returncode=code, stdout="tailnet: loads", stderr="tailnet: the library did not load")

    monkeypatch.setattr(check.subprocess, "run", run)
    return asked


def test_a_library_that_does_not_load_ends_the_build(check, tmp_path, monkeypatch):
    made = bundle(tmp_path, "poolhouse-headless.exe", "tailscale-notices.txt")
    asked = answers(check, monkeypatch, 1)
    with pytest.raises(SystemExit, match="did not load"):
        check.main([str(made)])
    assert asked == [[str(made / "poolhouse-headless.exe"), "-m", "poolhouse.pool_tailscale"]]


@pytest.mark.parametrize("present", [("tailscale-notices.txt",), ("poolhouse-headless.exe",)])
def test_a_bundle_missing_its_program_or_notices_ends_the_build(present, check, tmp_path, monkeypatch):
    answers(check, monkeypatch, 0)
    with pytest.raises(SystemExit, match="is missing"):
        check.main([str(bundle(tmp_path, *present))])


def test_the_mac_app_is_asked_as_well_as_the_program_beside_it(check, tmp_path, monkeypatch):
    monkeypatch.setattr(check.sys, "platform", "darwin")
    inside = "Poolhouse.app/Contents"
    made = bundle(tmp_path, "poolhouse-headless", "tailscale-notices.txt", f"{inside}/MacOS/poolhouse-headless",
                  f"{inside}/Resources/tailscale-notices.txt")
    asked = answers(check, monkeypatch, 0)
    assert check.main([str(made)]) == 0
    assert [Path(argv[0]).relative_to(made).as_posix() for argv in asked] == ["poolhouse-headless", f"{inside}/MacOS/poolhouse-headless"]


def test_the_linux_appimage_is_unpacked_and_its_program_asked(check, tmp_path, monkeypatch):
    monkeypatch.setattr(check.sys, "platform", "linux")
    made = bundle(tmp_path, "poolhouse-headless", "tailscale-notices.txt", "Poolhouse.AppImage")
    asked = []

    def run(argv, **kwargs):
        asked.append(argv)
        if argv[1:] == ["--appimage-extract"]:
            unpacked = Path(kwargs["cwd"]) / "squashfs-root" / "usr"
            for name in ("bin/poolhouse-headless", "lib/Poolhouse/tailscale-notices.txt"):
                (unpacked / name).parent.mkdir(parents=True, exist_ok=True)
                (unpacked / name).write_text("tailscale.com v1", encoding="utf-8")
        return SimpleNamespace(returncode=0, stdout="tailnet: loads", stderr="")

    monkeypatch.setattr(check.subprocess, "run", run)
    assert check.main([str(made)]) == 0
    assert [Path(argv[0]).name for argv in asked] == ["poolhouse-headless", "Poolhouse.AppImage", "poolhouse-headless"]
    assert sys.platform == "linux"  # the fixture's stand-in, undone after the test


def test_the_release_build_checks_the_bundle_of_every_system():
    workflow = (ROOT / ".github/workflows/release-build.yml").read_text(encoding="utf-8")
    step = workflow.split("- name: the bundle's Tailscale library loads")[1].split("- ")[0]
    assert "python packaging/bundle_check.py dist/bundle" in step and "if:" not in step
    assert workflow.index("python packaging/build.py --bundle") < workflow.index("bundle_check.py")
