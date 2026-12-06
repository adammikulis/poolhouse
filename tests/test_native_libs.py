"""The OpenSSL 3 DLLs the ladybug Windows wheel imports and does not carry are put where Windows looks (`poolhouse.native_libs`)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from poolhouse import home, native_libs, provision

DLLS = native_libs.NEEDS["ladybug"]


@pytest.fixture
def added(monkeypatch, tmp_path):
    """`os.add_dll_directory` (Windows only) recorded; the state root is a scratch folder."""
    seen: list[str] = []
    monkeypatch.setattr(os, "add_dll_directory", lambda path: seen.append(path) or path, raising=False)
    monkeypatch.setenv(home.ROOT_ENV, str(tmp_path / "state"))
    monkeypatch.setattr(native_libs, "_ADDED", {})
    return seen


def _install(root: Path, *parts: str) -> Path:
    folder = root.joinpath(*parts)
    folder.mkdir(parents=True)
    for dll in DLLS:
        (folder / dll).write_bytes(b"MZ")
    return folder


def _python(root: Path) -> Path:
    """A Python prefix as python.org builds it: OpenSSL 3 named without the -x64 suffix, in DLLs."""
    folder = root / "DLLs"
    folder.mkdir(parents=True)
    (folder / "libcrypto-3.dll").write_bytes(b"MZ crypto")
    (folder / "libssl-3.dll").write_bytes(b"MZ ssl")
    return root


def test_the_wheel_imports_the_x64_names():
    assert DLLS == ("libcrypto-3-x64.dll", "libssl-3-x64.dll")


def test_nothing_is_done_off_windows_or_for_a_module_without_needs(added, tmp_path):
    assert native_libs.prepare("ladybug", platform="darwin") is None
    assert native_libs.prepare("numpy", platform="win32") is None
    assert added == []


def test_an_openssl_already_installed_is_used_and_nothing_is_copied(added, tmp_path):
    installed = _install(tmp_path / "programs", "OpenSSL-Win64", "bin")
    got = native_libs.prepare("ladybug", platform="win32", roots=(tmp_path / "programs",), prefix=tmp_path / "no-python")
    assert got == installed and added == [str(installed)]
    assert not (tmp_path / "state").exists()


def test_git_for_windows_carries_them_too(tmp_path):
    installed = _install(tmp_path / "programs", "Git", "ucrt64", "bin")
    assert native_libs.directory(DLLS, roots=(tmp_path / "programs",)) == installed


def test_a_folder_with_only_one_of_the_two_is_not_enough(tmp_path):
    half = tmp_path / "programs" / "OpenSSL" / "bin"
    half.mkdir(parents=True)
    (half / DLLS[0]).write_bytes(b"MZ")
    assert native_libs.directory(DLLS, roots=(tmp_path / "programs",)) is None


def test_with_no_openssl_installed_pythons_own_is_copied_under_the_names_the_wheel_imports(added, tmp_path):
    prefix = _python(tmp_path / "python")
    got = native_libs.prepare("ladybug", platform="win32", roots=(tmp_path / "none",), prefix=prefix)
    assert got == home.state("runtime", "openssl") and added == [str(got)]
    assert (got / "libcrypto-3-x64.dll").read_bytes() == b"MZ crypto"
    assert (got / "libssl-3-x64.dll").read_bytes() == b"MZ ssl"
    assert (got / "libcrypto-3.dll").read_bytes() == b"MZ crypto"   # libssl imports libcrypto by Python's own name
    assert sorted(p.name for p in got.iterdir()) == ["libcrypto-3-x64.dll", "libcrypto-3.dll", "libssl-3-x64.dll", "libssl-3.dll"]   # no temporary left


def test_the_copy_follows_a_python_that_changed_its_openssl(added, tmp_path):
    prefix = _python(tmp_path / "python")
    got = native_libs.python_copy(prefix=prefix)
    (prefix / "DLLs" / "libssl-3.dll").write_bytes(b"MZ a newer and longer ssl")
    native_libs.python_copy(prefix=prefix)
    assert (got / "libssl-3-x64.dll").read_bytes() == b"MZ a newer and longer ssl"


def test_a_python_without_openssl_and_no_install_is_told_why(added, tmp_path):
    with pytest.raises(OSError, match=r"no libcrypto-3\.dll"):
        native_libs.prepare("ladybug", platform="win32", roots=(tmp_path / "none",), prefix=tmp_path / "bare")


def test_importing_through_provision_prepares_the_module_first(monkeypatch):
    asked: list[str] = []
    monkeypatch.setattr(native_libs, "prepare", lambda name, **_: asked.append(name))
    assert provision.module("json", "store").__name__ == "json"   # a module that is always here: nothing is installed
    assert asked == ["json"]
