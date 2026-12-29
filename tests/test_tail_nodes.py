"""Two device processes reach each other over Poolhouse's own Tailscale node, loaded by the Rust node's code.

Real: the library `tail_build.py` builds, the Rust bindings, two processes with their own state, Tailscale's test control server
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


def build(work: Path) -> tuple[Path, Path, Path]:
    """The library, the control server and the probe, from this tree; Go and cargo keep their build caches between runs."""
    home = tail_build.default_home({}, testnode.account())
    go = tail_build.pinned(tail_build.GO, "go", home, provision.download_refusal)
    env = tail_build.environment(testnode.account_environment(), home, go, provision.download_refusal())
    program = str(go / "bin" / ("go.exe" if sys.platform == "win32" else "go"))
    suffix = ".exe" if sys.platform == "win32" else ""
    control = work / f"testcontrol{suffix}"
    library = work / tail_build.LIBRARIES[TARGET][2]
    for command, with_env in ((["build", "-o", str(control), "./testcontrol"], env),
                              (["build", "-buildmode=c-shared", "-o", str(library), "./cshared"],
                               tail_build.target_environment(env, TARGET, home, provision.download_refusal))):
        subprocess.run([program, *command], cwd=tail_build.HERE, env=with_env, check=True, timeout=900)
    shared = testnode.shared_build(ROOT / "app")
    subprocess.run([testnode.tool("cargo"), "build", "--locked", "-p", "poolhouse-node", "--example", "tail_probe"],
                   cwd=shared.staged, check=True, timeout=900,
                   env={**testnode.account_environment(), "CARGO_TARGET_DIR": str(shared.target),
                        "CARGO_BUILD_JOBS": str(testnode.build_jobs())})
    return library, control, shared.target / "debug" / "examples" / f"tail_probe{suffix}"


def line(process: subprocess.Popen) -> dict:
    said = process.stdout.readline()
    assert said, f"{process.args[0]} ended with {process.wait(timeout=30)}"
    return json.loads(said)


@pytest.mark.slow  # builds the library, a control server and the probe
@pytest.mark.timeout(900, func_only=True)
def test_two_nodes_reach_each_other_over_the_embedded_transport(tmp_path):
    library, control_program, probe = build(tmp_path)
    started: list[subprocess.Popen] = []

    def start(*command) -> subprocess.Popen:
        process = subprocess.Popen([str(part) for part in command], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        started.append(process)
        return process

    try:
        control = line(start(control_program))

        def device(name: str, role: str) -> subprocess.Popen:
            return start(probe, library, tmp_path / name, name, control["url"], control["auth_key"], role)

        home = device("home", "listen")
        at = line(home)["address"]
        phone = device("phone", at)
        answered = line(phone)
        arrived = line(home)
        assert (answered["heard"], arrived["heard"]) == ("world", "hello")
        assert arrived["caller"] == "poolhouse-phone"
        assert answered["address"] != at
        assert phone.wait(timeout=30) == 0
    finally:
        for process in reversed(started):
            process.stdin.close()
            try:
                process.wait(timeout=20)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
