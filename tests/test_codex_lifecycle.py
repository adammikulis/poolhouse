"""Codex lifecycle hooks use native identities on a real scratch node."""
import argparse
import datetime
import json
import os
import shutil
import subprocess
import sys
import time
import uuid
from pathlib import Path

import pytest
from node_kit import node_binary, workspace_node  # noqa: F401

from poolhouse import node_health
from poolhouse.board import session
from poolhouse.workspace import codex_hooks as lifecycle

IDS = {name: str(uuid.uuid4()) for name in ("native-root", "native-child", "native-nested", "child", "new-child", "unregistered-child")}


def event(stage, identifier="native-root", **fields):
    fields = {key: IDS.get(value, value) for key, value in fields.items()}
    return dict(hook_event_name=stage, session_id=IDS.get(identifier, identifier), model="gpt-6.1-sol", **fields)


def header(home, identifier, parent, **extra):
    today = datetime.datetime.now(datetime.UTC).date()
    folder = home / "sessions" / f"{today.year:04d}" / f"{today.month:02d}" / f"{today.day:02d}"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"rollout-test-{identifier}.jsonl"
    path.write_text(json.dumps({"type": "session_meta", "payload": {"id": identifier,
                    "source": {"subagent": {"thread_spawn": {"parent_thread_id": parent}}}, **extra}}) + "\n")
    return path


@pytest.fixture(autouse=True)
def native_home_before_node(tmp_path, monkeypatch):
    """The real scratch node inherits only this test's native metadata home, never the account's."""
    monkeypatch.setenv('CODEX_HOME', str(tmp_path / 'codex'))


@pytest.fixture
def node(workspace_node, monkeypatch, tmp_path):  # noqa: F811
    project_owner = workspace_node.member("notification-project-owner")
    workspace_node.allow(project_owner, "source_add")
    workspace_node.client.call("project_add", "", project_owner.token, id=workspace_node.board,
                               kind="folder", path=str(tmp_path))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("CODEX_THREAD_ID", IDS["native-root"])
    monkeypatch.setenv("POOLHOUSE_BOARD", workspace_node.board)
    monkeypatch.setenv("POOLHOUSE_HOME", str(workspace_node.state.parent))
    native_home = tmp_path / "codex"
    monkeypatch.setenv("CODEX_HOME", str(native_home))
    header(native_home, IDS["native-root"], IDS["native-root"], source='cli')
    header(native_home, IDS["native-child"], IDS["native-root"])
    header(native_home, IDS["native-nested"], IDS["native-child"])
    header(native_home, IDS["child"], IDS["native-root"])
    return workspace_node


def test_root_child_nested_are_separate_authenticated_sessions(node):
    root_context = lifecycle.handle(event("SessionStart"), node=node.client)
    root_name = session.find("codex", IDS["native-root"], client=node.client)
    child_context = lifecycle.handle(event("SubagentStart", agent_id="native-child", parent_agent_id="native-root"), node=node.client)
    child_name = session.find("codex", IDS["native-child"], client=node.client)
    lifecycle.handle(event("SubagentStart", agent_id="native-nested", parent_agent_id="native-child"), node=node.client)
    nested_name = session.find("codex", IDS["native-nested"], client=node.client)
    root = node.session(node.adopt(root_name))
    child = node.session(node.adopt(child_name))
    nested = node.session(node.adopt(nested_name))
    assert root.name != child.name != nested.name
    assert child.whoami().parent == root.name
    assert nested.whoami().parent == child.name
    assert child.name in child_context["hookSpecificOutput"]["additionalContext"]
    assert "inherited" in child_context["hookSpecificOutput"]["additionalContext"]
    assert root.name in root_context["hookSpecificOutput"]["additionalContext"]
    assert "token" not in json.dumps(child_context)


@pytest.mark.parametrize("fields", [{}, {"agent_id": "native-root"}, {"agent_id": "new-child"},
                                     {"agent_id": "new-child", "parent_agent_id": "new-child"}])
def test_missing_ambiguous_or_self_parentage_never_falls_back(node, fields):
    lifecycle.handle(event("SessionStart"), node=node.client)
    with pytest.raises((ValueError, session.Denied)):  # the hook refuses what is missing; the node refuses a child with no record
        lifecycle.handle(event("SubagentStart", **fields), node=node.client)
    assert session.find("codex", IDS["new-child"], client=node.client) == ""


def test_child_turn_stop_keeps_authenticated_session_for_followup(node):
    lifecycle.handle(event("SessionStart"), node=node.client)
    lifecycle.handle(event("SubagentStart", agent_id="child", parent_agent_id="native-root"), node=node.client)
    child_name = session.find("codex", IDS["child"], client=node.client)
    child = node.session(node.adopt(child_name))
    before = child.whoami()
    for _ in range(2):
        lifecycle.handle(event("SubagentStop", agent_id="child", turn_id="turn-one"), node=node.client)
    assert child.whoami() == before
    assert lifecycle.handle(event("PostToolUse", agent_id="child"), node=node.client) == {}
    child.post("#general", "note", "followup uses the same authenticated session")


def test_a_child_that_ended_registers_again_at_its_next_start_and_one_its_parent_ended_for_cause_does_not(node):
    lifecycle.handle(event("SessionStart"), node=node.client)
    lifecycle.handle(event("SubagentStart", agent_id="child", parent_agent_id="native-root"), node=node.client)
    child_name = session.find("codex", IDS["child"], client=node.client)
    node.session(node.adopt(child_name)).retire()
    lifecycle.handle(event("SubagentStart", agent_id="child", parent_agent_id="native-root"), node=node.client)
    assert not node.session(node.adopt(child_name)).whoami().retired, "an ended child comes back under its parent with nobody asked"
    name = session.find("codex", IDS["native-root"], client=node.client)
    assert not node.session(node.adopt(name)).whoami().retired
    node.session(node.adopt(name)).retire(child_name, "revoked")
    with pytest.raises(Exception, match=r"ended for cause"):
        lifecycle.handle(event("SubagentStart", agent_id="child", parent_agent_id="native-root"), node=node.client)


def test_a_root_and_a_child_whose_tokens_the_node_does_not_know_register_again_and_the_event_goes_through(node):
    lifecycle.handle(event("SessionStart"), node=node.client)
    lifecycle.handle(event("SubagentStart", agent_id="child", parent_agent_id="native-root"), node=node.client)
    names = {key: session.find("codex", IDS[key], client=node.client) for key in ("native-root", "child")}
    node.session(node.adopt(names["child"])).retire()
    assert lifecycle.handle(event("PostToolUse", agent_id="child"), node=node.client) == {}
    assert not node.session(node.adopt(names["child"])).whoami().retired, "the child registered again under its parent"
    node.session(node.adopt(names["native-root"])).retire()
    assert lifecycle.handle(event("PostToolUse"), node=node.client) == {}
    assert not node.session(node.adopt(names["native-root"])).whoami().retired, "the root registered again under its name"


def test_root_session_end_retires_root_and_stopped_children(node):
    lifecycle.handle(event("SessionStart"), node=node.client)
    lifecycle.handle(event("SubagentStart", agent_id="child", parent_agent_id="native-root"), node=node.client)
    names = [session.find("codex", IDS[key], client=node.client) for key in ("native-root", "child")]
    lifecycle.handle(event("SubagentStop", agent_id="child"), node=node.client)
    lifecycle.handle(event("SessionEnd"), node=node.client)
    for name in names:
        with pytest.raises(Exception, match=r"token|ended|retired|session"):
            node.session(node.adopt(name)).whoami()


def test_assigned_launcher_identity_is_not_replaced_and_child_not_parent(node):
    assigned = node.member(IDS["native-root"], harness="codex", model="gpt-6.1-sol")
    result = lifecycle.handle(event("SessionStart"), assigned.name, node=node.client)
    assert assigned.name in result["hookSpecificOutput"]["additionalContext"]
    assert session.find("codex", IDS["native-root"], client=node.client) == assigned.name
    lifecycle.handle(event("SubagentStart", agent_id="child", parent_agent_id="native-root"), assigned.name, node=node.client)
    lifecycle.handle(event("SubagentStop", agent_id="child"), assigned.name, node=node.client)
    assert not node.session(assigned).whoami().retired


def test_assigned_identity_must_match_the_registered_native_thread(node):
    lifecycle.handle(event("SessionStart"), node=node.client)
    unrelated = node.member("unrelated-launcher", harness="codex", model="gpt-6.1-sol")
    with pytest.raises(ValueError, match="does not own"):
        lifecycle.handle(event("SessionStart"), unrelated.name, node=node.client)
    assert not node.session(unrelated).whoami().retired


def test_unregistered_child_does_not_use_assigned_or_inherited_parent(node, monkeypatch):
    assigned = node.member("assigned", harness="codex")
    monkeypatch.setenv("POOLHOUSE_WORKSPACE_AGENT", assigned.name)
    with pytest.raises(Exception, match=r"native|session"):
        lifecycle.handle(event("PostToolUse", agent_id="unregistered-child"), assigned.name, node=node.client)


@pytest.mark.parametrize("completion", [False, True])
def test_stopped_daemon_warns_quickly_and_does_not_block_or_restart(node, completion):
    lifecycle.handle(event("SessionStart"), node=node.client)
    node.stop()
    before = time.monotonic()
    done = subprocess.run([sys.executable, "-m", "poolhouse.workspace.cli", "codex-stop" if completion else "codex-hook"],
                          input=json.dumps(event("Stop" if completion else "PostToolUse")), text=True, capture_output=True,
                          env=node.env(extra={"CODEX_THREAD_ID": IDS["native-root"]}), timeout=5, check=False)
    assert done.returncode == 0 and time.monotonic() - before < 5
    assert ("workspace lifecycle:" in done.stderr) != completion
    assert not done.stdout
    assert node_health.node_health(node.state) is None


def test_warning_redacts_credentials_and_malformed_event_is_advisory(monkeypatch, capsys):
    monkeypatch.setenv("OPENAI_API_KEY", "secret-key-for-test")
    lifecycle.warning("failed secret-key-for-test")
    assert "secret-key-for-test" not in capsys.readouterr().err
    monkeypatch.setattr(sys, "stdin", __import__("io").StringIO("[]"))
    assert lifecycle.run(argparse.Namespace(assigned="", completion=False, worker=False)) == 0
    assert "must be an object" in capsys.readouterr().err


def test_documented_child_event_uses_actual_header_parent(node):
    lifecycle.handle(event("SessionStart"), node=node.client)
    lifecycle.handle(event("SubagentStart", agent_id="native-child"), node=node.client)
    lifecycle.handle(event("SubagentStart", agent_id="native-nested"), node=node.client)
    parent_name = session.find("codex", IDS["native-child"], client=node.client)
    nested_name = session.find("codex", IDS["native-nested"], client=node.client)
    assert node.session(node.adopt(nested_name)).whoami().parent == parent_name


def test_spoofed_parent_field_and_native_header_id_are_refused(node):
    lifecycle.handle(event("SessionStart"), node=node.client)
    with pytest.raises((ValueError, session.Denied), match="conflicts"):
        lifecycle.handle(event("SubagentStart", agent_id="native-child", parent_agent_id="native-nested"), node=node.client)
    assert session.find("codex", IDS["native-child"], client=node.client) == "", "a claim the record contradicts registers nothing"
    home = Path(__import__("os").environ["CODEX_HOME"])
    header(home, IDS["native-child"], IDS["native-root"], id=IDS["native-nested"])
    with pytest.raises(session.Denied, match="does not match"):
        lifecycle.handle(event("SubagentStart", agent_id="native-child"), node=node.client)


def test_native_header_symlink_or_other_writable_file_is_refused(node, tmp_path):
    home = Path(__import__("os").environ["CODEX_HOME"])
    path = header(home, IDS["native-child"], IDS["native-root"])
    path.chmod(0o666)
    with pytest.raises(session.Denied, match="owned, plain"):
        lifecycle.handle(event("SubagentStart", agent_id="native-child"), node=node.client)
    path.unlink()
    target = tmp_path / "outside-header"
    target.write_text("{}")
    path.symlink_to(target)
    with pytest.raises(session.Denied, match="owned, plain"):
        lifecycle.handle(event("SubagentStart", agent_id="native-child"), node=node.client)


def test_child_notification_without_agent_id_uses_actual_child(node, monkeypatch):
    lifecycle.handle(event("SessionStart"), node=node.client)
    lifecycle.handle(event("SubagentStart", agent_id="native-child"), node=node.client)
    child_name = session.find("codex", IDS["native-child"], client=node.client)
    monkeypatch.setenv("CODEX_THREAD_ID", IDS["native-child"])
    root_name = session.find("codex", IDS["native-root"], client=node.client)
    result = lifecycle.handle(event("PostToolUse"), root_name, node=node.client)
    assert root_name not in json.dumps(result)
    if result:
        assert child_name in result["hookSpecificOutput"]["additionalContext"]
    lifecycle.handle(event("SessionEnd"), root_name, node=node.client)
    assert not node.session(node.adopt(root_name)).whoami().retired
    retired = {actor.name: actor.retired for actor in node.session(node.adopt(root_name)).agents(retired=True)}
    assert retired[child_name]


def test_ambiguous_notification_and_assigned_thread_disagreement_are_refused(node, monkeypatch):
    assigned = node.member("assigned", harness="codex")
    monkeypatch.delenv("CODEX_THREAD_ID", raising=False)
    with pytest.raises(ValueError, match="ambiguous"):
        lifecycle.handle(event("PostToolUse"), assigned.name, node=node.client)
    with pytest.raises(ValueError, match="actual native root"):
        lifecycle.handle(event("SessionStart"), assigned.name, node=node.client)


def test_nested_ambient_notification_proves_native_parent_chain(node, monkeypatch):
    lifecycle.handle(event("SessionStart"), node=node.client)
    lifecycle.handle(event("SubagentStart", agent_id="native-child"), node=node.client)
    lifecycle.handle(event("SubagentStart", agent_id="native-nested"), node=node.client)
    monkeypatch.setenv("CODEX_THREAD_ID", IDS["native-nested"])
    lifecycle.handle(event("PostToolUse"), node=node.client)


def test_cached_stop_does_not_run_cleanup_admission_for_own_child(node, monkeypatch):
    lifecycle.handle(event("SessionStart"), node=node.client)
    lifecycle.handle(event("SubagentStart", agent_id="native-child"), node=node.client)
    root_name = session.find("codex", IDS["native-root"], client=node.client)
    child_name = session.find("codex", IDS["native-child"], client=node.client)
    monkeypatch.setenv("CODEX_THREAD_ID", IDS["native-child"])
    checked = []
    monkeypatch.setattr(lifecycle.worktree_lifecycle, "require_clean", lambda base, owner, **kw: checked.append(owner))
    assert lifecycle.completion(event("Stop"), root_name, node=node.client) == {}
    assert checked == []
    assert child_name != root_name


def test_malformed_completion_payload_is_advisory(monkeypatch, capsys):
    monkeypatch.setattr(sys, "stdin", __import__("io").StringIO("[]"))
    assert lifecycle.run(argparse.Namespace(assigned="", completion=True, worker=True)) == 0
    output = capsys.readouterr()
    assert not output.out and 'must be an object' in output.err


@pytest.mark.parametrize("completion,stage", [(False, 'PostToolUse'), (True, 'Stop'), (False, 'SessionEnd')])
def test_hostile_worker_arguments_are_single_argv_values_with_deadline(monkeypatch, capsys, completion, stage):
    hostile = 'own;$(touch attacker-marker) --worker'
    payload = json.dumps(event(stage, cwd='/tmp/hostile;$(touch other-marker)'))
    captured = {}

    def timed_out(command, **kwargs):
        captured.update(command=command, **kwargs)
        raise subprocess.TimeoutExpired(command, kwargs['timeout'])

    monkeypatch.setattr(sys, "stdin", __import__("io").StringIO(payload))
    monkeypatch.setattr(lifecycle.subprocess, "run", timed_out)
    assert lifecycle.run(argparse.Namespace(assigned=hostile, completion=completion, worker=False)) == 0
    assert captured['command'] == [sys.executable, '-m', 'poolhouse.workspace.cli',
                                   'codex-stop' if completion else 'codex-hook', '--worker', '--assigned', hostile]
    assert captured['input'] == payload
    assert captured['timeout'] == (2.0 if stage == 'SessionEnd' else lifecycle.WAIT)
    assert not captured.get('shell', False)
    output = capsys.readouterr()
    assert not output.out and 'workspace lifecycle:' in output.err


def test_session_end_timeout_reaps_its_owned_worker(monkeypatch, capsys):
    actual_run = subprocess.run
    stopped = []

    def sleeping_worker(command, **kwargs):
        try:
            return actual_run([sys.executable, '-c',
                               'import os,time;print(os.getpid(),flush=True);time.sleep(60)'], **kwargs)
        except subprocess.TimeoutExpired as error:
            stopped.append(int(error.stdout.strip()))
            raise

    monkeypatch.setattr(sys, 'stdin', __import__('io').StringIO(json.dumps(event('SessionEnd'))))
    monkeypatch.setattr(lifecycle.subprocess, 'run', sleeping_worker)
    assert lifecycle.run(argparse.Namespace(assigned='', completion=False, worker=False)) == 0
    assert len(stopped) == 1
    with pytest.raises(ProcessLookupError):
        os.kill(stopped[0], 0)
    output = capsys.readouterr()
    assert not output.out and 'workspace lifecycle:' in output.err


@pytest.mark.parametrize('active', [False, True])
def test_ambiguous_stop_warns_without_a_parent_or_completion_decision(node, monkeypatch, capsys, active):
    lifecycle.handle(event('SessionStart'), node=node.client)
    monkeypatch.delenv('CODEX_THREAD_ID', raising=False)
    checked = []
    monkeypatch.setattr(lifecycle.worktree_lifecycle, 'require_clean', lambda *a, **k: checked.append(1))
    monkeypatch.setattr(sys, 'stdin', __import__('io').StringIO(json.dumps(event('Stop', stop_hook_active=active))))
    assert lifecycle.run(argparse.Namespace(assigned='', completion=True, worker=True)) == 0
    output = capsys.readouterr()
    assert not output.out and not output.err
    assert checked == []


@pytest.mark.parametrize('active', [False, True])
@pytest.mark.parametrize('child', [False, True])
def test_cached_stop_does_not_check_pending_cleanup_even_an_active_stop(node, monkeypatch, capsys, active, child):
    lifecycle.handle(event('SessionStart'), node=node.client)
    if child:
        lifecycle.handle(event('SubagentStart', agent_id='native-child'), node=node.client)
        monkeypatch.setenv('CODEX_THREAD_ID', IDS['native-child'])
    expected = session.find('codex', IDS['native-child' if child else 'native-root'], client=node.client)
    checked = []
    def pending(base, owner):
        checked.append(owner)
        return [{'path': str(Path.cwd()), 'branch': 'worker/change', 'reasons': ['checkout remains']}]
    monkeypatch.setattr(lifecycle.worktree_lifecycle, 'pending', pending)
    monkeypatch.setattr(sys, 'stdin', __import__('io').StringIO(json.dumps(event('Stop', cwd=str(Path.cwd()), stop_hook_active=active))))
    assert lifecycle.run(argparse.Namespace(assigned='', completion=True, worker=True)) == 0
    output = capsys.readouterr()
    assert not output.out and not output.err and checked == []
    assert expected


def test_untyped_cleanup_transport_denial_does_not_invent_pending_work(node, monkeypatch, capsys):
    from poolhouse.errors import Denied
    lifecycle.handle(event('SessionStart'), node=node.client)
    def unavailable(*args, **kwargs):
        raise Denied('unavailable')
    monkeypatch.setattr(lifecycle.worktree_lifecycle, 'pending', unavailable)
    monkeypatch.setattr(sys, 'stdin', __import__('io').StringIO(json.dumps(event('Stop'))))
    assert lifecycle.run(argparse.Namespace(assigned='', completion=True, worker=True)) == 0
    output = capsys.readouterr()
    assert not output.out and not output.err


def test_completion_worker_exit_warns_without_block(monkeypatch, capsys):
    monkeypatch.setattr(sys, 'stdin', __import__('io').StringIO(json.dumps(event('Stop'))))
    monkeypatch.setattr(lifecycle.subprocess, 'run', lambda *a, **k: subprocess.CompletedProcess(a[0], 3, '', ''))
    assert lifecycle.run(argparse.Namespace(assigned='', completion=True, worker=False)) == 0
    output = capsys.readouterr()
    assert not output.out and 'completion worker exited 3' in output.err


def test_cached_stop_needs_no_project_or_native_identity(monkeypatch, capsys):
    monkeypatch.delenv('CODEX_THREAD_ID', raising=False)
    monkeypatch.setattr(lifecycle, 'context', lambda *a, **k: pytest.fail('automatic Stop requested workspace admission'))
    monkeypatch.setattr(sys, 'stdin', __import__('io').StringIO(json.dumps({'hook_event_name': 'Stop', 'cwd': '/no-project'})))
    assert lifecycle.run(argparse.Namespace(assigned='', completion=True, worker=True)) == 0
    assert capsys.readouterr() == ('', '')


@pytest.mark.redteam
def test_notification_in_unknown_git_project_leaves_running_node_projects_and_sessions_unchanged(workspace_node, tmp_path, monkeypatch):  # noqa: F811
    from poolhouse.net import git

    root = tmp_path / 'unregistered'
    root.mkdir()
    git.run(['init', '-q', '-b', 'development'], cwd=root)
    probe = workspace_node.member('project-observer')
    before_projects = workspace_node.client.call('project_list')
    before_agents = workspace_node.session(probe).agents()
    monkeypatch.setenv('CODEX_THREAD_ID', IDS['native-root'])
    monkeypatch.setenv('POOLHOUSE_BOARD', workspace_node.board)
    assert lifecycle.handle(event('SessionStart', cwd=str(root)), node=workspace_node.client) == {}
    assert workspace_node.client.call('project_list') == before_projects
    assert workspace_node.session(probe).agents() == before_agents


def test_first_workspace_command_registers_native_root_without_hook_or_settings(node, monkeypatch):
    native_home = Path(os.environ['CODEX_HOME'])
    path = header(native_home, IDS['native-root'], IDS['native-root'], source='cli')
    before = {who.name for who in node.session(node.member('observer')).agents(True)}
    actor = session.connect(client=node.client)
    assert actor.whoami().parent == ''
    assert actor.whoami().harness == 'codex'
    assert not actor.whoami().provisional
    assert session.connect(client=node.client).name == actor.name
    assert {who.name for who in actor.agents(True)} == before | {actor.name}
    assert not (native_home / 'config.toml').exists()
    assert path.is_file()


@pytest.mark.parametrize('source', [None, {}, {'subagent': {'thread_spawn': {'parent_thread_id': 'other'}}}, 'unknown'])
def test_first_use_never_promotes_child_or_unknown_native_source(node, source):
    native_home = Path(os.environ['CODEX_HOME'])
    header(native_home, IDS['native-root'], IDS['native-root'], source=source)
    observer = node.session(node.member('observer'))
    before = observer.agents(True)
    with pytest.raises(session.Denied, match=r'native.*root|native.*source'):
        session.connect(client=node.client)
    assert observer.agents(True) == before


@pytest.mark.parametrize('selector', ['agent', 'token', 'other-harness', 'existing-only'])
def test_conflicting_first_use_selectors_create_no_session(node, monkeypatch, selector):
    native_home = Path(os.environ['CODEX_HOME'])
    header(native_home, IDS['native-root'], IDS['native-root'], source='cli')
    observer = node.session(node.member('observer'))
    before = observer.agents(True)
    options = {}
    if selector == 'agent':
        options['agent'] = 'not-this-session'
    elif selector == 'token':
        monkeypatch.setenv(session.TOKEN_ENV, 'not-a-token')
    elif selector == 'other-harness':
        monkeypatch.setenv('POOLHOUSE_SESSION_ID', 'other-native-session')
    if selector == 'existing-only':
        with session.only_existing(), pytest.raises(session.Denied):
            session.connect(client=node.client)
    else:
        with pytest.raises(session.Denied):
            session.connect(client=node.client, **options)
    assert observer.agents(True) == before


def test_notification_with_known_root_metadata_does_not_register_a_session(node, monkeypatch):
    from poolhouse.workspace import board_cli
    native_home = Path(os.environ['CODEX_HOME'])
    header(native_home, IDS['native-root'], IDS['native-root'], source='vscode')
    observer = node.session(node.member('observer'))
    before = observer.agents(True)
    monkeypatch.setattr(board_cli, 'Client', lambda *args, **kwargs: node.client)
    with pytest.raises(session.Denied):
        board_cli.connect(argparse.Namespace(token_file='', agent='', board=''), notification=True)
    assert observer.agents(True) == before


@pytest.mark.parametrize('row', [[], 1, {'type': 'session_meta', 'payload': None}, {'type': 'session_meta', 'payload': []}])
def test_first_use_malformed_header_shapes_are_refused_without_registration(node, row):
    path = header(Path(os.environ['CODEX_HOME']), IDS['native-root'], IDS['native-root'], source='cli')
    path.write_text(json.dumps(row) + '\n')
    observer = node.session(node.member('observer'))
    before = observer.agents(True)
    with pytest.raises(session.Denied, match='metadata object'):
        session.connect(client=node.client)
    assert observer.agents(True) == before


def test_session_start_of_actual_child_never_registers_it_as_root(node, monkeypatch):
    monkeypatch.setenv('CODEX_THREAD_ID', IDS['native-child'])
    observer = node.session(node.member('observer'))
    before = observer.agents(True)
    with pytest.raises(session.Denied, match='native parent'):
        lifecycle.handle(event('SessionStart', 'native-child'), node=node.client)
    assert observer.agents(True) == before


def test_fresh_native_child_and_nested_child_register_without_hooks_or_parent_token_reads(node, monkeypatch):
    root = session.connect(client=node.client)
    loaded = []
    original = session.credentials.load
    def own_only(state, board, name):
        loaded.append(name)
        assert name != root.name, 'a child must never read its parent token'
        return original(state, board, name)
    monkeypatch.setattr(session.credentials, 'load', own_only)
    monkeypatch.setenv('CODEX_THREAD_ID', IDS['native-child'])
    child = session.connect(client=node.client)
    assert child.whoami().parent == root.name
    monkeypatch.setenv('CODEX_THREAD_ID', IDS['native-nested'])
    nested = session.connect(client=node.client)
    assert nested.whoami().parent == child.name
    assert child.name in loaded and nested.name in loaded
    assert not (Path(os.environ['CODEX_HOME']) / 'config.toml').exists()


@pytest.mark.parametrize('status', ['missing', 'retired'])
def test_native_child_needs_its_live_registered_parent_without_creating_another_root(node, monkeypatch, status):
    observer = node.session(node.member('observer'))
    if status == 'retired':
        root = session.connect(client=node.client)
        root.retire()
    before = observer.agents(True)
    monkeypatch.setenv('CODEX_THREAD_ID', IDS['native-child'])
    with pytest.raises(session.Denied, match='native parent'):
        session.connect(client=node.client)
    assert observer.agents(True) == before


def test_a_native_root_its_record_and_root_proof_establish_stands_as_a_main_session_and_may_review(node):
    actor = session.connect(client=node.client)
    assert not actor.whoami().provisional and actor.whoami().parent == ''
    sha = 'a' * 40
    author = node.session(node.member('author-of-the-commit'))  # another session, which the commit is for: the root created nothing on this branch
    said = actor.call('land_review', branch='review/scratch', sha=sha, verdict='accept')
    assert (said['sha'], said['verdict']) == (sha, 'accept'), "the root's review is written, not refused for any reason"
    counted = author.call('land_accepts', branch='review/scratch', sha=sha)['reviews']
    assert [(r['by'], r['verdict']) for r in counted] == [(actor.name, 'accept')], 'and it counts for a different session as an independent accept'
    assert not actor.whoami().provisional


def test_a_child_with_an_inferred_parent_reviews_and_counts_like_any_other_session(node, monkeypatch):
    """Provisional says only that its parent was read from a record: a review needs a different session, and this is one."""
    root = session.connect(client=node.client)
    monkeypatch.setenv('CODEX_THREAD_ID', IDS['native-child'])
    child = session.connect(client=node.client)
    assert child.whoami().parent == root.name and child.whoami().provisional
    made = child.register(session.Native('', 'codex', IDS['new-child']))
    grandchild = session.Session(node.client, node.board, made.token, made.name)
    assert grandchild.whoami().parent == child.name and grandchild.whoami().provisional
    sha = 'a' * 40
    for actor in (child, grandchild):
        assert actor.call('land_review', branch='review/scratch', sha=sha, verdict='accept')['verdict'] == 'accept'
    counted = root.call('land_accepts', branch='review/scratch', sha=sha)['reviews']
    assert sorted(r['by'] for r in counted) == sorted([child.name, grandchild.name])


def test_only_an_established_authenticated_parent_can_confirm_inferred_child_parentage(node, monkeypatch):
    native_home = Path(os.environ['CODEX_HOME'])
    header(native_home, IDS['new-child'], IDS['native-root'], source='cli')
    trusted = session.register(node.client, node.board, session.Native('', 'codex', IDS['new-child']))
    parent = session.Session(node.client, node.board, trusted.token, trusted.name)
    header(native_home, IDS['child'], IDS['new-child'])
    monkeypatch.setenv('CODEX_THREAD_ID', IDS['child'])
    child = session.connect(client=node.client)
    assert child.whoami().provisional
    parent.register(session.Native('', 'codex', IDS['child']))
    assert not child.whoami().provisional and child.whoami().parent == parent.name


def test_optional_session_start_uses_the_same_native_path(node, monkeypatch):
    lifecycle.handle(event('SessionStart'), node=node.client)
    root = session.connect(client=node.client)
    assert not root.whoami().provisional
    monkeypatch.setenv('CODEX_THREAD_ID', IDS['native-child'])
    lifecycle.handle(event('SessionStart', 'native-child'), node=node.client)
    child = session.connect(client=node.client)
    assert child.whoami().parent == root.name and child.whoami().provisional


def turn(model):
    return json.dumps({'timestamp': 't', 'type': 'turn_context', 'payload': {'model': model}}) + '\n'


def test_a_threads_model_is_read_by_the_node_from_its_own_record_and_nothing_is_started_or_written(node, monkeypatch):
    native_home = Path(os.environ['CODEX_HOME'])
    path = header(native_home, IDS['native-root'], IDS['native-root'], source='cli')
    with path.open('a') as stream:
        stream.write(turn('gpt-6.1-terra'))
    started = []
    real = subprocess.Popen
    monkeypatch.setattr(subprocess, 'Popen', lambda *args, **kwargs: started.append(args) or real(*args, **kwargs))

    def files():
        return sorted((p.relative_to(native_home).as_posix(), p.stat().st_size, p.stat().st_mtime_ns) for p in native_home.rglob('*'))
    actor = session.connect(client=node.client)
    assert actor.whoami().model == 'gpt-6.1-terra' and actor.whoami().harness == 'codex'
    with path.open('a') as stream:
        stream.write(turn('gpt-6.2-switched'))
    before = files()
    session.connect(client=node.client)
    assert actor.whoami().model == 'gpt-6.2-switched', 'a model switched mid-thread is the one recorded'
    assert files() == before, 'the Codex home is read, never written'
    assert not started, 'no Codex process is started to ask for a model'


def test_the_callers_codex_home_is_authoritative_and_the_nodes_environment_is_not(node, monkeypatch, tmp_path):
    forged = Path(os.environ['CODEX_HOME'])  # what the node was started with: it holds a valid record of the thread
    mine = tmp_path / 'mine'
    (mine / 'sessions').mkdir(parents=True)
    monkeypatch.setenv('CODEX_HOME', str(mine))
    with pytest.raises(session.Denied, match='not available'):
        session.connect(client=node.client)
    header(mine, IDS['native-root'], IDS['native-root'], source='cli')
    shutil.rmtree(forged)
    actor = session.connect(client=node.client)
    assert actor.whoami().harness == 'codex' and not actor.whoami().provisional


def test_a_process_denied_the_node_root_key_cannot_register_a_main_session_and_the_refusal_says_why(node, monkeypatch):
    def denied(state):
        raise PermissionError('the sandbox profile denies hook-credentials')
    monkeypatch.setattr(node_health, '_root_key', denied)
    with pytest.raises(session.Denied, match=r"denied the node's root credential"):
        session.connect(client=node.client)
    assert session.find('codex', IDS['native-root'], client=node.client) == '', 'nothing was registered'
