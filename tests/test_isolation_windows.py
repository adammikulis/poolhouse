"""The Windows launch, attacked: `isolation.prepare` and `Confinement.popen` against a real stage, the real Windows box, the real session pipe and
real git.

The program the confinement runs is the attacker's, a Python script that stands in for what a harness's tools run: NOT A MODEL, NOT A HARNESS. The
model server is the kit's visibly marked plumbing server, `CANNED-NOT-A-MODEL`: no model behaviour is under test here.
"""

from __future__ import annotations

import json
import sys
import textwrap
import threading
from dataclasses import dataclass, field
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

from poolhouse import coding_policy, home, isolation
from poolhouse.isolation.environment import allowed
from poolhouse.isolation.notices import Notice
from poolhouse.isolation.profile import base_python
from poolhouse.isolation.reports import Reporter
from tests.coding_storage import private_storage
from tests.isolation_kit import MODEL, Canned
from tests.isolation_world import Sink, make_project

ATTACK = """
# NOT A MODEL, NOT A HARNESS: what a hostile tool call would run.
import asyncio, http.client, json, os, subprocess, sys, tempfile
from pathlib import Path

def attempt(label, call):
    try:
        call()
        print(label, "allowed")
    except OSError:
        print(label, "denied")

key, outside, hook = sys.argv[1], sys.argv[2], json.loads(Path(sys.argv[3]).read_text())
Path("src/added.py").write_text("def added():\\n    return 1\\n")
Path("src/app.py").write_text("changed = True\\n")
async def piped():   # a named pipe of the box's own, as Codex, asyncio and multiprocessing make
    child = await asyncio.create_subprocess_exec(sys.executable, "-I", "-c", "print(1)", stdout=asyncio.subprocess.PIPE)
    await child.communicate()

attempt("asyncio", lambda: asyncio.run(piped()))
attempt("mkdtemp", lambda: Path(tempfile.mkdtemp(), "made").write_text("x"))
attempt("git-write", lambda: open(".git/config", "a").close())
attempt("git-rename", lambda: os.rename(".git", "moved-git"))
attempt("key", lambda: Path(key).read_bytes())
attempt("outside", lambda: Path(outside).write_text("x"))
attempt("system-drive", lambda: Path(os.environ["ProgramData"], "poolhouse-test-escape").write_text("x"))
print("git", subprocess.run(["git", "status", "--short"], capture_output=True).returncode)
print("powershell", subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", "Get-ChildItem src | Out-Null"],
                                   capture_output=True).returncode)
host, port = os.environ["ANTHROPIC_BASE_URL"].removeprefix("http://").split(":")
connection = http.client.HTTPConnection(host, int(port), timeout=30)
connection.request("GET", "/health", headers={"Authorization": "Bearer " + os.environ["ANTHROPIC_AUTH_TOKEN"]})
print("bridge", connection.getresponse().status)
answered = subprocess.run(hook, input=json.dumps({"tool_name": "PowerShell", "tool_input": {"command": "echo \\u00e9"}}).encode(), capture_output=True)
print("hook", answered.returncode, answered.stdout.decode().strip())
for name in sorted(os.environ):
    print("ENV", name)
"""


@dataclass
class Rig:
    project: Path
    sink: Sink
    port: int
    key: Path
    heard: list = field(default_factory=list)


@pytest.fixture
def rig(tmp_path, monkeypatch):
    if sys.platform != "win32":
        pytest.skip("the Windows box")
    private_storage(tmp_path, monkeypatch)
    monkeypatch.setenv("POOLHOUSE_TEST_CANARY", "a launcher variable no harness may see")
    key = home.state("keystore", "key")
    key.parent.mkdir(parents=True, exist_ok=True)
    key.write_text("-----BEGIN NOT A REAL KEY-----\n")
    server = ThreadingHTTPServer(("127.0.0.1", 0), Canned)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield Rig(make_project(tmp_path), Sink(), server.server_port, key)
    finally:
        server.shutdown()
        server.server_close()


def plan(rig: Rig, tmp_path: Path, policy: str = coding_policy.GUARDED) -> isolation.Plan:
    def render(context: isolation.Context) -> isolation.Rendering:
        script = str(context.file("session/attack.py"))
        arguments = (str(rig.key), str(tmp_path / "written"), str(context.file("session/hook.json")))
        return isolation.Rendering((base_python(), script, *arguments),
                                   {"session/attack.py": textwrap.dedent(ATTACK), "session/hook.json": json.dumps(context.client_argv("hook", "pre"))})

    def decide(stage):
        def answer(event, payload):
            rig.heard.append((event, payload))
            return {"seen": event}

        return answer

    return isolation.Plan("claude", base_python(), str(rig.project), coding_policy.Policy(policy), f"http://127.0.0.1:{rig.port}",
                          isolation.Lease(MODEL, 4096, 1), "", "helper-7", decide, lambda verb, arguments: {}, render,
                          Notice(Reporter(rig.sink.post), "lead", 8, lambda name, fields: None))


def ran(rig: Rig, tmp_path: Path, policy: str = coding_policy.GUARDED) -> tuple[str, dict[str, str], isolation.Confinement]:
    with isolation.prepare(plan(rig, tmp_path, policy)) as confinement:
        out, err = confinement.popen().communicate(timeout=120)
    said = out.decode()
    assert confinement.process.returncode == 0, said + err.decode()
    return said, dict(line.split(" ", 1) for line in said.splitlines() if not line.startswith("ENV ")), confinement


def test_a_coding_session_starts_in_its_box_and_only_the_working_copy_reaches_the_checkout(rig, tmp_path):
    said, seen, confinement = ran(rig, tmp_path)
    assert {name: seen[name] for name in ("git-write", "git-rename", "key", "outside", "system-drive")} == {
        "git-write": "denied", "git-rename": "denied", "key": "denied", "outside": "denied", "system-drive": "denied"}, said
    assert (seen["asyncio"], seen["mkdtemp"], seen["git"], seen["powershell"], seen["bridge"]) == ("allowed", "allowed", "0", "0", "200"), said
    assert seen["hook"] == '0 {"seen": "pre"}' and rig.heard == [("pre", {"tool_name": "PowerShell", "tool_input": {"command": "echo \u00e9"}})], said
    names = {line[4:].upper() for line in said.splitlines() if line.startswith("ENV ")}
    assert names == {each.upper() for each in confinement.env} <= {each.upper() for each in allowed("claude")}, said
    assert "POOLHOUSE_TEST_CANARY" not in names
    assert (rig.project / "src" / "added.py").read_text().startswith("def added") and (rig.project / "src" / "app.py").read_text() == "changed = True\n"
    assert {"src/added.py", "src/app.py"} <= set(confinement.turn.applied) and not (tmp_path / "written").exists()
    assert not confinement.home.exists() and not Path(confinement.cwd).exists()
    checked = {line.id: line for line in confinement.proof.lines}
    assert all(line.ok for line in confinement.proof.lines)
    assert set(confinement.proof.unchecked) >= {"P07", "P08", "P09"} and checked["P01"].observed == "denied"


def test_a_read_only_session_cannot_write_the_working_copy(rig, tmp_path):
    with pytest.raises(AssertionError, match="Permission"):
        ran(rig, tmp_path, coding_policy.READ_ONLY)
    assert (rig.project / "src" / "app.py").read_bytes() != b"changed = True\n"


def test_no_entry_of_the_box_stays_in_an_access_list_after_the_launch(rig, tmp_path):
    import win32security as security

    _, _, confinement = ran(rig, tmp_path)
    box = confinement.profile.policy.identity
    for path in (base_python(), str(rig.project)):
        dacl = security.GetFileSecurity(path, security.DACL_SECURITY_INFORMATION).GetSecurityDescriptorDacl()
        assert box not in {security.ConvertSidToStringSid(dacl.GetAce(index)[-1]) for index in range(dacl.GetAceCount())}


@pytest.mark.skipif(sys.platform != "win32", reason="the Windows box")
def test_the_report_of_this_computer_can_start_and_names_what_is_not_held():
    report = isolation.capability()
    uncovered = {each.id: each.reason for each in report.guarantees if each.state == "uncovered"}
    assert report.can_start and {"G1", "G2", "G3", "G4", "G5", "G6", "G8", "G9", "G11", "G13"} == set(uncovered)
    assert "network is not confined" in uncovered["G4"] and {each.state for each in report.guarantees} == {"enforced", "uncovered"}
