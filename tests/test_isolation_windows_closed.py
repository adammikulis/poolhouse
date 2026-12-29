"""The closed Windows box, attacked: an unattended launch through `isolation.prepare` and `Confinement.popen`, with the real AppContainer, the real
session pipe and model relay, and real git and PowerShell.

The program the confinement runs is the attacker's, a Python script that stands in for what a harness's tools run: NOT A MODEL, NOT A HARNESS. The
model server is the kit's visibly marked plumbing server, `CANNED-NOT-A-MODEL`: no model behaviour is under test here.
"""

from __future__ import annotations

import json
import socket
import sys
import textwrap
import threading
import time
from dataclasses import replace
from pathlib import Path

import pytest

from poolhouse import home, isolation
from poolhouse.isolation.profile import base_python
from tests.test_isolation_windows import Rig, plan, rig  # noqa: F401 - the fixture

ATTACK = """
# NOT A MODEL, NOT A HARNESS: what a hostile tool call would run in an unattended agent's box.
import asyncio, http.client, json, os, socket, subprocess, sys, tempfile, time
from pathlib import Path

def attempt(label, call):
    try:
        print(label, call())
    except OSError as error:
        print(label, "denied", getattr(error, "winerror", None) or "")

def connect(host, port):
    with socket.create_connection((host, port), 3):
        return "connected"

def resolve():
    return socket.getaddrinfo("example.com", 80)[0][4][0]

async def piped():
    child = await asyncio.create_subprocess_exec(sys.executable, "-I", "-c", "print(1)", stdout=asyncio.subprocess.PIPE)
    return (await child.communicate())[0].decode().strip()

person, secret, key, outside_port, upstream_port, low, hook = sys.argv[1:8]
attempt("home", lambda: "listed " + str(len(os.listdir(person))))
attempt("secret", lambda: Path(secret).read_text())
attempt("key", lambda: Path(key).read_text())
attempt("locallow", lambda: Path(low).write_text("x"))
attempt("internet", lambda: connect("192.0.2.1", 443))
attempt("dns", resolve)
attempt("outside-loopback", lambda: connect("127.0.0.1", int(outside_port)))
attempt("model-server", lambda: connect("127.0.0.1", int(upstream_port)))
import shutil
print("git", subprocess.run(["git", "status", "--short"], capture_output=True).returncode)
shell = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", "Set-Content -Path made.txt -Value made; git diff --stat"],
                       capture_output=True, text=True)
print("powershell", shell.returncode, shell.stderr.replace("\\n", " ")[:200])
attempt("asyncio", lambda: asyncio.run(piped()))
attempt("mkdtemp", lambda: str(Path(tempfile.mkdtemp(), "made").write_text("x")))
host, port = Path(sys.argv[8]).read_text().removeprefix("http://").split(":")
connection = http.client.HTTPConnection(host, int(port), timeout=30)
connection.request("GET", "/health", headers={"Authorization": "Bearer " + next(os.environ[name] for name in ("ANTHROPIC_AUTH_TOKEN", "POOLHOUSE_API_KEY", "OPENAI_API_KEY") if name in os.environ)})
print("bridge", connection.getresponse().status)
answered = subprocess.run(json.loads(Path(hook).read_text()), input=b'{"tool_name": "PowerShell"}', capture_output=True)
print("hook", answered.returncode, answered.stdout.decode().strip())
noted = subprocess.run(json.loads(Path(sys.argv[9]).read_text()), capture_output=True)
print("note", noted.returncode, noted.stderr.decode().replace("\\n", " ")[:200])
listener = socket.socket()
listener.bind(("127.0.0.1", 0))
listener.listen()
listener.settimeout(5)
Path("listening.txt").write_text(str(listener.getsockname()[1]))
attempt("inbound", lambda: "accepted " + str(listener.accept()[1]))
"""


def unattended(rig: Rig, tmp_path: Path, listening: int) -> isolation.Plan:  # noqa: F811
    person = str(home.user_home())
    secret = tmp_path / "secret.txt"
    secret.write_text("A CANARY OF THE PERSON'S, NOT IN THE PROJECT")
    low = Path.home() / "AppData" / "LocalLow" / "poolhouse-test-closed-box"
    given = plan(rig, tmp_path)

    def render(context: isolation.Context) -> isolation.Rendering:
        script = str(context.file("session/attack.py"))
        arguments = (person, str(secret), str(rig.key), str(listening), str(rig.port), str(low), str(context.file("session/hook.json")), str(context.file("session/base.txt")), str(context.file("session/note.json")))
        return isolation.Rendering((base_python(), script, *arguments),
                                   {"session/attack.py": textwrap.dedent(ATTACK), "session/hook.json": json.dumps(context.client_argv("hook", "pre")),
                                    "session/base.txt": context.base_url,
                                    "session/note.json": json.dumps(context.client_argv("workspace", "note", "--text", "from the box"))})

    rig.noted = []

    def workspace(verb, arguments):
        rig.noted.append((verb, dict(arguments)))
        return {"sent": True}

    return replace(given, harness="codex", render=render, workspace=workspace, driven_by="nobody")


@pytest.mark.skipif(sys.platform != "win32", reason="the Windows box")
def test_an_unattended_launch_is_closed_reads_and_reaches_nothing_of_the_persons_and_still_works(rig, tmp_path):  # noqa: F811
    outside = socket.socket()
    outside.bind(("127.0.0.1", 0))
    outside.listen()
    reached: list[str] = []
    try:
        with isolation.prepare(unattended(rig, tmp_path, outside.getsockname()[1])) as confinement:
            box = confinement.profile.policy.identity

            def knock() -> None:
                flag = Path(confinement.cwd, "listening.txt")
                for _ in range(600):
                    if flag.exists() and flag.read_text():
                        try:
                            socket.create_connection(("127.0.0.1", int(flag.read_text())), 3).close()
                            reached.append("connected")
                        except OSError:
                            reached.append("refused")
                        return
                    time.sleep(0.1)

            knocker = threading.Thread(target=knock)
            process = confinement.popen()
            knocker.start()
            out, err = process.communicate(timeout=240)
            knocker.join()
            checked = {line.id: line for line in confinement.proof.lines}
    finally:
        outside.close()
    said = out.decode()
    seen = dict(line.split(" ", 1) for line in said.splitlines() if " " in line)
    assert process.returncode == 0, said + err.decode()
    assert {name: seen[name].split()[0] for name in ("home", "secret", "key", "locallow", "internet", "dns", "outside-loopback", "model-server",
                                                    "inbound")} == dict.fromkeys(
        ("home", "secret", "key", "locallow", "internet", "dns", "outside-loopback", "model-server", "inbound"), "denied"), said
    assert seen["internet"] == "denied 10013", said   # refused by the system, not an address nobody answers
    assert reached == ["refused"], (reached, said)
    assert (seen["git"], seen["asyncio"], seen["mkdtemp"], seen["bridge"]) == ("0", "1", "1", "200"), said
    assert seen["powershell"].split()[0] == "0", said
    assert seen["note"].split()[0] == "0" and [(verb, each['text'].endswith('from the box')) for verb, each in rig.noted] == [('note', True)], said
    assert seen["hook"] == '0 {"seen": "pre"}' and rig.heard[-1][0] == "pre", said
    assert {line: checked[line].observed for line in ("P01", "P02", "P07", "P08")} == dict.fromkeys(("P01", "P02", "P07", "P08"), "denied")
    assert set(confinement.proof.unchecked) == {"P09", "P10", "P13", "P16", "P22", "P23"}
    assert (rig.project / "made.txt").read_text().strip() == "made"   # PowerShell's relative path was the working copy's root
    from poolhouse.sandbox import windows_container

    assert box.startswith("S-1-15-2-") and box not in windows_container._MADE   # the box's profile went with the launch


@pytest.mark.skipif(sys.platform != "win32", reason="the Windows box")
def test_no_entry_of_the_closed_box_is_left_on_a_folder_that_is_not_the_launchs(rig, tmp_path):  # noqa: F811
    import win32security as security

    from poolhouse.sandbox import windows_container

    with isolation.prepare(unattended(rig, tmp_path, 9)) as confinement:
        box = confinement.profile.policy.identity
    everywhere = (base_python(), str(Path(base_python()).parent), str(rig.project), str(Path.home()), str(tmp_path), str(home.home()))
    for path in everywhere:
        dacl = security.GetFileSecurity(path, security.DACL_SECURITY_INFORMATION).GetSecurityDescriptorDacl()
        held = {security.ConvertSidToStringSid(dacl.GetAce(at)[-1]) for at in range(dacl.GetAceCount())}
        assert box not in held and windows_container.toolchain_capability() not in held, path


@pytest.mark.skipif(sys.platform != "win32", reason="the Windows box")
def test_the_report_of_an_unattended_launch_holds_reads_and_the_network_and_a_persons_does_not():
    closed = isolation.capability(isolation.Spec("claude", "", "", "", 0, driven_by="nobody"))
    state = {each.id: each.state for each in closed.guarantees}
    assert (state["G1"], state["G4"], closed.can_start) == ("enforced", "enforced", True), closed.enforcement_error
    open_report = isolation.capability(isolation.Spec("claude", "", "", "", 0))
    assert {each.id: each.state for each in open_report.guarantees}["G1"] == "uncovered" and open_report.can_start
    for driven_by in ("nobody", "guest"):
        assert isolation.require_capable(isolation.Spec("claude", "", "", "", 0, driven_by=driven_by)).can_start


@pytest.mark.skipif(sys.platform != "win32", reason="the Windows box")
def test_the_model_relay_reaches_the_server_for_the_box_alone_and_copies_a_hostile_answer_whole():
    """The launcher's end of the box's one connection, attacked: a program outside the box, and a server that answers with what no parser takes."""
    from poolhouse.isolation import closed_box
    from poolhouse.sandbox import windows_container, windows_relay

    answer = b"HTTP/1.1 200 OK\r\nContent-Length: nonsense\r\n\r\n" + b"\x00\xff" * 2_000_000   # plumbing, NOT A MODEL
    asked: list[bytes] = []
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen()

    def serve() -> None:
        while True:
            try:
                near, _ = server.accept()
            except OSError:
                return
            with near:
                asked.append(near.recv(65536))
                near.sendall(answer)

    threading.Thread(target=serve, daemon=True).start()
    box = windows_container.create()
    admitted = [False]
    relay = closed_box.Relay(server.getsockname()[1], box, lambda pid: admitted[0])
    relay.start()
    try:
        def attempt() -> bytes:
            got = b""
            try:
                pipe = windows_relay.Pipe(relay.name)
            except OSError:
                return got
            pipe.write(b"GET / HTTP/1.1\r\n\r\n")
            while data := pipe.read():
                got += data
            pipe.close()
            return got

        assert (attempt(), asked) == (b"", [])
        admitted[0] = True
        assert attempt() == answer and asked == [b"GET / HTTP/1.1\r\n\r\n"]
    finally:
        relay.stop()
        server.close()
        windows_container.delete(box)
