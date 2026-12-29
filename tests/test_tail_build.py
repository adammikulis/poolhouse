"""The Tailscale library's build: what Go runs with and what may be fetched. Nothing is downloaded and nothing is built."""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "app" / "poolhouse-tail")]

import tail_build  # noqa: E402


def test_go_runs_apart_from_the_persons_settings(tmp_path):
    person = {"PATH": "/usr/bin", "HOME": "/home/x", "GOPATH": "/home/x/go", "GOFLAGS": "-mod=mod", "CGO_CFLAGS": "-O0",
              "TS_AUTHKEY": "tskey-x", "HTTPS_PROXY": "http://proxy"}
    got = tail_build.environment(person, tmp_path, tmp_path / "go", "")
    assert "TS_AUTHKEY" not in got and "CGO_CFLAGS" not in got
    assert got["HTTPS_PROXY"] == "http://proxy"
    for name in ("HOME", "GOPATH", "GOCACHE", "GOMODCACHE"):
        assert Path(got[name]).is_relative_to(tmp_path), name
    assert (got["GOENV"], got["GOTOOLCHAIN"]) == ("off", "local")
    assert "GOPROXY" not in got


def test_go_asks_git_nothing_about_the_checkout_it_builds(tmp_path):
    """Go runs with a HOME of its own, so git refuses a checkout another account owns and the build ends at "error obtaining VCS
    status"."""
    got = tail_build.environment({}, tmp_path, tmp_path / "go", "")
    assert "-buildvcs=false" in got["GOFLAGS"].split()


def test_no_module_is_fetched_when_downloads_are_off(tmp_path):
    got = tail_build.environment({}, tmp_path, tmp_path / "go", "this device's download source is LAN only")
    assert got["GOPROXY"] == got["GOSUMDB"] == "off"


def test_a_missing_toolchain_is_not_fetched_when_downloads_are_off(tmp_path):
    with pytest.raises(tail_build.tools.Missing, match="switched off"):
        tail_build.pinned(tail_build.GO, "go", tmp_path, lambda: "downloads are switched off")
    assert not (tmp_path / "downloads").exists()


def test_the_pinned_go_is_the_one_the_module_names():
    module = (ROOT / "app" / "poolhouse-tail" / "go.mod").read_text(encoding="utf-8")
    assert f"\ngo {tail_build.GO_VERSION}\n" in module


def test_the_notices_carry_every_linked_licence_and_refuse_a_module_without_one(tmp_path):
    (tmp_path / "with").mkdir()
    (tmp_path / "with" / "LICENSE").write_text("Redistribution is permitted.", encoding="utf-8")
    (tmp_path / "without").mkdir()
    said = tail_build.notices_text([("example.org/with", "v1.0.0", tmp_path / "with")])
    assert "example.org/with v1.0.0" in said and "Redistribution is permitted." in said
    with pytest.raises(tail_build.tools.Missing, match="no licence"):
        tail_build.notices_text([("example.org/without", "v1.0.0", tmp_path / "without")])



def test_this_computers_library_and_notices_go_into_the_folder_named(tmp_path, monkeypatch):
    """`host --out`, which the app's build and a source install ask for without knowing the target's name."""
    built = []

    def go(argv, **kwargs):
        library = Path(argv[argv.index("-o") + 1])
        library.parent.mkdir(parents=True, exist_ok=True)
        library.write_bytes(b"not built: the test stands in for Go")
        built.append(library)
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(tail_build, "pinned", lambda *args: tmp_path / "go")
    monkeypatch.setattr(tail_build, "target_environment", lambda env, *args: env)
    monkeypatch.setattr(tail_build, "linked_modules", lambda *args: [])
    monkeypatch.setattr(tail_build.subprocess, "run", go)
    out = tmp_path / "out"
    assert tail_build.main(["host", "--out", str(out), "--home", str(tmp_path / "home")]) == 0
    name = {"win32": "poolhousetail.dll", "darwin": "libpoolhousetail.dylib"}.get(sys.platform, "libpoolhousetail.so")
    assert built == [out.resolve() / name] and (out / "NOTICES.txt").is_file()
