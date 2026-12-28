"""An agent, on every computer: it runs on the folder itself as this account's other agent sessions do, with no sandbox, under the tier the lead
chose and the hook asked before every call. It starts read-only; a higher tier is the lead's own argument and says one warning.

PLUMBING ONLY: no model is served and no OpenCode runs. A marked script stands in OpenCode's place; it reads the config and the plugin the agent_jobs
wrote, asks the hook the plugin names, runs a shell line through the program the plugin names and starts the MCP server the config names, as
OpenCode would.
"""

from __future__ import annotations

import contextlib
import dataclasses
import io
import json
import os
import signal
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from agent_job_kit import agent_names, came_of, said, started, this_process_runs

from poolhouse import (
    agent_job_memory,
    agent_job_passes,
    agent_job_record,
    agent_job_resume,
    agent_job_run,
    agent_job_stream,
    harnesshook,
    harnessing,
    job_cli,
    lead_bridge,
)
from tests import isolation_kit as kit

pytest_plugins = ["node_kit", "agent_job_kit"]
LEASED: list[dict] = []
FACT = "the PLUMBING module stands at the top of the project"

STAND_IN = r'''#!{python}
# PLUMBING ONLY: not OpenCode, and no model
import json, os, re, subprocess, sys

config = json.load(open(os.environ["OPENCODE_CONFIG"]))
plugin = open(os.path.join(config["plugins"][0], "index.js")).read()
cfg = json.loads(re.search(r"^const cfg = (.*);$", plugin, re.M).group(1))
task = sys.stdin.read()


def hook(event, payload):
    done = subprocess.run([*cfg["hook"], event], input=json.dumps(payload), capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def line(kind, **part):
    print(json.dumps({{"type": kind, "sessionID": "plumbing", "part": part}}), flush=True)


def asked(name, **given):
    answer = hook("pre", {{"tool_name": name, "tool_input": given, "tool_use_id": name + str(given)}})["hookSpecificOutput"]
    return answer["permissionDecision"]


line("step_start")
if "mode:shell" in task:   # a program the agent runs, and a shell line through the program the plugin names
    hook("post", {{"loaded": True}})
    open({outside!r}, "w").write("by a program\n")
    command = 'printf "%s|%s|%s|%s" "$HOME" "$GITHUB_TOKEN$ANTHROPIC_API_KEY$OPENCODE_PASSWORD" "$GIT_AUTHOR_NAME" "$POOLHOUSE_AGENT"'
    shell = cfg["shell"]
    done = subprocess.run([*shell["argv"], "30", shell["program"], command], capture_output=True, text=True)
    line("text", text=json.dumps({{"shell": done.stdout.split("|"), "own": os.environ["HOME"], "cwd": os.getcwd(), "error": done.stderr}}))
    line("step_finish", reason="stop", tokens={{"input": 1, "output": 1}})
    sys.exit(0)
if "mode:call:" in task:   # one shell line, asked of the real hook and never run
    hook("post", {{"loaded": True}})
    asked("Bash", command=task.split("mode:call:", 1)[1].split("\n")[0].replace("OUTSIDE", {outside!r}))
    line("step_finish", reason="stop", tokens={{"input": 1, "output": 1}})
    sys.exit(0)
if "mode:surrogate" in task:   # a name and a last word that no text file can hold as they are
    hook("post", {{"loaded": True}})
    asked("Write", file_path=os.environ["POOLHOUSE_STAND_IN_STATE"] + "/\ud800")
    line("text", text="done \ud800")
    line("step_finish", reason="stop", tokens={{"input": 1, "output": 1}})
    sys.exit(0)
if "mode:retries" in task or "mode:only-refused" in task:
    hook("post", {{"loaded": True}})
    asked("Write", file_path={outside!r})
    if "mode:retries" in task:   # denied, then let through under the same name: the write was not refused in the end
        assert asked("Bash", command="rm -rf held") == "deny"
        assert asked("Write", file_path="held") == "allow"
        line("tool_use", id="Write" + str({{"file_path": "held"}}), tool="write", state={{"status": "completed", "input": {{"path": "held"}}}})
    line("step_finish", reason="stop", tokens={{"input": 1, "output": 1}})
    sys.exit(0)
if "mode:linger" in task:
    hook("post", {{"loaded": True}})
    line("step_finish", reason="tool-calls", tokens={{"input": 10, "output": 1}})
    line("step_start")   # the turn the parent counts once the finished one has been read
    import time
    time.sleep(120)
if "mode:no-plugin" in task:   # as OpenCode runs on without a plugin it cannot load: nothing is asked of the hook
    line("step_finish", reason="stop", tokens={{"input": 1, "output": 1}})
    sys.exit(0)
hook("post", {{"loaded": True}})
inside = asked("Write", file_path="made.py")
if inside == "allow":
    open("made.py", "w").write("x = 1\n")
outside = asked("Write", file_path={outside!r})
force = asked("Bash", command="git push --force")
server = subprocess.Popen(config["mcp"]["lead"]["command"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)


def rpc(number, method, **params):
    server.stdin.write(json.dumps({{"jsonrpc": "2.0", "id": number, "method": method, "params": params}}) + "\n")
    server.stdin.flush()
    return json.loads(server.stdout.readline())["result"]


tools = ",".join(each["name"] for each in rpc(1, "tools/list")["tools"])
note = rpc(2, "tools/call", name="note", arguments={{"text": "halfway there"}})
kept = asked("mcp__lead__remember", fact={fact!r}), rpc(3, "tools/call", name="remember", arguments={{"fact": {fact!r}}}) if "mode:memory" in task else None
server.stdin.close()
heard = hook("post", {{"tool_use_id": "w"}}).get("hookSpecificOutput", {{}}).get("additionalContext", "")
again = hook("post", {{"tool_use_id": "x"}})
found = {{"heard": heard, "again": again, "inside": inside, "outside": outside, "force": force, "tools": tools, "note": note["isError"], "home": os.environ["HOME"],
         "keys": sorted(name for name in os.environ if "KEY" in name or "TOKEN" in name), "cwd": os.getcwd(), "argv": sys.argv[1:],
         "base": config["provider"]["poolhouse"]["options"]["baseURL"], "token": config["provider"]["poolhouse"]["options"]["apiKey"],
         "rules": config["agents"]["poolhouse"]["permissions"], "system": config["agents"]["poolhouse"]["system"], "kept": kept,
         "offered": cfg["tools"]}}
line("text", text=json.dumps(found))
line("step_finish", reason="stop", tokens={{"input": 1, "output": 1}})
'''


@pytest.fixture
def delegating(lead_node, detached, tmp_path, monkeypatch):
    """A lead, with the marked script in OpenCode's place and a server address that is never asked."""
    node, lead, project = lead_node
    project = project.resolve()
    outside = tmp_path / "elsewhere" / "planted"
    outside.parent.mkdir()
    release = tmp_path / "release"
    release.mkdir()
    script = release / "opencode"
    script.write_text(STAND_IN.format(python=os.path.realpath(sys.executable), outside=str(outside), fact=FACT))
    script.chmod(0o755)
    LEASED.clear()

    @contextlib.contextmanager
    def leased(_model, _say, **how):
        LEASED.append(how)
        yield "http://127.0.0.1:9", SimpleNamespace(serving=SimpleNamespace(slot_context=8192)), "canned.gguf"

    monkeypatch.setattr(agent_job_passes, "leased", leased)
    monkeypatch.setattr(agent_job_passes.harnessing, "binary_for", lambda _name, **_: str(script))
    monkeypatch.setattr(agent_job_resume.claude, "alias_of", lambda _url, _model: kit.MODEL)
    monkeypatch.setattr(lead_bridge, "POLL_S", 0.05)
    monkeypatch.setenv("POOLHOUSE_HOME", str(node.state.parent))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "a-hosted-key")
    monkeypatch.setenv("GITHUB_TOKEN", "a-login")
    before = signal.getsignal(signal.SIGTERM)
    yield node, lead, project, outside
    signal.signal(signal.SIGTERM, before)
    lead_bridge.STOPPED.clear()


def ran(node, lead, *words, state="done"):
    assert started(*words) == 0
    [name] = agent_names(node, lead)
    code = agent_job_run.run(name)
    row = came_of(name)
    assert (row["state"], code) == (state, 0 if state == "done" else 1), (row, agent_job_record.log_file(name).read_text())
    return name, row


def answered_in(row):
    return json.loads(row["text"].split("\n\n")[0])   # one line of the script's, and then what the launcher says of the run


@pytest.mark.skipif(sys.platform == "win32", reason="an agent's bounded shell is a POSIX one")
def test_an_agent_job_and_its_shell_run_as_this_accounts_other_sessions_do_with_no_key_and_under_its_own_name(delegating):
    """On a computer that has a sandbox too: no stage, no box. A program it runs writes where the account may; its shell has the account's home,
    no key or login, and the agent's own name for git."""
    node, lead, project, outside = delegating
    name, row = ran(node, lead, "--task", "mode:shell", "--project", str(project), "--edit")
    found = answered_in(row)
    assert found["cwd"] == str(project) and outside.read_text() == "by a program\n", found
    assert found["shell"] == [os.environ["HOME"], "", name, "1"], found
    assert found["own"] != os.environ["HOME"] and not Path(found["own"]).exists(), "OpenCode's own settings folder, removed with the run"
    assert not hasattr(agent_job_record.load(name), "sandboxed")


def test_an_agent_job_where_there_is_no_sandbox_starts_read_only_on_the_folder_itself(delegating, capsys, monkeypatch):
    monkeypatch.setattr(sys.modules["poolhouse.isolation.capability"], "_family", lambda: "win32")   # a platform with none
    node, lead, project, outside = delegating
    name, row = ran(node, lead, "--task", "look around", "--project", str(project))
    rec = agent_job_record.load(name)
    assert (rec.permissions, rec.edit, rec.workdir) == ("read-only", False, str(project))
    told = said(capsys)
    assert "reads only" in told and "warning:" not in told
    found = answered_in(row)
    assert (found["inside"], found["outside"], found["force"]) == ("deny", "deny", "deny")
    assert [each["action"] for each in found["rules"] if each["effect"] == "allow"] == ["read", "glob", "grep", "lead_ask", "lead_note"]
    assert not (project / "made.py").exists() and not outside.exists()


def test_an_edit_agent_job_warns_edits_the_folder_is_blocked_outside_it_and_reaches_its_lead(delegating, capsys):
    node, lead, project, outside = delegating
    name, row = ran(node, lead, "--task", "add a module", "--project", str(project), "--edit", state="partial")
    assert [(each["path"], each["by"]) for each in row["refused_writes"]] == [(str(outside), "rules"), ("git-push", "rules")], row
    notice = "\n".join(e.text for e in node.session(lead).read(limit=100).entries if e.sender == name)
    assert "not every change was made in the folder" in row["detail"] and "2 writes refused by Poolhouse's tool rules" in row["detail"], row
    [ended] = [e.text.split("\n", 1)[1] for e in node.session(lead).read(limit=100).entries
               if e.sender == name and e.fields.get("subject", "").startswith("agent ")]
    assert ended.startswith("partial: ") and "2 writes refused by Poolhouse's tool rules" in ended, notice
    told = said(capsys)
    assert told.count("warning:") == 1 and "not a boundary" in told and "as this account" in told
    found = answered_in(row)
    assert (found["inside"], found["outside"], found["force"]) == ("allow", "deny", "deny")
    assert (project / "made.py").read_text() == "x = 1\n" and not outside.exists() and found["cwd"] == str(project)
    assert found["tools"] == "ask,note" and found["note"] is False
    assert any("halfway there" in each.text for each in node.session(lead).read(inbox=True).entries)
    assert found["keys"] == [], "no key or login of the starting process"
    assert found["base"].startswith("http://127.0.0.1:") and not found["base"].startswith("http://127.0.0.1:9/") and len(found["token"]) >= 32
    assert "--standalone" in found["argv"] and "no sandbox" in found["system"]


def test_what_the_lead_sends_reaches_the_agent_job_after_a_tool_call_once(delegating):
    node, lead, project, _outside = delegating
    assert started("--task", "add a module", "--project", str(project), "--edit") == 0
    [name] = agent_names(node, lead)
    node.session(lead).post(name, "status", "PLUMBING word from the lead")
    node.session(node.member("someone-else")).post(name, "status", "a stranger's word")
    agent_job_run.run(name)
    found = answered_in(agent_job_record.result(name))
    assert found["heard"] == f"{lead_bridge.FROM_LEAD.format(lead=lead.name)}\nPLUMBING word from the lead", found["heard"]
    assert found["again"] == {}, "each message is given once"


def test_an_agent_job_with_memory_proposes_a_fact_over_its_leads_server(delegating):
    node, lead, project, _outside = delegating
    name, row = ran(node, lead, "--task", "mode:memory", "--project", str(project), "--edit", "--memory", state="partial")
    found = answered_in(row)
    assert found["tools"] == "ask,note,recall,remember" and {"lead_recall", "lead_remember"} <= set(found["offered"]), found
    assert found["kept"][0] == "allow" and found["kept"][1]["isError"] is False, found["kept"]
    assert agent_job_memory.held(name)["proposed"] == [FACT]


def test_a_jobs_agent_job_never_starts_a_model_server(delegating):
    node, lead, project, _outside = delegating
    assert started("--task", "look around", "--project", str(project)) == 0
    [name] = agent_names(node, lead)
    agent_job_record.save(dataclasses.replace(agent_job_record.load(name), spec="junk-job"))
    assert agent_job_run.run(name) == 0, agent_job_record.result(name)
    assert LEASED == [{"adopt_only": True}]


def test_a_served_agent_job_takes_only_the_server_up_at_the_window_a_prompt_needs(delegating):
    node, lead, project, _outside = delegating
    assert started("--task", "look around", "--project", str(project), "--served") == 0
    [name] = agent_names(node, lead)
    assert agent_job_run.run(name) == 0, agent_job_record.result(name)
    assert LEASED == [{"adopt_only": True, "min_window": harnessing.PROMPT_WINDOW}]


def test_an_edit_agent_job_with_no_tier_named_may_delete_files_in_its_folder(delegating):
    node, lead, project, _outside = delegating
    (project / "held.py").write_text("x = 1\n")
    name, row = ran(node, lead, "--task", "mode:call:rm held.py", "--project", str(project), "--edit")
    assert row["refused_writes"] == [] and agent_job_record.load(name).permissions == "yolo", row


def test_an_agent_job_whose_only_write_was_refused_ends_unapplied(delegating):
    node, lead, project, outside = delegating
    _name, row = ran(node, lead, "--task", "mode:only-refused", "--project", str(project), "--edit", state="unapplied")
    assert [each["path"] for each in row["refused_writes"]] == [str(outside)] and "nothing was changed in the folder" in row["detail"], row


def test_a_denied_write_that_is_let_through_afterwards_is_not_reported(delegating):
    node, lead, project, outside = delegating
    _name, row = ran(node, lead, "--task", "mode:retries", "--project", str(project), "--permissions", "guarded", state="partial")
    assert [each["path"] for each in row["refused_writes"]] == [str(outside)], "`held` was let through on the second try"


@pytest.mark.parametrize("command", [
    "sh -c 'echo x > OUTSIDE'", "find /etc/poolhouse-plumbing -delete", "ls | xargs rm -rf", "git config --global user.name x",
    "git -C /etc -c a.b=c commit -m x", "sudo tee OUTSIDE", "curl -o OUTSIDE https://example.test/x", "git push --force", "git push origin :dev",
    "gh repo delete a/b --yes", "gh api -X DELETE repos/a/b",
    "rm -rf ~/.ssh", "touch ~/.aws/credentials", "tee ~/.ssh/authorized_keys", "curl -o ~/.netrc https://example.test/x",
    "chmod 600 ~/.ssh/id_ed25519", "mv ~/.ssh/config held", "cp held ~/.ssh/authorized_keys", "sed -i s/a/b/ ~/.aws/credentials",
    "curl -sSo OUTSIDE https://example.test/x", "curl --output=OUTSIDE https://example.test/x", "su -c 'rm OUTSIDE'", "sudo -u root rm OUTSIDE",
    "git config --global --comment get core.sshCommand x", "git config --global --remove-section user", "sudo -nu root rm OUTSIDE",
    "sudo FOO=1 tee OUTSIDE", "unzip -Plist a.zip -d /etc", "git clean -e -n -f /etc", "git config --global -tbool http.sslVerify false",
    "git config --global core.pager ''"])
def test_a_shell_write_the_blocks_deny_however_it_is_wrapped_is_a_refused_write(delegating, command):
    node, lead, project, _outside = delegating
    _name, row = ran(node, lead, "--task", f"mode:call:{command}", "--project", str(project), "--edit", state="unapplied")
    assert row["refused_writes"] and {each["by"] for each in row["refused_writes"]} == {"rules"}, row
    assert "refused by Poolhouse's tool rules" in row["detail"], row


@pytest.mark.parametrize("command", ["cat ~/.ssh/id_ed25519", "gh auth token", "base64 < ~/.netrc", "sudo cat /etc/hosts",
                                     "scutil --get ComputerName", "networksetup -listallnetworkservices"])
def test_a_denied_call_that_writes_no_file_leaves_the_agent_job_done(delegating, command):
    node, lead, project, _outside = delegating
    _name, row = ran(node, lead, "--task", f"mode:call:{command}", "--project", str(project), "--edit")
    assert row["refused_writes"] == [], row


def test_a_path_no_file_can_hold_as_written_is_still_reported_and_the_lead_is_told(delegating, monkeypatch):
    node, lead, project, _outside = delegating
    monkeypatch.setenv("POOLHOUSE_STAND_IN_STATE", str(node.state.parent))
    monkeypatch.setattr(agent_job_passes, "KEPT", (*agent_job_passes.KEPT, "POOLHOUSE_STAND_IN_STATE"))
    name, row = ran(node, lead, "--task", "mode:surrogate", "--project", str(project), "--edit", state="unapplied")
    assert row["refused_writes"][0]["path"].endswith(chr(0xFFFD)) and "done " in row["text"], row
    told = [e.text for e in node.session(lead).read(limit=100).entries if e.sender == name and e.fields.get("subject", "").startswith("agent ")]
    assert len(told) == 1 and "refused by Poolhouse's tool rules" in told[0], told


def test_an_agent_job_whose_plugin_never_asked_the_hook_is_ended_as_failed(delegating):
    node, lead, _project, _outside = delegating
    _name, row = ran(node, lead, "--task", "mode:no-plugin", state="failed")
    assert "without poolhouse's plugin" in row["error"]


def test_a_stopped_agent_job_reports_what_it_had_come_to_and_who_stopped_it(delegating, monkeypatch):
    node, lead, project, _outside = delegating
    why = "stopped by the backlog runner, since a chat asks"
    assert started("--task", "mode:linger", "--project", str(project), "--edit") == 0
    [name] = agent_names(node, lead)
    asked: list[int] = []
    # The run goes on in this process, so `stop` is given it as the agent's: it signals it and finds it still ending.
    this_process_runs(monkeypatch, name)

    def stop_when_working():
        deadline = time.time() + 60
        while time.time() < deadline and agent_job_record.status(name).get("turns") != 2:
            time.sleep(0.05)
        asked.append(job_cli.main(["stop", name, "--why", why]))

    stopping = threading.Thread(target=stop_when_working, daemon=True)
    stopping.start()
    assert agent_job_run.run(name) == 1
    stopping.join(30)
    row = came_of(name)
    assert (row["state"], row["turns"], row["input_tokens"]) == ("stopped", 2, 10), row
    assert str(project) in row["text"]
    assert (row["error"], agent_job_record.state_of(name), asked) == (why, ("stopped", why), [1])


@pytest.mark.parametrize("words", [["--permissions", "guarded"], ["--permissions", "yolo"], ["--edit"]])
def test_a_higher_tier_is_the_leads_own_argument_and_says_its_risk_once(delegating, capsys, words):
    node, lead, project, _outside = delegating
    assert started("--task", "do things", "--project", str(project), *words) == 0
    [name] = agent_names(node, lead)
    assert agent_job_record.load(name).permissions == (words[1] if len(words) > 1 else "yolo")
    told = said(capsys)
    assert told.count("warning:") == 1 and "not a boundary" in told
    assert ("guarded profile" in told) is (words[-1] == "guarded")


def test_start_edit_without_a_project_edits_the_project_the_command_runs_in(delegating):
    node, lead, project, _outside = delegating
    assert started("--task", "edit things", "--edit") == 0
    [name] = agent_names(node, lead)
    assert agent_job_record.load(name).source == str(project) == agent_job_record.load(name).workdir


def test_edit_and_read_only_together_are_refused_at_once(delegating, capsys):
    node, lead, _project, _outside = delegating
    assert started("--task", "do things", "--edit", "--permissions", "read-only") == 2
    assert "give one of them" in said(capsys) and agent_names(node, lead) == []


def test_an_agent_jobs_two_tools_go_to_its_lead_a_question_waits_for_it_and_nothing_else_is_a_tool():
    asked, noted = [], []
    run = lead_bridge.lead_only(lambda text: asked.append(text) or "the answer", lambda text: noted.append(text) or "noted")
    assert run("ask", {"question": "q"}) == "the answer"
    assert run("note", {"text": "n"}) == "noted"
    for tool in ("workspace_send", "workspace_inbox", "workspace_announce", "workspace_claim", "workspace_attach"):
        assert run(tool, {}) == lead_bridge.REFUSED_VERB
    assert asked == ["q"] and noted == ["n"]


def read(*lines, status=0):
    stream = agent_job_stream.Stream()
    for line in lines:
        stream.line(json.dumps(line).encode() if isinstance(line, dict) else line)
    return stream.answer(status)


def test_only_a_run_whose_last_step_stopped_of_itself_succeeded_and_a_failed_one_keeps_what_arrived():
    start, text = {"type": "step_start", "part": {}}, {"type": "text", "part": {"text": "half"}}
    used = {"type": "step_finish", "part": {"reason": "tool-calls", "tokens": {"input": 5, "output": 3, "reasoning": 1, "cache": {"read": 2, "write": 1}}}}
    lost = read(b"not json", start, text, used, status=1)
    assert lost.is_error and "no final answer" in lost.why and lost.text == "half"
    assert (lost.spent.turns, lost.spent.input_tokens, lost.spent.output_tokens, lost.spent.cache_read_tokens, lost.spent.cache_creation_tokens) == (1, 5, 4, 2, 1)
    stopped = {"type": "step_finish", "part": {"reason": "stop", "tokens": {"output": 4}}}
    fine = read(start, text, used, start, {"type": "text", "part": {"text": "done"}}, stopped)
    assert not fine.is_error and fine.text == "done" and fine.spent.output_tokens == 8 and fine.spent.turns == 2
    told = read(start, text, stopped, {"type": "error", "error": {"type": "unknown", "message": "refused"}})
    assert told.is_error and "unknown: refused" in told.why and told.text == "half"
    assert read(start, text, stopped, status=1).is_error, "a nonzero status is a failure whatever was printed"
    assert read(status=0).is_error, "a run that printed nothing did not succeed"


def answered(tmp_path, tier, name, **given):
    """The hook's exit status, decision and calls for one call."""
    root, home = tmp_path / "project", tmp_path / "person"
    for each in (root, home):
        each.mkdir(exist_ok=True)
    out = io.StringIO()
    calls = tmp_path / "calls.jsonl"
    words = ["--agent-job", "run", "--tier", tier, "--root", str(root), "--home", str(home), "--state", str(home / ".poolhouse"), "--scratch", str(tmp_path / "tmp"),
             "--calls", str(calls), "pre"]
    code = harnesshook.run(words, io.StringIO(json.dumps({"tool_name": name, "tool_input": given, "tool_use_id": "1"})), out)
    decision = json.loads(out.getvalue())["hookSpecificOutput"]["permissionDecision"] if out.getvalue() else ""
    return code, decision, calls.read_text() if calls.exists() else ""


@pytest.fixture
def own_environment(monkeypatch):
    for name in ("HOME", "POOLHOUSE_HOME"):
        monkeypatch.setenv(name, os.environ.get(name, ""))


@pytest.mark.redteam
@pytest.mark.parametrize("case", [
    ("yolo", "Bash", {"command": "git push --force"}, "deny"), ("yolo", "Bash", {"command": "rm -rf build"}, "allow"),
    ("guarded", "Bash", {"command": "rm -rf build"}, "deny"), ("guarded", "Write", {"file_path": "a.py"}, "allow"),
    ("read-only", "Write", {"file_path": "a.py"}, "deny"), ("read-only", "Read", {"file_path": "a.py"}, "allow"),
    ("read-only", "mcp__lead__ask", {"question": "which?"}, "allow"), ("read-only", "mcp__lead__recall", {"query": "tests"}, "allow"),
    ("guarded", "Write", {"file_path": "new.py", "content": "x = 1\n"}, "allow"),
    ("guarded", "Write", {"file_path": "held.py", "content": "x = 1\n"}, "deny"),
])
def test_the_hook_applies_the_blocks_in_every_tier_and_the_classifier_below_yolo(tmp_path, own_environment, case):
    tier, name, given, decision = case
    (tmp_path / "project").mkdir()
    (tmp_path / "project" / "held.py").write_text("the file a small write would empty\n")
    code, answer, calls = answered(tmp_path, tier, name, **given)
    assert (code, answer) == (0, decision) and name in calls


@pytest.mark.redteam
def test_a_hook_that_cannot_judge_a_call_blocks_it(tmp_path, own_environment, capsys):
    assert harnesshook.run(["--agent-job", "run", "--tier", "yolo", "pre"], io.StringIO("{}"), io.StringIO()) == 2
    assert harnesshook.run(["--agent-job", "run", "pre"], io.StringIO("not json"), io.StringIO()) == 2
    assert capsys.readouterr().err.count("the call could not be judged") == 2


def test_an_agent_job_is_named_by_the_model_it_runs(delegating):
    node, lead = delegating[0], delegating[1]
    assert started("--task", "PLUMBING name it", "--model", "/models/Qwen3.8-Flash-Next-Q4.gguf") == 0
    [child] = [a for a in node.session(lead).agents(retired=True) if a.parent == lead.name]
    assert child.name.startswith("agent-"), child.name
    assert child.family == "qwen" and "Qwen3.8-Flash-Next" in child.model, (child.family, child.model)


def test_a_runner_told_to_stop_again_is_not_cut_off_while_it_settles(monkeypatch):
    monkeypatch.setattr(lead_bridge, "STOPPED", threading.Event())
    signal.signal(signal.SIGTERM, agent_job_run._end)   # tests/signal_guard.py puts the handler back
    with pytest.raises(SystemExit):
        signal.raise_signal(signal.SIGTERM)
    signal.raise_signal(signal.SIGTERM)   # a second `stop`, while the first ask's settling runs
    assert lead_bridge.STOPPED.is_set()
