"""One conversation retains its model while tool capabilities change."""
import pytest
from browser_expect import expect
from service_kit import node_binary, one_node  # noqa: F401  (fixtures)
from test_chat_workspace_discovery_browser import (  # noqa: F401  (fixtures)
    activity_workspace,
    chat_browser,
    founded_node,
    governed,
    team,
)
from test_coding_browser import coding_browser

from poolhouse.fleet.projects import identity

__all__ = ['activity_workspace', 'chat_browser', 'coding_browser', 'team']
pytest_plugins = ['node_kit']
pytestmark = pytest.mark.slow


def test_tools_are_explicit_and_a_failed_start_does_not_replay_or_switch_conversation(coding_browser, tmp_path):
    served, page, project = coding_browser
    saved = served.ui.conversations.start(model='test-model', title='One conversation')
    served.ui.conversations.append(saved.id, 'user', 'Prior direct question')
    served.ui.conversations.append(saved.id, 'assistant', 'Prior direct response')
    starts = []
    page.on('request', lambda request: starts.append(request.url) if request.method == 'POST' and '/start' in request.url else None)
    # A plumbing-only refusal exercises the UI without starting a model.
    page.route('**/ui/coding/*/start', lambda route: route.fulfill(status=400, json={'error': 'The coding runtime is unavailable.'}))
    page.goto(f'http://127.0.0.1:{served.port}/ui#chat')
    page.get_by_role('link', name='One conversation', exact=True).click()
    expect(page.get_by_label('Tools', exact=True)).not_to_be_checked()
    assert page.get_by_label('Conversation mode', exact=True).count() == 0
    page.get_by_label('Tools', exact=True).check()
    expect(page.get_by_label('Tool runtime', exact=True)).to_have_value('')
    expect(page.get_by_label('Tool permissions', exact=True)).to_have_value('')
    expect(page.locator('chat-view #model')).to_have_value('test-model')
    expect(page.locator('#chat-send')).to_be_disabled()
    page.get_by_label('Tool runtime', exact=True).select_option('codex')
    page.get_by_label('Tool permissions', exact=True).select_option('read-only')
    page.get_by_label('Coding project', exact=True).select_option(identity(project))
    assert starts == []
    assert len(served.ui.conversations.get(saved.id).messages) == 2
    composer = page.get_by_role('textbox', name='Message', exact=True)
    composer.fill('A single new tool request')
    page.screenshot(path=str(tmp_path / 'tool-request-configured.png'))
    composer.press('Enter')
    expect(page.locator('#chat-note')).to_contain_text('The coding runtime is unavailable.')
    expect(composer).to_have_value('A single new tool request')
    page.screenshot(path=str(tmp_path / 'tool-request-isolation-refusal.png'))
    expect(page.get_by_role('button', name='Stop', exact=True)).to_be_hidden()
    page.get_by_label('Tools', exact=True).uncheck()
    page.locator('chat-view').evaluate('async chat => { await chat.savePending; }')
    assert page.locator('chat-view').evaluate('chat => chat.open') == saved.id
    expect(page.locator('chat-view #model')).to_have_value('test-model')
    current = served.ui.conversations.get(saved.id)
    assert current.settings['harness'] == '' and 'mode' not in current.settings
    assert len(current.messages) == 2 and len(starts) == 1
    expect(page.locator('#chat-messages .message-body').last).to_contain_text('Prior direct response')
    page.screenshot(path=str(tmp_path / 'tool-request-return-to-chat.png'))


def test_unified_picker_agent_is_a_scoped_dm_not_a_model_or_tool_choice(activity_workspace):
    app, page, _identifier, member = activity_workspace
    sent = []
    page.on('request', lambda request: sent.append(request.url) if request.method == 'POST' and '/board/post' in request.url else None)
    page.goto(f'http://127.0.0.1:{app.port}/ui/#chat')
    expect(page.locator('#conversation-directory')).to_contain_text(member.name)
    before = page.locator('chat-view').evaluate('chat => ({model:chat.picker.value, settings:chat.settings(), cid:chat.open})')
    page.locator('#chat-model-button').click()
    search = page.get_by_label('Search models and workspace agents', exact=True)
    search.fill(member.name)
    choice = page.locator(f'[data-picker-kind="agent"][data-agent-id="{member.name}"]')
    expect(choice).to_contain_text('Agent · scoped direct message')
    choice.focus()
    choice.press('Enter')
    board = page.locator('chat-view poolhouse-board')
    expect(board.get_by_role('textbox', name='Message', exact=True)).to_be_visible()
    assert board.evaluate('board => board.target().to') == member.name
    assert page.locator('chat-view').evaluate('chat => ({model:chat.picker.value, settings:chat.settings(), cid:chat.open})') == before
    assert sent == []


def test_absent_global_workspace_selection_uses_current_preferred_scope(activity_workspace):
    app, page, identifier, _member = activity_workspace
    page.add_init_script("localStorage.setItem('poolhouse.conversations.project','aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa')")
    page.goto(f'http://127.0.0.1:{app.port}/ui/#chat')
    expect(page.get_by_label('Workspace', exact=True)).to_have_value(identifier)
    expect(page.locator('#conversation-workspace-name')).to_have_text('active-workspace')
    assert page.locator('chat-view').evaluate('chat => chat.open') is None


@pytest.mark.parametrize('switch_conversation', [True, False])
def test_old_tool_catalogue_cannot_overwrite_newer_capability_controls(coding_browser, switch_conversation):
    served, page, _project = coding_browser
    first = served.ui.conversations.start(model='test-model', title='First tool context')
    second = served.ui.conversations.start(model='test-model', title='Second tool context')
    page.unroute('**/ui/coding/catalogue')
    held = []
    page.route('**/ui/coding/catalogue', lambda route: held.append(route))
    page.goto(f'http://127.0.0.1:{served.port}/ui#chat')
    page.get_by_role('link', name=first.title, exact=True).click()
    with page.expect_request('**/ui/coding/catalogue'):
        page.get_by_label('Tools', exact=True).check()
    page.wait_for_function('() => document.querySelector("chat-view").coding.tools.checked')
    if switch_conversation:
        page.get_by_role('link', name=second.title, exact=True).click()
        expect(page.locator('#chat-title')).to_have_text(second.title)
    else:
        page.get_by_label('Tools', exact=True).uncheck()
    page.locator('chat-view').evaluate('chat => { chat.coding.harness.append(new Option("Current runtime", "current")); chat.coding.harness.value="current"; chat.coding.role.append(new Option("Current permissions", "current-role")); chat.coding.role.value="current-role"; }')
    assert len(held) == 1
    held[0].fulfill(json={'ok': True, 'harnesses': [{'name':'codex', 'available':True}], 'roles':[{'name':'read-only', 'summary':'Read only'}]})
    page.locator('chat-view').evaluate('async chat => { await new Promise(requestAnimationFrame); await new Promise(requestAnimationFrame); }')
    expect(page.get_by_label('Tools', exact=True)).not_to_be_checked()
    assert page.locator('#chat-harness').input_value() == 'current'
    assert page.locator('#chat-role').input_value() == 'current-role'
    assert page.locator('chat-view').evaluate('chat => chat.coding.data || null') is None
    assert served.ui.conversations.get(first.id).messages == []


@pytest.mark.parametrize(('status', 'action'), [(200, None), (403, None), (200, 'new'), (403, 'new'), (200, 'switch')])
def test_pending_conversation_load_owns_controls_until_current_response(coding_browser, status, action):
    served, page, _project = coding_browser
    first = served.ui.conversations.start(model='test-model', title='Current conversation')
    second = served.ui.conversations.start(model='test-model', title='Pending conversation')
    page.goto(f'http://127.0.0.1:{served.port}/ui#chat')
    page.get_by_role('link', name=first.title, exact=True).click()
    expect(page.get_by_label('Tools', exact=True)).to_be_enabled()
    held = []
    page.route(f'**/ui/conversations/{second.id}', lambda route: held.append(route))
    with page.expect_request(f'**/ui/conversations/{second.id}'):
        page.get_by_role('link', name=second.title, exact=True).click()
    expect(page.get_by_label('Tools', exact=True)).to_be_disabled()
    expect(page.locator('#chat-model-button')).to_be_disabled()
    expect(page.locator('#chat-send')).to_be_disabled()
    page.locator('chat-view').evaluate('chat => { chat.ask(); chat.saveSettings(); }')
    if action == 'new':
        page.locator('#chat-new').click()
        expect(page.locator('#chat-title')).to_have_text('New conversation')
    elif action == 'switch':
        page.get_by_role('link', name=first.title, exact=True).click()
        expect(page.get_by_label('Tools', exact=True)).to_be_enabled()
    if status == 403:
        held[0].fulfill(status=403, json={'error':'Conversation access unavailable'})
    else:
        held[0].continue_()
    if action:
        page.locator('chat-view').evaluate('async () => { await new Promise(requestAnimationFrame); await new Promise(requestAnimationFrame); }')
        assert page.locator('chat-view').evaluate('chat => chat.open') == (None if action == 'new' else first.id)
        expect(page.locator('#chat-note')).not_to_contain_text('Conversation access unavailable')
    elif status == 200:
        expect(page.locator('#chat-title')).to_have_text(second.title)
    else:
        expect(page.locator('#chat-note')).to_contain_text('Conversation access unavailable')
    expect(page.get_by_label('Tools', exact=True)).to_be_enabled()
    assert served.ui.conversations.get(first.id).messages == []
    assert served.ui.conversations.get(second.id).messages == []
