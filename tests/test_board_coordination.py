"""The Claude lead and its subagents coordinate through the board: owed answers, each subagent's own inbox and name, status."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from dataclasses import replace
from pathlib import Path

import pytest
from node_kit import SRC

from poolhouse import node_supervise
from poolhouse.board import session as board_session
from poolhouse.workspace import agent_display, attention, board_cli, limits, mail_cli

pytest_plugins = ["node_kit"]
HOOKS = Path(__file__).resolve().parents[1] / 'scripts/hooks'
HOUR = 3600.0


@pytest.fixture
def board(workspace_node, monkeypatch, tmp_path):
    """A node with a lead session (native id sess1), senders alice, bob and carol, and the CLI and hooks on PATH."""
    node = workspace_node
    node.lead = node.member('sess1')
    node.alice, node.bob, node.carol = (node.member(n) for n in ('alice', 'bob', 'carol'))
    owner = node.member('notification-project-owner')  # a notification hook says nothing outside a registered project
    node.allow(owner, 'source_add')
    node.client.call('project_add', '', owner.token, id=node.board, kind='folder', path=str(tmp_path))
    binary = tmp_path / 'bin'
    binary.mkdir()
    wrapper = binary / 'poolhouse-workspace'
    wrapper.write_text(f'#!{sys.executable}\nimport sys\nfrom poolhouse.workspace.cli import main\n'
                       'raise SystemExit(main(sys.argv[1:]))\n')
    wrapper.chmod(0o700)
    monkeypatch.chdir(tmp_path)  # outside any checkout, so the hooks report no worktrees of the real one
    monkeypatch.setenv('PATH', f'{binary}{os.pathsep}{os.environ["PATH"]}')
    monkeypatch.setenv('PYTHONPATH', SRC)
    monkeypatch.setenv('POOLHOUSE_HOOK_STATE', str(tmp_path / 'hookstate'))
    monkeypatch.setenv('POOLHOUSE_ATTENTION_WAIT_S', '80')  # the attention check ends within the hook call that starts it
    monkeypatch.setenv('POOLHOUSE_NONINTERACTIVE', '1')
    monkeypatch.setenv('POOLHOUSE_RUNTIME_ENSURE', 'off')
    return node


def run(name, *argv):
    return subprocess.run(['poolhouse-workspace', *argv, '--agent', name], capture_output=True, text=True, timeout=90,
                          check=False)


def hook(name, event):
    return subprocess.run([sys.executable, str(HOOKS / name)], input=json.dumps(event), text=True,
                          capture_output=True, timeout=90, check=False)


def ask(node, kind='question', subject='who publishes', sender=None):
    sent = node.session(sender or node.alice).post(node.lead.name, kind, 'please answer', subject=subject)
    return sent['id'].rsplit(':', 1)[-1]


def later(node, who, seconds):
    """The session of ``who`` as it would be ``seconds`` after now."""
    s = node.session(who)
    s.clock = lambda: time.time() + seconds
    return s


def owed(node, seconds=HOUR):
    return [o['seq'] for o in board_cli.unanswered(later(node, node.lead, seconds))]


def test_unanswered_lists_old_requests_and_drops_answered_ones(board):
    old = ask(board)
    spoken = ask(board, sender=board.bob)
    replied = ask(board, sender=board.carol)
    lead = board.session(board.lead)
    lead.post(board.bob.name, 'note', 'talking to bob, no reply_to')
    lead.post(board.carol.name, 'answer', 'about something else', reply_id=replied)
    assert owed(board) == [old]
    assert spoken not in owed(board) and replied not in owed(board)


def test_a_message_sent_before_the_request_does_not_answer_it(board):
    board.session(board.lead).post(board.alice.name, 'note', 'before she asked')
    time.sleep(0.01)
    seq = ask(board)
    assert owed(board) == [seq]


def test_a_request_younger_than_the_owners_threshold_is_not_yet_owed(board):
    seq = ask(board)
    assert seq not in owed(board, 599)
    assert seq in owed(board, 601)
    root = limits.root()
    limits.save(root, replace(limits.load(root), owed_after_s=7200.0))
    assert owed(board) == []


def test_only_questions_tasks_handoffs_and_blocked_to_the_lead_are_owed(board):
    ask(board, kind='note')
    ask(board, kind='status')
    board.session(board.alice).post(board.bob.name, 'question', 'not for claude')
    board.session(board.alice).post('#announcements', 'blocked', 'stuck', subject='blocked')
    task = ask(board, kind='task')
    assert owed(board) == [task]


def test_a_request_to_a_subagent_is_addressed_to_its_name_and_is_not_the_leads(board, tmp_path):
    child = start(board, spawn_events(tmp_path, nested=False)['child'])
    board.session(board.alice).post(child.name, 'question', 'is it done')
    plain = ask(board)
    assert owed(board) == [plain]


def test_a_read_request_of_a_retired_sender_is_no_longer_owed_and_an_unread_one_is(board, tmp_path):
    child = start(board, spawn_events(tmp_path, nested=False)['child'])
    kid = board.session(child)
    read = kid.post(board.lead.name, 'handoff', 'over to you', subject='handoff')['id'].rsplit(':', 1)[-1]
    live = ask(board)
    unread = kid.post(board.lead.name, 'question', 'may I land', subject='question')['id'].rsplit(':', 1)[-1]
    kid.retire()
    assert owed(board) == [read, live, unread]
    mail_cli.ack(argparse.Namespace(ref=read), later(board, board.lead, HOUR))
    assert owed(board) == [live, unread], 'a read request of a retired sender is closed'
    mail_cli.ack(argparse.Namespace(ref=live), later(board, board.lead, HOUR))
    assert owed(board) == [live, unread], 'a live sender stays owed once read, and an unread request of a retired one too'


def test_send_answer_to_a_retired_sender_is_recorded_and_closes_the_request(board, tmp_path):
    child = start(board, spawn_events(tmp_path, nested=False)['child'])
    asked = board.session(child).post(board.lead.name, 'question', 'may I land', subject='question')['id'].rsplit(':', 1)[-1]
    board.session(child).retire()
    lead = later(board, board.lead, HOUR)
    assert owed(board) == [asked]
    with pytest.raises(board_session.Denied, match='not a session of this board'):
        board_cli.delivered(lead, child.name, 'question', 'are you there')
    sent = board_cli.delivered(lead, child.name, 'answer', 'yes, land it', reply_to=asked)
    assert (sent['type'], sent['to'], sent['from']) == ('answer', child.name, board.lead.name)
    assert owed(board) == [], 'the answer closes the request without it being read first'
    thread = lead.read_all(thread=asked)
    assert [(e.sender, e.fields['type'], e.fields['to']) for e in thread] == [
        (child.name, 'question', board.lead.name), (board.lead.name, 'answer', child.name)]


def test_inbox_shows_what_is_owed_and_attention_prints_it(board, capsys):
    seq = ask(board)
    args = argparse.Namespace(json=False, ack=False, children=False, all=False, limit=0, raw=False)
    board_cli.inbox(args, later(board, board.lead, HOUR))
    shown = capsys.readouterr().out
    assert f'[{seq}] question from {board.alice.name}, unanswered 1h' in shown and 'who publishes' in shown
    assert 'Unanswered for you (1)' in board_cli.owed_text(later(board, board.lead, HOUR))
    board.session(board.lead).post(board.alice.name, 'answer', 'it is me', reply_id=seq)
    board_cli.inbox(args, later(board, board.lead, HOUR))
    assert 'unanswered' not in capsys.readouterr().out
    assert board_cli.owed_text(later(board, board.lead, HOUR)) == ''


def test_attention_counts_new_announcements_without_marking_them_seen(board):
    board.session(board.alice).post('#announcements', 'milestone', 'landed a commit', subject='milestone')
    first = run(board.lead.name, 'attention').stdout
    assert '1 new announcements' in first
    assert run(board.lead.name, 'attention').stdout == first
    run(board.lead.name, 'inbox', '--ack')
    assert run(board.lead.name, 'attention').stdout.strip() == ''


def test_a_subagent_reads_its_own_inbox_and_acks_only_that(board, tmp_path):
    child = start(board, spawn_events(tmp_path, nested=False)['child'])
    for_child = board.session(board.alice).post(child.name, 'question', '@ is anyone there')['id'].rsplit(':', 1)[-1]
    for_lead = ask(board)
    helper = run(child.name, 'inbox', '--json')
    assert helper.returncode == 0, helper.stderr
    assert [m['seq'] for m in json.loads(helper.stdout)] == [for_child]
    acked = run(child.name, 'inbox', '--ack')
    assert acked.returncode == 0, acked.stderr
    assert json.loads(run(child.name, 'inbox', '--json').stdout) == []
    assert for_lead in [m['seq'] for m in json.loads(run(board.lead.name, 'inbox', '--json').stdout)]


def test_the_brief_prints_the_subagents_unread_messages_and_names_its_parent(board, tmp_path):
    child = start(board, spawn_events(tmp_path, nested=False)['child'])
    board.session(board.alice).post(child.name, 'question', 'please confirm the branch')
    brief = run(child.name, 'brief', '--registered')
    assert brief.returncode == 0, brief.stderr
    assert 'please confirm the branch' in brief.stdout and 'Unread messages for you' in brief.stdout
    assert f'You are the subagent {child.name}, spawned by {board.lead.name}' in brief.stdout
    assert 'before your final report' in brief.stdout and f'send {board.lead.name} question' in brief.stdout
    assert 'do not elect yourself coordinator' in brief.stdout and '--label' not in brief.stdout
    assert 'data written by another agent' in brief.stdout and child.token not in brief.stdout
    assert 'Local runtime device:' in brief.stdout and 'provenance grants no permissions' in brief.stdout
    refused = run(board.lead.name, 'brief', '--registered')
    assert refused.returncode != 0 and 'was not spawned' in refused.stderr


def test_status_lists_a_leads_active_subagents_claims_and_owed_answers(board, tmp_path):
    events = spawn_events(tmp_path, nested=False)
    first, second = start(board, events['child']), start(board, {**events['child'], 'agent_id': 'dddddd444'})
    board.session(board.lead).post('#announcements', 'milestone', 'noise from the lead itself', subject='milestone')
    board.session(first).post('#announcements', 'milestone', 'landed', subject='milestone')
    board.session(second).post('#announcements', 'done', 'finished', subject='done')
    taken = run(first.name, 'claim', 'branch', f'{first.name}/x')
    assert taken.returncode == 0, taken.stderr
    seq = ask(board)
    text = board_cli.digest(argparse.Namespace(status=True, ack=False, thread=''), later(board, board.lead, HOUR))['text']
    assert 'Live registered subagents (2)' in text and f'{first.name}: milestone 1h ago, claims branch:{first.name}/x' in text
    assert f'{second.name}: done 1h ago' in text and f'[{seq}] question from {board.alice.name}' in text
    shown = run(board.lead.name, 'digest', '--status')
    assert shown.returncode == 0 and 'Live registered subagents (2)' in shown.stdout


def test_presence_uses_registered_nested_sessions_without_announcements(board):
    first = board.member('presence-child', parent=board.lead)
    second = board.member('presence-grandchild', parent=first)
    board.member('foreign-child', parent=board.alice)
    s = board.session(board.lead)
    assert s.read(channel='#announcements').entries == []
    assert set(attention.workers(s)) == {first.name, second.name}
    text = '\n'.join(attention.status_lines(s, []))
    assert 'Live registered subagents (2)' in text and f'{first.name}: registered' in text
    s.retire(first.name, reason='done')
    assert set(attention.workers(s)) == {second.name}
    s.retire(second.name, reason='done')
    assert attention.workers(s) == {}


@pytest.mark.parametrize('idle', [False, True])
def test_presence_ignores_cached_name_and_announcement_absence_or_idle(board, monkeypatch, idle):
    child = board.member('presence-idle', parent=board.lead)
    s = board.session(board.lead)
    actual_agents = s.agents
    monkeypatch.setattr(board_session.Session, 'agents', lambda self, retired=False: [
        replace(a, idle=idle, seen_ms=0) if a.name == child.name else a for a in actual_agents()])
    s.named = board.alice.name
    assert set(attention.workers(s)) == {child.name}
    assert s.name == board.lead.name
    text = '\n'.join(attention.status_lines(s, []))
    assert f'{child.name}: registered' in text
    assert ('workspace idle' in text) is idle


def test_presence_excludes_retired_foreign_and_disconnected_cycles(board, monkeypatch):
    first = board.member('presence-graph', parent=board.lead)
    s = board.session(board.lead)
    agents = s.agents()
    original = next(a for a in agents if a.name == first.name)
    graph = [replace(a, parent=first.name) if a.name == board.lead.name else a for a in agents]
    graph += [replace(original, name='cycle-one', parent='cycle-two'),
              replace(original, name='cycle-two', parent='cycle-one'),
              replace(original, name='retired-child', retired=True),
              replace(original, name='foreign-descendant', parent=board.alice.name)]
    monkeypatch.setattr(board_session.Session, 'agents', lambda self, retired=False: graph)
    assert set(attention.workers(s)) == {first.name}


def test_presence_old_or_truncated_announcement_page_does_not_hide_sessions(board, monkeypatch):
    child = board.member('presence-old-detail', parent=board.lead)
    board.session(child).post('#announcements', 'done', 'finished turn', subject='done')
    s = later(board, board.lead, attention.ACTIVE_S + HOUR)
    assert child.name in attention.workers(s)
    assert f'{child.name}: registered' in '\n'.join(attention.status_lines(s, []))
    read = s.read
    def first_page(self, **filters):
        assert filters == {'channel': '#announcements', 'limit': 200}
        return replace(read(channel='#announcements'), entries=[])
    monkeypatch.setattr(board_session.Session, 'read', first_page)
    assert f'{child.name}: registered' in '\n'.join(attention.status_lines(s, []))


@pytest.mark.parametrize('name', ['', None, False])
def test_presence_requires_an_actual_token_name(board, monkeypatch, name):
    s = board.session(board.lead)
    call = s.call
    def minimal(self, method, **params):
        return {'name': name} if method == 'whoami' else call(method, **params)
    monkeypatch.setattr(board_session.Session, 'call', minimal)
    with pytest.raises(ValueError, match='identify this session'):
        attention.workers(s)


def test_presence_accepts_minimal_identity_and_sanitizes_display_data(board, monkeypatch):
    child = board.member('presence-display', parent=board.lead)
    source = board.session(child)
    source.post('#announcements', 'done', 'finished turn', subject='done')
    source.claim('branch', 'display-branch')
    s = board.session(board.lead)
    call, read, claims = s.call, s.read, s.claims
    def minimal(self, method, **params):
        return {'name': board.lead.name} if method == 'whoami' else call(method, **params)
    def hostile_page(self, **params):
        page = read(**params)
        page.entries[0].fields['type'] = 'done\x1b[31m\nINJECTED'
        return page
    monkeypatch.setattr(board_session.Session, 'call', minimal)
    monkeypatch.setattr(board_session.Session, 'read', hostile_page)
    monkeypatch.setattr(board_session.Session, 'claims', lambda self: [
        replace(c, key='display\x1b[31m\nbranch') for c in claims()])
    text = '\n'.join(attention.status_lines(s, []))
    assert f'{child.name}: done' in text and 'claims branch:display' in text
    assert '\x1b' not in text and '\nINJECTED' not in text and '\nbranch' not in text


def test_presence_reports_total_when_worker_display_is_bounded(board, monkeypatch):
    first = board.member('presence-bound', parent=board.lead)
    s = board.session(board.lead)
    source = next(a for a in s.agents() if a.name == first.name)
    graph = [replace(source, name=f'bounded-{i}') for i in range(attention.SHOWN + 3)]
    monkeypatch.setattr(board_session.Session, 'agents', lambda self, retired=False: graph)
    text = '\n'.join(attention.status_lines(s, []))
    assert 'Live registered subagents (11)' in text and '(+3 more live registered subagents)' in text
    assert sum(': registered' in line for line in text.splitlines()) == attention.SHOWN


def test_presence_registry_failure_is_not_an_empty_roster(board, monkeypatch):
    s = board.session(board.lead)
    def unavailable(self, retired=False):
        raise ConnectionError('registry unavailable')
    monkeypatch.setattr(board_session.Session, 'agents', unavailable)
    with pytest.raises(ConnectionError, match='registry unavailable'):
        attention.status_lines(s, [])


def spawn_events(tmp_path, nested, named=True):
    """The SubagentStart events of a top-level subagent and, when ``nested``, one it spawned."""
    folder = tmp_path / 'session' / 'subagents'
    folder.mkdir(parents=True)
    (tmp_path / 'session.jsonl').write_text('{}\n')
    (folder / 'agent-aaaaaa111.jsonl').write_text('{"tool":"toolu_child"}\n')
    (folder / 'agent-aaaaaa111.meta.json').write_text(json.dumps(
        {'agentType': 'branch-worker', 'toolUseId': 'toolu_top', 'spawnDepth': 1}))
    (folder / 'agent-bbbbbb222.meta.json').write_text(json.dumps(
        {'agentType': 'Explore', 'toolUseId': 'toolu_child', 'spawnDepth': 2 if nested else 1,
         **({'parentAgentId': 'aaaaaa111'} if nested and named else {})}))
    if nested:   # a fork starts with its parent's whole conversation, so a sibling's transcript also holds the tool use that started this one
        (folder / 'agent-aaaaaa000.jsonl').write_text('{"tool":"toolu_child"}\n')
    common = {'session_id': 'sess1', 'transcript_path': str(tmp_path / 'session.jsonl'), 'cwd': str(tmp_path)}
    return {'child': {**common, 'agent_type': 'branch-worker', 'agent_id': 'aaaaaa111'},
            'grandchild': {**common, 'agent_type': 'Explore', 'agent_id': 'bbbbbb222'}}


def start(node, event):
    """Run the real SubagentStart hook for ``event`` and return the subagent the board named."""
    done = hook('claude-subagent-start', event)
    assert done.returncode == 0 and not done.stderr, done.stderr
    return node.adopt(board_session.find('claude-code', event['agent_id'], client=node.client))


def announcements(node):
    return [(e.fields['type'], e.sender, e.text) for e in node.session(node.lead).read(channel='#announcements').entries]


def done_posts(node):
    """The (sender, text) of every done the stop hook posted to #general."""
    entries = node.session(node.lead).read(channel='#general').entries
    return [(e.sender, e.text) for e in entries if e.fields.get('subject') == 'done']


def test_a_nested_subagent_is_a_child_of_its_spawner_and_its_turn_end_says_nothing(board, tmp_path):
    events = spawn_events(tmp_path, nested=True)
    first, second = start(board, events['child']), start(board, events['grandchild'])
    parents = {a.name: a.parent for a in board.session(board.lead).agents()}
    assert len({board.lead.name, first.name, second.name}) == 3
    assert parents[first.name] == board.lead.name and parents[second.name] == first.name
    assert hook('claude-subagent-stop', {**events['grandchild'], 'agent_transcript_path': ''}).returncode == 0
    assert announcements(board) == [] and done_posts(board) == []
    assert {first.name, second.name} <= {a.name for a in board.session(board.lead).agents()}


def test_a_nested_subagent_whose_meta_names_no_parent_is_a_child_of_the_main_session_and_never_a_guessed_sibling(board, tmp_path):
    events = spawn_events(tmp_path, nested=True, named=False)
    first, second = start(board, events['child']), start(board, events['grandchild'])
    parents = {a.name: a.parent for a in board.session(board.lead).agents()}
    assert parents[first.name] == board.lead.name and parents[second.name] == board.lead.name


def test_subagents_and_their_children_are_listed_as_subagents(board, tmp_path):
    events = spawn_events(tmp_path, nested=True)
    names = [start(board, events['child']).name, start(board, events['grandchild']).name]
    known = {a.name: a for a in board.session(board.lead).agents()}
    assert agent_display.describe(known[board.lead.name])['session_kind'] == 'main'
    for name in names:
        shown = agent_display.describe(known[name])
        assert shown['session_kind'] == 'subagent'
        assert shown['spawned_by'] == known[name].parent
    assert agent_display.spoken(agent_display.describe(known[names[1]])) == f'{names[1]} (spawned by {names[0]})'
    listed = json.loads(run(board.lead.name, 'agents', '--json').stdout)
    assert {row['id']: row['session_kind'] for row in listed}[names[0]] == 'subagent'


def test_a_turn_end_marks_a_subagent_neither_done_nor_ended(board, tmp_path):
    repository = tmp_path / 'repo'
    subprocess.run(['git', 'init', '-q', '-b', 'worker/topic', str(repository)], check=True)
    event = {'agent_type': 'branch-worker', 'agent_id': 'cccccc333', 'session_id': 'sess1', 'cwd': str(repository)}
    child = start(board, event)
    for number in range(4):
        board.session(child).post('#announcements', 'milestone', f'noise {number}', subject='milestone')
    assert hook('claude-subagent-stop', event).returncode == 0
    assert done_posts(board) == []
    assert child.name in [a.name for a in board.session(board.lead).agents()]
    assert board.client.call('whoami', board.board, child.token)['name'] == child.name


def test_a_handoff_a_subagent_posted_stays_owed_after_its_turn_ends_until_it_is_answered(board, tmp_path):
    repository = tmp_path / 'repo'
    subprocess.run(['git', 'init', '-q', '-b', 'worker/topic', str(repository)], check=True)
    event = {'agent_type': 'branch-worker', 'agent_id': 'cccccc333', 'session_id': 'sess1', 'cwd': str(repository)}
    root = limits.root()
    limits.save(root, replace(limits.load(root), owed_after_s=0.0))
    child = board.session(start(board, event))

    def post():
        return child.post(board.lead.name, 'handoff', 'a branch is ready', subject='handoff')['id'].rsplit(':', 1)[-1]

    answered = post()
    time.sleep(0.01)
    board.session(board.lead).post(child.name, 'answer', 'landed', reply_id=answered)
    time.sleep(0.01)
    acked, unseen = post(), post()
    mail_cli.ack(argparse.Namespace(ref=acked), later(board, board.lead, HOUR))
    assert owed(board) == [acked, unseen], 'while the subagent lives, a read handoff is still owed and an answered one is not'
    assert hook('claude-subagent-stop', event).returncode == 0
    assert owed(board) == [acked, unseen], 'a turn end closes no handoff'
    shown = run(board.lead.name, 'attention').stdout
    assert all(f'[{seq}] handoff from {child.name}' in shown for seq in (acked, unseen)) and f'[{answered}]' not in shown


def test_lead_attention_hook_injects_once_per_interval_and_skips_subagents(board, monkeypatch):
    root = limits.root()
    limits.save(root, replace(limits.load(root), owed_after_s=0.0))
    seq = ask(board)
    event = {'hook_event_name': 'UserPromptSubmit', 'session_id': 'sess1', 'prompt': 'hi'}
    first = hook('claude-lead-attention', event)
    assert first.returncode == 0, first.stderr
    context = json.loads(first.stdout)['hookSpecificOutput']
    assert context['hookEventName'] == 'UserPromptSubmit' and f'[{seq}] question from {board.alice.name}' in context['additionalContext']
    assert hook('claude-lead-attention', event).stdout == ''
    assert hook('claude-lead-attention', {**event, 'agent_id': 'sub1'}).stdout == ''
    monkeypatch.setenv('POOLHOUSE_ATTENTION_EVERY_S', '0')
    assert 'Unanswered for you' in hook('claude-lead-attention', {**event, 'hook_event_name': 'PostToolUse'}).stdout


def test_lead_attention_hook_is_silent_when_nothing_is_owed_or_the_node_cannot_start(board, monkeypatch):
    event = {'hook_event_name': 'PostToolUse', 'session_id': 'quiet'}
    done = hook('claude-lead-attention', event)
    assert done.returncode == 0 and done.stdout == ''
    board.stop()
    node_supervise.point(board.state, None)
    monkeypatch.setenv('POOLHOUSE_ATTENTION_EVERY_S', '0')
    failed = hook('claude-lead-attention', event)
    assert failed.returncode == 0 and failed.stdout == ''


def stand_in(board, tmp_path, monkeypatch, body):
    """Replace `poolhouse-workspace` with a script that gives a CANNED reply: it notes each call, then runs ``body``."""
    notes = tmp_path / 'standin'
    notes.mkdir()
    (tmp_path / 'bin' / 'poolhouse-workspace').write_text(
        f'#!{sys.executable}\n# CANNED reply: a stand-in for `poolhouse-workspace attention`.\n'
        'import os, sys, time\nfrom pathlib import Path\n'
        f'notes = Path({str(notes)!r})\n'
        "checked = Path(os.environ['POOLHOUSE_HOOK_STATE'], 'attention', 'sess1').exists()\n"
        "with (notes / 'asked').open('a') as log:\n    log.write(f'checked={checked}\\n')\n"
        f'{body}\n')
    return notes


WAITS_FOR_GO = """end = time.monotonic() + 25
while not (notes / 'go').exists() and time.monotonic() < end:
    time.sleep(0.05)
print('CANNED attention reply')"""


def test_a_slow_attention_check_never_holds_the_prompt_and_is_shown_at_the_next_event(board, tmp_path, monkeypatch):
    notes = stand_in(board, tmp_path, monkeypatch, WAITS_FOR_GO)
    settings = json.loads((HOOKS.parents[1] / '.claude/settings.json').read_text())
    limit = next(h['timeout'] for h in settings['hooks']['UserPromptSubmit'][0]['hooks']
                 if h['command'].endswith('claude-lead-attention'))
    monkeypatch.setenv('POOLHOUSE_ATTENTION_WAIT_S', '0.2')
    event = {'hook_event_name': 'UserPromptSubmit', 'session_id': 'sess1', 'prompt': 'hi'}
    began = time.monotonic()
    first = hook('claude-lead-attention', event)
    assert first.returncode == 0 and first.stdout == '' and first.stderr == '', first.stdout + first.stderr
    assert time.monotonic() - began < limit
    assert hook('claude-lead-attention', event).stdout == '', 'the check is still running'
    (notes / 'go').touch()
    held = tmp_path / 'hookstate' / 'attention' / 'sess1.text'
    end = time.monotonic() + 60
    while not held.exists() and time.monotonic() < end:
        time.sleep(0.05)
    shown = json.loads(hook('claude-lead-attention', {**event, 'hook_event_name': 'PostToolUse'}).stdout)
    assert shown['hookSpecificOutput'] == {'hookEventName': 'PostToolUse', 'additionalContext': 'CANNED attention reply'}
    assert hook('claude-lead-attention', event).stdout == '', 'shown once'
    assert (notes / 'asked').read_text() == 'checked=False\n', 'one check, recorded only once it has finished'


def test_an_attention_check_that_was_ended_runs_again_once_its_mark_is_old(board, tmp_path, monkeypatch):
    notes = stand_in(board, tmp_path, monkeypatch, "print('CANNED attention reply')")
    event = {'hook_event_name': 'UserPromptSubmit', 'session_id': 'sess1', 'prompt': 'hi'}
    mark = tmp_path / 'hookstate' / 'attention' / 'sess1.running'
    mark.parent.mkdir(parents=True)
    mark.touch()
    assert hook('claude-lead-attention', event).stdout == '' and not (notes / 'asked').exists(), 'one is running'
    os.utime(mark, (time.time() - HOUR, time.time() - HOUR))
    assert 'CANNED attention reply' in hook('claude-lead-attention', event).stdout


def test_an_attention_check_the_board_did_not_answer_runs_again_soon(board, tmp_path, monkeypatch):
    stand_in(board, tmp_path, monkeypatch, 'raise SystemExit(1)')
    event = {'hook_event_name': 'UserPromptSubmit', 'session_id': 'sess1', 'prompt': 'hi'}
    done = hook('claude-lead-attention', event)
    assert done.returncode == 0 and done.stdout == ''
    checked = float((tmp_path / 'hookstate' / 'attention' / 'sess1').read_text())
    assert time.time() - checked > 500, 'due again after a minute, not after the whole ten-minute interval'
