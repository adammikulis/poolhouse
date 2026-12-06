"""The OpenSSL 3 DLLs the ladybug Windows wheel imports and does not carry are put where Windows looks (`poolhouse.native_libs`)."""

from __future__ import annotations

import dataclasses
import hashlib
import io
import os
import zipfile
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


def test_the_pin_names_the_dlls_the_wheel_imports():
    assert DLLS == ("libcrypto-3-x64.dll", "libssl-3-x64.dll")
    assert len(native_libs.OPENSSL.sha256) == 64 and native_libs.OPENSSL.url.startswith("https://")


def test_nothing_is_done_off_windows_or_for_a_module_without_needs(added, tmp_path):
    assert native_libs.prepare("ladybug", platform="darwin") is None
    assert native_libs.prepare("numpy", platform="win32") is None
    assert added == []


def test_an_openssl_already_installed_is_used_and_nothing_is_fetched(added, tmp_path):
    installed = _install(tmp_path / "programs", "OpenSSL-Win64", "bin")

    def refuse(pin, dest):
        raise AssertionError("an installed OpenSSL means no download")

    got = native_libs.prepare("ladybug", platform="win32", roots=(tmp_path / "programs",), fetch=refuse)
    assert got == installed and added == [str(installed)]


def test_git_for_windows_carries_them_too(added, tmp_path):
    installed = _install(tmp_path / "programs", "Git", "ucrt64", "bin")
    assert native_libs.directory(DLLS, roots=(tmp_path / "programs",)) == installed


def test_a_folder_with_only_one_of_the_two_is_not_enough(added, tmp_path):
    half = tmp_path / "programs" / "OpenSSL" / "bin"
    half.mkdir(parents=True)
    (half / DLLS[0]).write_bytes(b"MZ")
    assert native_libs.directory(DLLS, roots=(tmp_path / "programs",)) is None


def _zip_of_the_pin(monkeypatch) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zf:
        for member in native_libs.OPENSSL.members:
            zf.writestr(member, b"MZ " + member.encode())
    data = buffer.getvalue()
    pin = dataclasses.replace(native_libs.OPENSSL, sha256=hashlib.sha256(data).hexdigest(), size=len(data))
    monkeypatch.setattr(native_libs, "OPENSSL", pin)
    return data


def test_with_no_openssl_the_pinned_build_is_fetched_once_and_kept(added, tmp_path, monkeypatch):
    data = _zip_of_the_pin(monkeypatch)
    calls: list[str] = []

    def fetch(pin, dest):
        calls.append(pin.url)
        dest.write_bytes(data)

    nowhere = (tmp_path / "empty",)
    got = native_libs.prepare("ladybug", platform="win32", roots=nowhere, fetch=fetch)
    assert got == home.state("runtime", native_libs.OPENSSL.name) and added == [str(got)]
    assert sorted(p.name for p in got.iterdir()) == sorted(DLLS)   # the zip itself is not left behind
    native_libs._ADDED.clear()
    assert native_libs.prepare("ladybug", platform="win32", roots=nowhere, fetch=fetch) == got
    assert len(calls) == 1


def test_a_fetched_file_that_is_not_the_pinned_one_is_refused_and_leaves_nothing(added, tmp_path):
    def fetch(pin, dest):
        dest.write_bytes(b"not the zip")

    with pytest.raises(OSError, match="not the pinned one"):
        native_libs.prepare("ladybug", platform="win32", roots=(tmp_path / "empty",), fetch=fetch)
    folder = home.state("runtime", native_libs.OPENSSL.name)
    assert not any(folder.iterdir())


def test_importing_ladybug_through_provision_prepares_it_first(monkeypatch):
    asked: list[str] = []
    monkeypatch.setattr(native_libs, "prepare", lambda name, **_: asked.append(name))
    assert provision.module("json", "store").__name__ == "json"   # a module that is always here: nothing is installed
    assert asked == ["json"]
