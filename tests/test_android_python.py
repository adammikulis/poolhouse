"""The desktop service also runs on a phone, under CPython for Android, which leaves out some of the standard library."""
from __future__ import annotations

import ast
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from poolhouse import accountroots, home, keystore, provision

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "src" / "poolhouse"
ABSENT = {"grp"}
"""Standard modules CPython for Android does not have."""


def _at_import(body: list[ast.stmt]) -> list[str]:
    """The modules imported by the statements that run when a module is imported: functions are left out, `if` and `try` blocks are not."""
    names: list[str] = []
    for node in body:
        if isinstance(node, ast.Import):
            names += [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            names.append(node.module or "")
        elif isinstance(node, (ast.If, ast.Try, ast.With, ast.ClassDef)):
            names += _at_import(node.body + getattr(node, "orelse", []))
    return names


def test_no_module_needs_at_import_what_android_lacks():
    found = [f"{path.relative_to(SOURCE).as_posix()}: {name}" for path in sorted(SOURCE.rglob("*.py"))
             for name in _at_import(ast.parse(path.read_text(encoding="utf-8")).body) if name in ABSENT]
    assert found == []


KERNEL_CALLS = ("files.py", "unix_socket.py", "node_health.py")
"""Modules of the phone's daemon that make calls of the Linux kernel: moving a file without replacing one, and who is at a local socket."""


def test_the_kernel_calls_of_linux_are_made_on_android_too():
    """Python calls a phone's system `android`, never `linux`."""
    found = []
    for name in KERNEL_CALLS:
        for node in ast.walk(ast.parse((SOURCE / name).read_text(encoding="utf-8"))):
            said = ast.unparse(node) if isinstance(node, (ast.Compare, ast.Call)) else ""
            if ("sys.platform ==" in said or "sys.platform.startswith" in said) and "linux" in said and "android" not in said:
                found.append(f"{name}: {said}")
    assert found == []


def test_the_home_of_a_phone_is_the_folder_its_app_names(tmp_path, monkeypatch):
    monkeypatch.setattr(accountroots.sys, "platform", "android")
    monkeypatch.setenv("HOME", str(tmp_path))
    assert accountroots.account_home() == tmp_path.resolve()


def test_a_machine_id_is_minted_where_android_refuses_hard_links(tmp_path, monkeypatch):
    def refused(*_args, **_kwargs):
        raise PermissionError("Android refuses an app a hard link")

    monkeypatch.setenv("POOLHOUSE_HOME", str(tmp_path))
    monkeypatch.setattr(os, "link", refused)
    first = home.machine_id()
    assert len(first) == 16 and home.machine_id() == first
    assert [path.name for path in tmp_path.iterdir()] == ["machine-id"], "no draft is left beside it"


def test_the_phone_keystore_answers_the_master_key_the_app_unwrapped_and_nothing_else(tmp_path, monkeypatch):
    keyring = pytest.importorskip("keyring")
    from keyring.errors import PasswordSetError

    monkeypatch.setenv("POOLHOUSE_HOME", str(tmp_path))
    held = keyring.get_keyring()
    try:
        keys = {}
        for master in (b"\x01" * 32, b"\x02" * 32):
            with monkeypatch.context() as phone:
                phone.setattr(sys, "platform", "android")
                keystore.hold_app_master(master)
            ks = keystore.Keystore(directory=tmp_path / master[:1].hex())
            assert ks.available()
            keys[master] = ks.subkey("pool", "owner")
            sealed = ks.wrap("pool", "owner", b"the owner key")
            assert ks.unwrap("pool", "owner", sealed) == b"the owner key"
            assert not ks.created, "the app makes the key, never the daemon"
        assert len(set(keys.values())) == 2
        assert keyring.get_password("another-service", "master/me") is None
        with pytest.raises(PasswordSetError):
            keyring.set_password("poolhouse", "master/me", "v1:x")
    finally:
        keyring.set_keyring(held)


def test_a_library_the_phone_does_not_carry_is_said_plainly(monkeypatch):
    monkeypatch.setattr(provision.sys, "platform", "android")
    with pytest.raises(provision.Unavailable, match="a phone does not include ladybug_that_no_computer_has") as refused:
        provision.ensure("studio", "ladybug_that_no_computer_has")
    assert refused.value.name == "ladybug_that_no_computer_has"
    assert "on a phone" in provision.refusal()


def test_the_phones_daemon_imports_nothing_from_the_folder_it_starts_in(tmp_path):
    """`-m` puts the working folder first on the path: a file there named like a module would be run as part of the daemon."""
    service = ROOT / "app/android/phone/src/main/kotlin/app/poolhouse/phone/bridge/NodeService.kt"
    words = re.search(r'libpoolhouse_python\.so",(.*?)"-m", "poolhouse\.cli\.daemon"', service.read_text(encoding="utf-8"), re.S)
    flags = re.findall(r'"(-\w)"', words.group(1))
    (tmp_path / "left_by_another.py").write_text("print('imported')\n", encoding="utf-8")
    ran = subprocess.run([sys.executable, *flags, "-m", "left_by_another"], cwd=tmp_path, capture_output=True, text=True, check=False)
    assert ran.returncode != 0 and "No module named left_by_another" in ran.stderr, (flags, ran.stdout, ran.stderr)
