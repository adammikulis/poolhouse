"""Claude event hooks record claimed models and provide nonblocking subagent context."""

from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from poolhouse.board import session as board_session
from poolhouse.net import git

pytest_plugins = ["node_kit"]
ROOT = Path(__file__).resolve().parents[1]
HOOKS = ROOT / 'scripts/hooks'


@pytest.fixture
def commands(tmp_path, monkeypatch, workspace_node):
    owner = workspace_node.member('notification-project-owner')
    workspace_node.allow(owner, 'source_add')
    workspace_node.client.call('project_add', '', owner.token, id=workspace_node.board,
                               kind='folder', path=str(tmp_path))
    directory = tmp_path / 'bin'
    directory.mkdir()
    executable = directory / 'poolhouse-workspace'
    executable.write_text(f'''#!{sys.executable}
import json, os, sys
from pathlib import Path
path = Path(os.environ['HOOK_CALLS'])
calls = json.loads(path.read_text()) if path.exists() else []
calls.append(dict(argv=sys.argv[1:], session=os.environ.get('POOLHOUSE_SESSION_ID'), agent=os.environ.get('POOLHOUSE_WORKSPACE_AGENT'), harness=os.environ.get('POOLHOUSE_SESSION_HARNESS')))
path.write_text(json.dumps(calls))
if sys.argv[1:2] == ['spawn'] and not os.environ.get('HOOK_FAILURE'):
    print(json.dumps(dict(id='claude-aaaaaa', parent='claude-bbbbbb', board='demo')))
    raise SystemExit(0)
if os.environ.get('HOOK_FAILURE'):
    print(os.environ['HOOK_FAILURE'], file=sys.stderr)
    raise SystemExit(3)
print('Authenticated parent brief: hello-model; claims and independent review required')
''')
    executable.chmod(0o700)
    binary = shutil.which('git')
    assert binary, 'hook tests require installed Git'
    (directory / 'git').symlink_to(binary)
    calls = tmp_path / 'calls.json'
    tree = tmp_path / 'tree'
    shutil.copytree(ROOT / 'scripts/hooks', tree / 'scripts/hooks')
    (tree / 'src').symlink_to(ROOT / 'src')
    monkeypatch.setitem(globals(), 'HOOKS', tree / 'scripts/hooks')
    # Outside any checkout, so the hooks report no worktrees of the real one; beside the commands' folder, since a program is
    # never looked up below the folder a process stands in.
    (tmp_path / 'work').mkdir()
    monkeypatch.chdir(tmp_path / 'work')
    monkeypatch.setenv('PATH', str(directory))
    monkeypatch.setenv('HOOK_CALLS', str(calls))
    monkeypatch.setenv('POOLHOUSE_HOOK_STATE', str(tmp_path / 'hookstate'))
    monkeypatch.delenv('ANTHROPIC_MODEL', raising=False)
    return directory, calls


def invoke(name, event):
    return subprocess.run([sys.executable, str(HOOKS / name)], input=json.dumps(event),
                          text=True, capture_output=True, timeout=40, check=False)


@pytest.mark.parametrize('model', ['claude-sonnet-4-6', {'id': 'claude-opus-4-6'}, 'Qwen/Qwen3-Coder-30B'])
def test_session_event_forwards_exact_model_as_a_claim(commands, model):
    _, calls = commands
    done = invoke('claude-session-start', {'model': model, 'session_id': 'native-main-1'})
    assert done.returncode == 0 and not done.stderr
    records = json.loads(calls.read_text())
    assert records[0]['session'] == 'native-main-1' and records[0]['harness'] == 'claude-code'
    assert {r['agent'] for r in records} == {records[0]['agent']} and re.fullmatch(r'[a-z]+-[0-9a-f]{6}', records[0]['agent'])
    assert [r['argv'][0] for r in records[1:]] == ['inbox']
    context = json.loads(done.stdout)['hookSpecificOutput']
    assert context['hookEventName'] == 'SessionStart' and 'Authenticated parent brief' in context['additionalContext']
    assert records[0]['argv'] == ['whoami', '--model',
                                           model['id'] if isinstance(model, dict) else model,
                                           '--harness', 'claude-code']


def test_session_uses_reported_environment_model_when_event_omits_it(commands, monkeypatch):
    monkeypatch.setenv('ANTHROPIC_MODEL', 'claude-haiku-4-5')
    _, calls = commands
    assert invoke('claude-session-start', {'session_id': 'native-env-model'}).returncode == 0
    assert json.loads(calls.read_text())[0]['argv'][2] == 'claude-haiku-4-5'


def test_missing_model_registers_session_without_guessing_and_explains_it(commands):
    _, calls = commands
    done = invoke('claude-session-start', {'session_id': 'native-with-unknown-model'})
    assert done.returncode == 0
    records = json.loads(calls.read_text())
    assert records[0]['argv'] == ['whoami', '--harness', 'claude-code']
    assert records[0]['session'] == 'native-with-unknown-model' and records[0]['agent'].startswith('agent-')
    assert 'model unavailable' in done.stderr and 'no model claim recorded' in done.stderr


@pytest.mark.parametrize('name', ['claude-session-start', 'claude-subagent-start'])
@pytest.mark.redteam
def test_unavailable_workspace_is_nonblocking_with_redacted_reason(commands, monkeypatch, tmp_path, name):
    monkeypatch.setenv('HOOK_FAILURE', 'Denied: daemon unavailable poolhouse-ws1.actor.syntheticSecret123 poolhouse-sk1.syntheticPool123')
    done = invoke(name, {'model': 'claude-sonnet-4-6', 'cwd': str(tmp_path),
                         'session_id': 'native-outage', 'agent_id': 'abc123'})
    assert done.returncode == 0 and 'command exited 3' in done.stderr and 'daemon unavailable' in done.stderr
    assert 'syntheticSecret123' not in done.stderr and 'syntheticPool123' not in done.stderr
    assert '[REDACTED:workspace-token]' in done.stderr and '[REDACTED:pool-token]' in done.stderr


@pytest.mark.parametrize('name', ['claude-session-start', 'claude-subagent-start'])
def test_missing_workspace_executable_is_nonblocking_and_explained(commands, name, tmp_path):
    directory, _ = commands
    (directory / 'poolhouse-workspace').unlink()
    done = invoke(name, {'model': 'claude-sonnet-4-6', 'cwd': str(tmp_path), 'session_id': 'native-missing-cli',
                         'agent_id': 'abc123'})
    assert done.returncode == 0 and 'poolhouse-workspace' in done.stderr and 'No such file' in done.stderr


def test_subagent_event_includes_brief_and_actual_primary_branch_rules(commands, tmp_path, workspace_node):
    repository = tmp_path / 'project'
    git.run(['init', '-b', 'development', str(repository)])
    child = workspace_node.member('abcdef12345', model='claude-haiku-4-5').name
    done = invoke('claude-subagent-start', {'agent_type': 'Explore', 'agent_id': 'abcdef12345', 'session_id': 'native-parent', 'cwd': str(repository)})
    assert done.returncode == 0 and not done.stderr
    output = json.loads(done.stdout)['hookSpecificOutput']
    assert output['hookEventName'] == 'SubagentStart'
    context = output['additionalContext']
    assert 'Authenticated parent brief' in context
    assert f'primary checkout {repository.resolve()} is on the development branch development' in context
    assert 'Acquire authenticated claims before mutation' in context and 'separate sibling worktrees' in context
    records = json.loads(commands[1].read_text())
    assert [record['argv'] for record in records] == [
        ['spawn', '--session', 'abcdef12345', '--harness', 'claude-code', '--json'],
        ['subscribe', 'agent', 'claude-aaaaaa', '--mode', 'inbox', '--force'],
        ['brief', '--registered']]
    assert records[0]['session'] == 'native-parent' and records[0]['harness'] == 'claude-code'
    assert records[0]['agent'] == records[1]['agent'] != child
    assert records[2]['agent'] == child


def test_the_module_every_hook_imports_loads_none_of_the_package():
    # Hooks run on each prompt and tool call under a time limit; the board client alone is hundreds of modules.
    code = (f'import sys; sys.path.insert(0, {str(HOOKS)!r}); import workspace_hook; '
            "print(sorted(m for m in sys.modules if m == 'poolhouse' or m.startswith('poolhouse.')))")
    done = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True, timeout=60, check=False)
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == '[]'


def test_an_attention_event_with_no_check_due_loads_no_board_client(tmp_path, monkeypatch):
    monkeypatch.setenv('POOLHOUSE_HOOK_STATE', str(tmp_path))
    (tmp_path / 'attention').mkdir()
    (tmp_path / 'attention' / 'quiet').write_text(str(time.time()))
    done = subprocess.run([sys.executable, '-X', 'importtime', str(HOOKS / 'claude-lead-attention')],
                          input=json.dumps({'hook_event_name': 'PostToolUse', 'session_id': 'quiet'}),
                          capture_output=True, text=True, timeout=60, check=False)
    assert done.returncode == 0 and done.stdout == ''
    loaded = {line.rsplit('|', 1)[-1].strip() for line in done.stderr.splitlines() if line.startswith('import time:')}
    assert 'workspace_hook' in loaded
    assert not loaded & {'poolhouse.board', 'poolhouse.board.client', 'poolhouse.guard.secrets'}


def test_a_tool_result_longer_than_64_kib_does_not_stop_the_lead_being_told(tmp_path, monkeypatch):
    monkeypatch.setenv('POOLHOUSE_HOOK_STATE', str(tmp_path))
    held = tmp_path / 'attention'
    held.mkdir()
    (held / 'large').write_text(str(time.time()))  # no check is due: the hook only shows what is held
    (held / 'large.text').write_text('a question waits for you')
    done = subprocess.run([sys.executable, str(HOOKS / 'claude-lead-attention')], text=True, capture_output=True, timeout=60,
                          check=False, input=json.dumps({'hook_event_name': 'PostToolUse', 'session_id': 'large',
                                                         'tool_response': {'output': 'x' * 300_000}}))
    assert done.returncode == 0 and not done.stderr, done.stderr
    assert json.loads(done.stdout)['hookSpecificOutput']['additionalContext'] == 'a question waits for you'


@pytest.mark.parametrize('stage', ['SessionStart', 'SubagentStart'])
def test_timeout_warning_is_nonblocking_and_redacts_the_command(monkeypatch, capsys, stage):
    spec = importlib.util.spec_from_file_location('tested_workspace_hook', HOOKS / 'workspace_hook.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired(['poolhouse-workspace', 'poolhouse-ws1.actor.syntheticSecret123'], 30)
    monkeypatch.setattr(module.subprocess, 'run', timeout)
    assert module.run(['poolhouse-workspace', 'whoami'], stage) is None
    warning = capsys.readouterr().err
    assert stage in warning and 'timed out' in warning and 'syntheticSecret123' not in warning


@pytest.mark.parametrize('name', ['claude-session-start', 'claude-subagent-start'])
def test_malformed_events_warn_and_do_not_run_commands(commands, name):
    done = subprocess.run([sys.executable, str(HOOKS / name)], input='not JSON', text=True,
                          capture_output=True, timeout=40, check=False)
    assert done.returncode == 0 and not done.stdout and 'Expecting value' in done.stderr
    assert not commands[1].exists()


def test_repository_claude_settings_wire_the_maintained_event_hooks():
    settings = json.loads((ROOT / '.claude/settings.json').read_text())
    for event, name in [('SessionStart', 'claude-session-start'), ('SubagentStart', 'claude-subagent-start')]:
        hooks = settings['hooks'][event][0]['hooks']
        assert hooks == [{'type': 'command', 'command': f'$CLAUDE_PROJECT_DIR/scripts/hooks/{name}'}]


def test_actual_hooks_record_claimed_metadata_and_authenticated_subagent_brief(tmp_path, monkeypatch, workspace_node):
    # The hooks must run this tree's workspace CLI, not whatever poolhouse-workspace an install put on PATH.
    shim_directory = tmp_path / 'shim'
    shim_directory.mkdir()
    shim = shim_directory / 'poolhouse-workspace'
    shim.write_text(f'#!{sys.executable}\n'
                    'import sys\n'
                    "sys.argv[0] = 'poolhouse-workspace'\n"
                    'from poolhouse.workspace.cli import main\n'
                    'sys.exit(main())\n')
    shim.chmod(0o700)
    git_directory = str(Path(shutil.which('git')).parent)
    monkeypatch.setenv('PATH', os.pathsep.join([str(shim_directory), str(Path(sys.executable).parent), git_directory]))
    monkeypatch.delenv('CODEX_THREAD_ID', raising=False)
    monkeypatch.delenv('CODEX_SESSION_ID', raising=False)
    monkeypatch.delenv('POOLHOUSE_AGENT', raising=False)
    monkeypatch.setenv('PYTHONPATH', str(ROOT / 'src'))
    monkeypatch.setenv('POOLHOUSE_HOOK_STATE', str(tmp_path / 'hookstate'))
    owner = workspace_node.member('notification-project-owner')
    workspace_node.allow(owner, 'source_add')
    workspace_node.client.call('project_add', '', owner.token, id=workspace_node.board,
                               kind='folder', path=str(tmp_path))
    repository = tmp_path / 'project'
    git.run(['init', '-b', 'development', str(repository)])
    git.run(['-c', 'user.name=Hook fixture', '-c', 'user.email=fixture@example.invalid',
             'commit', '--allow-empty', '-m', 'fixture project'], cwd=repository)
    monkeypatch.chdir(repository)
    done = invoke('claude-session-start', {'model': 'claude-sonnet-4-6', 'session_id': 'native-real-1'})
    assert done.returncode == 0 and not done.stderr
    me = board_session.find('claude-code', 'native-real-1', client=workspace_node.client)
    assert re.fullmatch(r'agent-[0-9a-f]{6}', me)
    agents = {a.name: a for a in workspace_node.session(workspace_node.adopt(me)).agents()}
    assert (agents[me].model, agents[me].model_state, agents[me].harness) == ('claude-sonnet-4-6', 'claimed', 'claude-code')
    assert agents[me].family == 'claude'
    brief = invoke('claude-subagent-start', {'agent_type': 'Explore', 'agent_id': 'abcdef12345', 'cwd': str(repository),
                                              'session_id': 'native-real-1'})
    assert brief.returncode == 0 and not brief.stderr
    context = json.loads(brief.stdout)['hookSpecificOutput']['additionalContext']
    child = board_session.find('claude-code', 'abcdef12345', client=workspace_node.client)
    assert re.fullmatch(r'agent-[0-9a-f]{6}', child) and child != me
    assert f'You are the subagent {child}' in context and 'runs every workspace command you type as you' in context
    assert f'spawned by {me}' in context and '--label' not in context
    assert 'Your registration and model are recorded for you' in context
    assert 'Keep the main session ' + me + ' as central coordinator' in context
    assert 'A name grants no rights' in context
    agents = {a.name: a for a in workspace_node.session(workspace_node.adopt(me)).agents()}
    assert agents[child].parent == me
    assert (agents[child].model, agents[child].model_state, agents[child].family) == ('claude-sonnet-4-6', 'inherited', 'claude')
    assert 'Acquire authenticated claims before mutation' in context


def test_session_exports_preserve_native_context_without_global_configuration(commands, tmp_path, monkeypatch):
    root = tmp_path / '.claude'
    directory = root / 'session-env' / 'native-main-1'
    directory.mkdir(parents=True)
    target = directory / 'exports.sh'
    target.write_text('export EXISTING_NATIVE_CONTEXT=preserved\n')
    target.chmod(0o600)
    monkeypatch.setenv('CLAUDE_CONFIG_DIR', str(root))
    monkeypatch.setenv('CLAUDE_ENV_FILE', str(target))
    done = invoke('claude-session-start', {'session_id': 'native-main-1'})
    assert done.returncode == 0 and 'model unavailable' in done.stderr
    text = target.read_text()
    assert 'EXISTING_NATIVE_CONTEXT=preserved' in text
    assert 'export POOLHOUSE_SESSION_ID=native-main-1' in text
    assert 'export POOLHOUSE_SESSION_HARNESS=claude-code' in text
    assert [item['argv'][0] for item in json.loads(commands[1].read_text())] == ['whoami', 'inbox']
    shell = subprocess.run(['/bin/sh', '-c', '. "$1"; poolhouse-workspace whoami',
                            'hook-test', str(target)], capture_output=True, text=True, check=False)
    assert shell.returncode == 0
    recorded = json.loads(commands[1].read_text())[-1]
    assert recorded['session'] == 'native-main-1' and recorded['harness'] == 'claude-code'


def test_every_session_start_leaves_one_copy_of_each_line_and_heals_a_bloated_file(tmp_path, monkeypatch):
    """Claude Code puts the file before every command and, on Windows, runs none once it is too long: startup, resume and compaction
    each added another copy."""
    monkeypatch.syspath_prepend(str(HOOKS))
    import shell_identity
    import workspace_hook

    directory = tmp_path / '.claude' / 'session-env' / 'native-main-1'
    directory.mkdir(parents=True)
    target = directory / 'sessionstart-hook-0.sh'
    monkeypatch.setenv('CLAUDE_CONFIG_DIR', str(tmp_path / '.claude'))
    monkeypatch.setenv('CLAUDE_ENV_FILE', str(target))
    monkeypatch.setenv('POOLHOUSE_HOOK_STATE', str(tmp_path / 'state'))
    current = shell_identity.loader(tmp_path / 'state')
    older = current.replace('_poolhouse_caller=', '_older_poolhouse_caller=', 1)
    stale = '[ -n "${POOLHOUSE_SUBAGENT-}" ] || export POOLHOUSE_WORKSPACE_AGENT=before'
    target.write_bytes('\n'.join(['export OTHER=kept', older, stale, '', older, stale, current, ''] ).encode())
    target.chmod(0o600)
    environment = {'POOLHOUSE_SESSION_ID': 'native-main-1', 'POOLHOUSE_WORKSPACE_AGENT': 'agent-now'}
    for source in ('startup', 'resume', 'compact'):
        event = {'session_id': 'native-main-1', 'source': source}
        workspace_hook.persist_line(event)
        workspace_hook.persist_session(environment, event)
        assert target.read_text().splitlines() == [
            'export OTHER=kept', current,
            '[ -n "${POOLHOUSE_SUBAGENT-}" ] || export POOLHOUSE_SESSION_ID=native-main-1',
            '[ -n "${POOLHOUSE_SUBAGENT-}" ] || export POOLHOUSE_WORKSPACE_AGENT=agent-now'], source
    assert [path.name for path in directory.iterdir()] == [target.name]


@pytest.mark.redteam
@pytest.mark.parametrize('unsafe', ['foreign-session', 'symlink'])
def test_session_exports_refuse_unbound_or_symlinked_files(commands, tmp_path, monkeypatch, unsafe):
    root = tmp_path / '.claude'
    directory = root / 'session-env' / 'native-main-1'
    directory.mkdir(parents=True)
    target = directory / 'exports.sh'
    protected = tmp_path / 'protected'
    protected.write_text('untouched')
    if unsafe == 'symlink':
        target.symlink_to(protected)
    else:
        target = protected
    monkeypatch.setenv('CLAUDE_CONFIG_DIR', str(root))
    monkeypatch.setenv('CLAUDE_ENV_FILE', str(target))
    done = invoke('claude-session-start', {'session_id': 'native-main-1', 'model': 'claude-sonnet-4-6'})
    assert done.returncode == 0 and 'workspace SessionStart:' in done.stderr
    assert protected.read_text() == 'untouched'


def test_child_event_never_registers_main_session(commands):
    done = invoke('claude-session-start', {'session_id': 'parent', 'agent_id': 'child',
                                         'model': 'claude-sonnet-4-6'})
    assert done.returncode == 0
    assert [item['argv'][0] for item in json.loads(commands[1].read_text())] == ['whoami']


@pytest.mark.parametrize('session', ['has space', 'line\nfeed', 'unicode-é', '', 'x' * 257],
                         ids=['whitespace', 'control', 'nonascii', 'empty', 'oversized'])
def test_invalid_native_session_does_not_export_or_register(commands, tmp_path, monkeypatch, session):
    target = tmp_path / 'exports.sh'
    monkeypatch.setenv('CLAUDE_ENV_FILE', str(target))
    done = invoke('claude-session-start', {'session_id': session, 'model': 'claude-sonnet-4-6'})
    assert done.returncode == 0 and 'invalid native session_id' in done.stderr
    assert not target.exists() and not commands[1].exists()


def test_subagent_stop_does_not_claim_done_or_change_identity(commands, tmp_path, workspace_node):
    workspace_node.member('abcdef12345', model='claude-haiku-4-5')
    transcript = tmp_path / 'agent.jsonl'
    transcript.write_text('{"message": {"role": "user"}}\n{"message": {"model": "claude-haiku-4-5"}}\n')
    done = invoke('claude-subagent-stop', {'agent_type': 'Explore', 'agent_id': 'abcdef12345',
                                           'agent_transcript_path': str(transcript),
                                           'last_assistant_message': 'Fixing lint errors'})
    assert done.returncode == 0 and not done.stderr
    assert not commands[1].exists()
    assert transcript.read_text().endswith('{"message": {"model": "claude-haiku-4-5"}}\n')


def test_subagent_stop_preserves_registered_model_without_reading_transcript(commands, tmp_path, monkeypatch, workspace_node):
    monkeypatch.syspath_prepend(str(HOOKS))
    import subagent_records
    transcript = tmp_path / 'agent.jsonl'
    transcript.write_text('{"message": {"model": "claude-haiku-4-5"}}\n')
    for agent, registered in (('abcdef12345', 'claude-haiku-4-5'), ('fedcba54321', 'claude-sonnet-4-6')):
        workspace_node.member(agent, model=registered)
        subagent_records.save(agent, name='claude-aaaaaa', parent='claude-bbbbbb', model=registered)
        commands[1].unlink(missing_ok=True)
        event = {'agent_type': 'Explore', 'agent_id': agent, 'agent_transcript_path': str(transcript)}
        assert invoke('claude-subagent-stop', event).returncode == 0
        assert not commands[1].exists()
        assert subagent_records.load(agent)['model'] == registered
