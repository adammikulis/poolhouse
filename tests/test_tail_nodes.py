"""Two pool nodes reach each other over Poolhouse's own Tailscale node when one cannot dial the other (`tests/tailnet.rs` of the node).

Real: the library `tail_build.py` builds, two nodes with their own state and TLS listeners, Tailscale's test control server
and relay on loopback. No account, no installed Tailscale, no system network setting.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "app" / "poolhouse-tail"), str(ROOT / "scripts")]

import tail_build  # noqa: E402
import testnode  # noqa: E402

from poolhouse import provision  # noqa: E402

TARGET = {"darwin": "macos-arm64", "win32": "windows-amd64", "linux": "linux-amd64"}[sys.platform]


def build(work: Path) -> tuple[Path, Path]:
    """The library and the control server, from this tree; Go keeps its build cache between runs."""
    home = tail_build.default_home({}, testnode.account())
    go = tail_build.pinned(tail_build.GO, "go", home, provision.download_refusal)
    env = tail_build.environment(testnode.account_environment(), home, go, provision.download_refusal())
    program = str(go / "bin" / ("go.exe" if sys.platform == "win32" else "go"))
    control = work / ("testcontrol.exe" if sys.platform == "win32" else "testcontrol")
    library = work / tail_build.LIBRARIES[TARGET][2]
    for command, with_env in ((["build", "-o", str(control), "./testcontrol"], env),
                              (["build", "-buildmode=c-shared", "-o", str(library), "./cshared"],
                               tail_build.target_environment(env, TARGET, home, provision.download_refusal))):
        subprocess.run([program, *command], cwd=tail_build.HERE, env=with_env, check=True, timeout=900)
    notices = tail_build.notices_text(tail_build.linked_modules(program, with_env))  # every linked module has a licence to ship
    assert "Go standard library and runtime" in notices and "\ntailscale.com v" in notices
    return library, control


@pytest.mark.slow  # builds the library, a control server and the node's test
@pytest.mark.timeout(900, func_only=True)
def test_a_member_that_cannot_be_dialed_is_reached_over_the_tailnet(tmp_path):
    library, control_program = build(tmp_path)
    control = subprocess.Popen([str(control_program)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    try:
        said = control.stdout.readline()
        assert said, f"the control server ended with {control.wait(timeout=30)}"
        given = json.loads(said)
        shared = testnode.shared_build(ROOT / "app")
        subprocess.run([testnode.tool("cargo"), "test", "--locked", "-p", "poolhouse-node", "--test", "tailnet", "--", "--ignored"],
                       cwd=shared.staged, check=True, timeout=900,
                       env={**testnode.account_environment(), "CARGO_TARGET_DIR": str(shared.target),
                            "CARGO_BUILD_JOBS": str(testnode.build_jobs()), "POOLHOUSE_TEST_TAIL_LIBRARY": str(library),
                            "POOLHOUSE_TEST_TAIL_CONTROL": given["url"], "POOLHOUSE_TEST_TAIL_KEY": given["auth_key"]})
    finally:
        control.stdin.close()
        try:
            control.wait(timeout=20)
        except subprocess.TimeoutExpired:
            control.kill()
            control.wait()
