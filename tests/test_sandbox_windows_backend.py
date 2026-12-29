"""The Windows box: this computer's sandbox on native Windows, which never takes a protection it does not give.

The first tests run on every platform: the backend is a plain object and the selection reads ``sys.platform``. The rest make a real box.
"""

from __future__ import annotations

import os
import site
import subprocess
import sys
import textwrap
from dataclasses import replace
from pathlib import Path

import pytest

from poolhouse import sandbox
from poolhouse.isolation.profile import base_python
from poolhouse.sandbox import Net, Policy, SandboxUnavailable, run, windows


def test_the_windows_box_is_there_on_windows_alone_and_does_not_claim_to_confine_the_network(monkeypatch):
    held = windows.Windows()
    assert not held.confines_network
    monkeypatch.setattr(sys, "platform", "linux")
    assert not held.available().ok
    monkeypatch.setattr(sys, "platform", "win32")
    assert held.available().ok


def test_a_policy_that_asks_for_a_network_the_box_cannot_give_starts_nothing(tmp_path):
    marker = tmp_path / "ran"
    held = Policy("windows", read=(str(tmp_path),), write=(str(tmp_path),), exec=(os.path.realpath(sys.executable),), env={})
    with pytest.raises(SandboxUnavailable, match=r"does not confine the network|only on Windows"):
        run([os.path.realpath(sys.executable), "-c", f"open({str(marker)!r}, 'w')"], held, via=windows.Windows())
    assert not marker.exists()
    assert "network" in windows.Windows().unable(held) and not windows.Windows().unable(replace(held, net=Net.host()))


ATTEMPTS = """
import os, sys
from pathlib import Path
for each in sys.argv[1:]:
    try:
        print(Path(each).read_text())
    except OSError:
        print("refused")
    try:
        Path(each).write_text("changed")
        print("written")
    except OSError:
        print("refused")
"""


def boxed(tmp_path, paths, script=ATTEMPTS, **policy):
    """What a real box, reading ``policy`` and writing ``work``, could read and write of each of ``paths``; ``script`` is what it tries instead."""
    work = tmp_path / "work"
    work.mkdir(exist_ok=True)
    system = os.environ["SYSTEMROOT"]
    env = {"SystemRoot": system, "PATH": str(Path(system) / "System32"), **dict.fromkeys(("TEMP", "TMP", "USERPROFILE", "APPDATA", "LOCALAPPDATA"), str(work))}
    reads = (os.path.realpath(sys.base_prefix), *policy.pop("read", ()))
    held = Policy("windows", read=reads, write=(str(work), *policy.pop("write", ())), exec=(base_python(),), env=env, net=Net.host(),
                  identity=windows.new_sid(), **policy)
    done = run([base_python(), "-I", "-c", textwrap.dedent(script), *map(str, paths)], held, cwd=str(work), diagnose="never")
    assert done.returncode == 0, done.stderr
    return done.stdout.split()


@pytest.mark.skipif(sys.platform != "win32", reason="the Windows box")
def test_a_box_reads_a_sealed_folder_only_where_its_policy_reads_it(tmp_path):
    state = tmp_path / "state"
    (state / "tool").mkdir(parents=True)
    (state / "tool" / "program").write_text("tool")
    (state / "key").write_text("secret")
    windows.seal(state)
    (state / "later").write_text("secret")
    said = boxed(tmp_path, (state / "tool" / "program", state / "key", state / "later"), read=(str(state / "tool"),))
    assert said == ["tool", "refused", "refused", "refused", "refused", "refused"]
    assert (state / "key").read_text() == "secret"


@pytest.mark.skipif(sys.platform != "win32", reason="the Windows box")
def test_a_frozen_folder_and_what_is_in_it_are_read_and_never_changed_and_its_neighbours_are_written(tmp_path):
    tree = tmp_path / "tree"
    (tree / "keep" / "deeper").mkdir(parents=True)
    (tree / "keep" / "deeper" / "rule").write_text("rule")
    (tree / "free").write_text("free")
    said = boxed(tmp_path, (tree / "keep" / "deeper" / "rule", tree / "keep" / "new", tree / "free"), write=(str(tree),),
                 deny_write=(str(tree / "keep"),))
    assert said == ["rule", "refused", "refused", "refused", "free", "written"]


SHED = """
import site, sys
from pathlib import Path
site.addsitedir(sys.argv[1])
import win32api, win32security as security
mine = security.OpenProcessToken(win32api.GetCurrentProcess(), 0xF)
account = security.GetTokenInformation(mine, security.TokenUser)[0]
security.ImpersonateLoggedOnUser(security.CreateRestrictedToken(mine, 0x1, [], [], [(account, 0)]))
rule = Path(sys.argv[2])
for attempt in (lambda: rule.write_text("changed"), rule.unlink, lambda: rule.parent.rename(rule.parent.with_name("moved"))):
    try:
        attempt()
        print("done")
    except OSError:
        print("refused")
"""


@pytest.mark.skipif(sys.platform != "win32", reason="the Windows box")
def test_a_box_that_leaves_its_own_identity_out_of_a_token_still_changes_no_frozen_file_and_moves_no_folder_above_it(tmp_path):
    tree = tmp_path / "tree"
    (tree / "above").mkdir(parents=True)
    (tree / "above" / "rule").write_text("rule")
    packages = next(each for each in site.getsitepackages() if each.endswith("site-packages"))
    said = boxed(tmp_path, (packages, tree / "above" / "rule"), script=SHED, write=(str(tree),), deny_write=(str(tree / "above" / "rule"),))
    assert said == ["refused", "refused", "refused"]
    assert (tree / "above" / "rule").read_text() == "rule"


@pytest.mark.skipif(sys.platform != "win32", reason="the Windows box")
def test_a_process_of_a_box_knows_it_is_confined(tmp_path):
    told = str(Path(windows.__file__).with_name("confinement.py"))   # read as a file: the box's Python has none of the library's packages
    said = boxed(tmp_path, (told,), script="""
        import runpy, sys
        print(runpy.run_path(sys.argv[1])["confined"]())
        """)
    assert said == ["True"]


HOSTILE_BOXES = ("", "not json", "null", "[]", "{}", '{"sid": "S-1-5-21-1-2-3-4"}', '{"sid": "no sid", "stop": "no event", "launcher": 0}')
"""Descriptions of a box that the program starting one must run nothing for: no JSON, the wrong shape, a part missing, parts that name nothing."""


@pytest.mark.skipif(sys.platform != "win32", reason="the Windows box")
@pytest.mark.parametrize("described", HOSTILE_BOXES)
def test_the_program_that_starts_a_box_runs_nothing_for_a_box_it_cannot_make(tmp_path, described):
    marker = tmp_path / "ran"
    done = subprocess.run([sys.executable, "-I", windows.START, described, base_python(), "-I", "-c", f"open({str(marker)!r}, 'w')"],
                          capture_output=True, text=True, timeout=60, check=False)
    assert done.returncode == 125 and "could not be boxed" in done.stderr, done.stderr
    assert not marker.exists()


@pytest.mark.parametrize(("platform", "expected"), [("darwin", "seatbelt"), ("linux", "bubblewrap"), ("win32", "windows")])
def test_each_platform_gets_its_own_backend(monkeypatch, platform, expected):
    monkeypatch.setattr(sys, "platform", platform)
    assert sandbox.backend().name == expected
