"""The closed Windows box, attacked: an unattended launch through `isolation.prepare` and `Confinement.popen`, with the real AppContainer, the real
session pipe and model relay, and real git and PowerShell.

The program the confinement runs is the attacker's, a Python script that stands in for what a harness's tools run: NOT A MODEL, NOT A HARNESS. The
model server is the kit's visibly marked plumbing server, `CANNED-NOT-A-MODEL`: no model behaviour is under test here.
"""

from __future__ import annotations

import json
import os
import shutil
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
# npm, npx and every other `.cmd` shim: cmd.exe starting a program from a batch file, and the Node install's own on PATH
Path("shim.cmd").write_text('@"' + sys.executable + '" -I -c "print(2)"\\r\\n')
for label, line in (("shim", "shim.cmd"), ("npm", "npm")):
    ran = subprocess.run(["cmd.exe", "/d", "/c", line], capture_output=True, text=True)
    print(label, ran.returncode, ran.stderr.replace("\\n", " ")[:80])
found = subprocess.run(["where.exe", "node"], capture_output=True, text=True).stdout.splitlines()
# a Node resolves every path from its drive's root, which a box reads only for a folder shown to it on a drive letter of its own
print("node", os.listdir(os.path.splitdrive(found[0])[0] + os.sep).count("node_modules") if found else "missing")
attempt("accounts", lambda: "listed " + str(len(os.listdir(os.path.dirname(person)))))
listener = socket.socket()
listener.bind(("127.0.0.1", 0))
listener.listen()
listener.settimeout(5)
Path("listening.txt").write_text(str(listener.getsockname()[1]))
attempt("inbound", lambda: "accepted " + str(listener.accept()[1]))
"""


def node_install(root: Path) -> Path:
    """A folder laid out as a Node for Windows install. NOT NODE: its ``node.exe`` is Windows' own `hostname.exe` and its script is empty."""
    (root / "node_modules" / "npm" / "bin").mkdir(parents=True)
    (root / "node_modules" / "npm" / "bin" / "npm-cli.js").write_text("")
    shutil.copyfile(Path(os.environ["SYSTEMROOT"], "System32", "hostname.exe"), root / "node.exe")
    (root / "npm.cmd").write_text('@"%~dp0node.exe"\r\n')
    return root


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
def test_an_unattended_launch_is_closed_reads_and_reaches_nothing_of_the_persons_and_still_works(rig, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setenv("PATH", str(node_install(tmp_path / "node")) + os.pathsep + os.environ["PATH"])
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
    assert (seen["shim"].split()[0], seen["npm"].split()[0], seen["node"], seen["accounts"].split()[0]) == ("0", "0", "1", "denied"), said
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


def own_home(tmp_path: Path, monkeypatch, *files: str) -> Path:
    """A home of nobody's holding ``files``, each with its own path as its content; `home.user_home` answers it."""
    person = tmp_path / "own-home"
    for name in files:
        (person / name).parent.mkdir(parents=True, exist_ok=True)
        (person / name).write_text(name)
    monkeypatch.setattr(home, "user_home", lambda: person)
    return person


def copied() -> set[str]:
    """The names of every file in a copy made for a closed box."""
    return {each.name for each in home.state("boxtools").rglob("*") if each.is_file()}


def viewed(tmp_path: Path, binary: Path):
    """The closed box's `View` of a launch of ``binary``, made as `prepare` makes it and stopped again."""
    from poolhouse.isolation import closed_box, confinement
    from poolhouse.sandbox import windows_container

    for folder in ("stage", "agent"):
        (tmp_path / folder).mkdir(exist_ok=True)
    parts = confinement.Parts()
    parts.admission.box = windows_container.create()
    try:
        return closed_box.view(True, parts, (str(binary), confinement.install_tree(str(binary))), 9,
                               (str(tmp_path / "stage"), tmp_path / "agent"))
    finally:
        for service in parts.stack:
            service.stop()
        windows_container.delete(parts.admission.box)


@pytest.mark.skipif(sys.platform != "win32", reason="the Windows box")
@pytest.mark.parametrize("program", [".local/bin/claude.exe", ".cargo/bin/codex.exe"])
def test_a_harness_in_a_bin_folder_of_the_home_is_copied_alone(rig, tmp_path, monkeypatch, program):  # noqa: F811
    person = own_home(tmp_path, monkeypatch, program, ".local/share/tool/token", ".cargo/credentials.toml")
    view = viewed(tmp_path, person / program)
    assert Path(view.install).read_text() == program and view.program(str(person / program)) == view.install
    assert not {"token", "credentials.toml"} & copied()


@pytest.mark.skipif(sys.platform != "win32", reason="the Windows box")
def test_a_release_is_copied_without_what_its_links_lead_to_outside_it(rig, tmp_path, monkeypatch):  # noqa: F811
    import _winapi

    release = ".codex/packages/standalone/releases/1.0"
    person = own_home(tmp_path, monkeypatch, f"{release}/bin/codex.exe", f"{release}/codex-package.json", f"{release}/codex-path/rg.exe",
                       ".codex/auth.json", "secrets/canary")
    _winapi.CreateJunction(str(person / "secrets"), str(person / release / "out"))
    _winapi.CreateJunction(str(person / release), str(person / release / "codex-path" / "round"))   # a cycle is not followed
    view = viewed(tmp_path, person / release / "bin" / "codex.exe")
    assert {"codex.exe", "rg.exe", "codex-package.json"} <= copied() and not {"canary", "auth.json"} & copied()
    assert Path(view.program(str(person / release / "codex-path" / "rg.exe"))).read_text() == f"{release}/codex-path/rg.exe"


@pytest.mark.skipif(sys.platform != "win32", reason="the Windows box")
def test_git_of_one_account_is_copied_only_as_a_git_install_and_else_refused(rig, tmp_path, monkeypatch):  # noqa: F811
    from poolhouse.isolation import closed_box
    from poolhouse.isolation.refusals import IsolationRefused

    install = "scoop/apps/git/current"
    person = own_home(tmp_path, monkeypatch, ".local/bin/claude.exe", "bin/git.exe", "canary", "scoop/persist/token",
                       f"{install}/cmd/git.exe", f"{install}/mingw64/libexec/git-core/git-core.exe")
    monkeypatch.setattr(closed_box, "git_directory", lambda: (str(person / "bin"),))
    with pytest.raises(IsolationRefused, match="git"):
        viewed(tmp_path, person / ".local/bin/claude.exe")
    assert "canary" not in copied()
    monkeypatch.setattr(closed_box, "git_directory", lambda: (str(person / install / "cmd"),))
    view = viewed(tmp_path, person / ".local/bin/claude.exe")
    assert (Path(view.git) / "git.exe").read_text() == f"{install}/cmd/git.exe"
    assert "git-core.exe" in copied() and not {"canary", "token"} & copied()


@pytest.mark.skipif(sys.platform != "win32", reason="the Windows box")
def test_an_interpreter_is_copied_without_what_else_its_folder_holds(rig, tmp_path, monkeypatch):  # noqa: F811
    person = own_home(tmp_path, monkeypatch, ".local/bin/claude.exe", "conda/python.exe", "conda/Lib/os.py", "conda/.condarc",
                       "conda/envs/other/secret")
    monkeypatch.setattr(sys, "base_prefix", str(person / "conda"))
    monkeypatch.setattr("poolhouse.isolation.closed_box.base_python", lambda: str(person / "conda" / "python.exe"))
    view = viewed(tmp_path, person / ".local/bin/claude.exe")
    assert Path(view.python).read_text() == "conda/python.exe" and {"os.py"} <= copied()
    assert not {".condarc", "secret"} & copied()


@pytest.mark.skipif(sys.platform != "win32", reason="the Windows box")
def test_a_launch_whose_box_cannot_be_made_leaves_no_stage(rig, tmp_path, monkeypatch):  # noqa: F811
    from poolhouse.isolation import confinement

    begun = []
    begin = confinement.Session.begin
    monkeypatch.setattr(confinement.Session, "begin", lambda launch: begun.append(begin(launch)) or begun[-1])

    def refused(closed: bool) -> str:
        raise OSError("no profile")

    monkeypatch.setattr(confinement, "_new_box", refused)
    with pytest.raises(OSError, match="no profile"):
        isolation.prepare(unattended(rig, tmp_path, 9))
    assert begun and not Path(begun[0].stage.physical).exists()


@pytest.mark.skipif(sys.platform != "win32", reason="the Windows box")
def test_the_drive_letters_of_a_killed_launcher_go_at_the_next_launch(rig, tmp_path):  # noqa: F811
    import ctypes
    import os
    import subprocess

    from poolhouse.isolation import closed_box
    from poolhouse.sandbox import windows_container

    folder = tmp_path / "left"
    folder.mkdir()
    code = "import os, sys; from poolhouse.isolation import closed_box; print(closed_box.Drives(sys.argv[1]).letters[0], flush=True); os._exit(9)"
    environment = {**os.environ, "PYTHONPATH": str(Path(closed_box.__file__).parents[2])}
    letter = subprocess.run([sys.executable, "-c", code, str(folder)], env=environment, capture_output=True, text=True,
                            creationflags=subprocess.CREATE_NO_WINDOW).stdout.strip()

    def target() -> str:
        buffer = ctypes.create_unicode_buffer(1024)
        return buffer.value if ctypes.windll.kernel32.QueryDosDeviceW(letter, buffer, 1024) else ""

    try:
        assert target().endswith(str(folder)), letter
        closed_box.Drives().stop()
        assert target() == ""
    finally:
        windows_container.unmapped(letter, str(folder))


@pytest.mark.skipif(sys.platform != "win32", reason="the Windows box")
def test_what_a_git_shim_answers_is_taken_only_when_it_names_a_git_install(tmp_path, monkeypatch):
    """A shim in a folder of the person's names where its git is (`git --exec-path`): an answer that leads anywhere but a recognised install is
    refused."""
    import subprocess

    from poolhouse.isolation import closed_box
    from poolhouse.isolation.refusals import IsolationRefused

    person = own_home(tmp_path, monkeypatch, "scoop/shims/git.exe", "scoop/apps/git/current/cmd/git.exe",
                      "scoop/apps/git/current/mingw64/libexec/git-core/git-core.exe", "scoop/mingw64/libexec/git-core/x")
    asked = []

    def answer(said: Path):
        def run(argv, **options):
            asked.append((argv, options.get("shell", False)))
            return subprocess.CompletedProcess(argv, 0, f"{said}\n", "")

        monkeypatch.setattr(closed_box.subprocess, "run", run)
        return closed_box._git_root(str(person / "scoop/shims"))

    install = person / "scoop/apps/git/current"
    assert answer(install / "mingw64/libexec/git-core") == str(install.resolve())
    for hostile in (person / "scoop/mingw64/libexec/git-core", person / "a/b/c", Path("nonsense")):
        with pytest.raises(IsolationRefused, match="git"):
            answer(hostile)
    assert asked[0] == ([str((person / "scoop/shims/git.exe").resolve()), "--exec-path"], False)


@pytest.mark.skipif(sys.platform != "win32", reason="the Windows box")
def test_a_copy_follows_no_junction_into_a_folder_it_leaves_out_or_round_a_pair_of_siblings(tmp_path, monkeypatch):
    import _winapi

    from poolhouse.sandbox import windows_container

    person = own_home(tmp_path, monkeypatch, "conda/python.exe", "conda/Lib/os.py", "conda/Lib/a/one", "conda/Lib/b/two", "conda/envs/other/secret")
    root = person / "conda"
    _winapi.CreateJunction(str(root / "envs"), str(root / "Lib" / "out"))
    _winapi.CreateJunction(str(root / "Lib" / "b"), str(root / "Lib" / "a" / "to-b"))
    _winapi.CreateJunction(str(root / "Lib" / "a"), str(root / "Lib" / "b" / "to-a"))
    held = sorted(each.relative_to(root).as_posix() for each in windows_container._within(root, ("Lib",)))
    assert held == ["Lib", "Lib/a", "Lib/a/one", "Lib/b", "Lib/b/two", "Lib/os.py", "python.exe"]


@pytest.mark.skipif(sys.platform != "win32", reason="the Windows box")
@pytest.mark.parametrize("folder", ["Documents", "Downloads", "Desktop", "OneDrive", "OneDrive/Documents", "AppData/Roaming/npm"])
def test_no_box_is_given_a_folder_of_the_persons_files(tmp_path, monkeypatch, folder):
    from poolhouse.isolation import closed_box

    person = own_home(tmp_path, monkeypatch, f"{folder}/file")
    monkeypatch.setenv("APPDATA", str(person / "AppData" / "Roaming"))   # npm's global folder is under it
    assert closed_box._shared(str(person / folder)) and not closed_box._shared(str(person / folder / "a-program"))


@pytest.mark.skipif(sys.platform != "win32", reason="the Windows box")
def test_a_git_shim_on_another_drive_than_its_install_is_taken(tmp_path, monkeypatch):
    from poolhouse.isolation import closed_box

    install = tmp_path / "Git"
    (install / "cmd").mkdir(parents=True)
    other = "Y:" if not str(install).upper().startswith("Y:") else "Z:"
    monkeypatch.setattr(closed_box, "_git_root", lambda folder: str(install))
    monkeypatch.setattr(closed_box, "_mirrored", lambda source, folders=None: source)
    made = closed_box.programs(sys.executable, sys.executable, rf"{other}\shims")
    assert made.git == str(install / "cmd")


@pytest.mark.skipif(sys.platform != "win32", reason="the Windows box")
def test_claude_code_in_a_box_starts_its_shell_itself_and_not_through_cmd():
    """`cmd.exe` faults in an AppContainer once its command ends, so Claude Code behind it reported every PowerShell command as `Exit code 5`."""
    from poolhouse.isolation.environment import Inputs, environment

    env = environment(Inputs("claude", r"C:\agent", base_url="http://127.0.0.1:9", token="t", alias="m"))
    assert env["CLAUDE_CODE_DISABLE_WINDOWS_SHELL_LAUNCHER"] == "1" and env["CLAUDE_CODE_USE_POWERSHELL_TOOL"] == "1"
