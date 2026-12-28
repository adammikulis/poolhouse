"""Shared team and model conversations driven through the Fleet page, over the person's session on a real node."""

from pathlib import Path
from types import SimpleNamespace

import pytest
import test_fleet_chat_browser as chat_fixtures
from person_kit import member_on

from poolhouse import node_health
from poolhouse.board import person
from poolhouse.fleet import extension_routes
from poolhouse.workspace import board_page, fleet_routes, job_routes
from poolhouse.workspace.agent_display import describe

chat_browser, founded_node, governed = chat_fixtures.chat_browser, chat_fixtures.founded_node, chat_fixtures.governed
pytest_plugins = ['node_kit']
pytestmark = pytest.mark.slow


@pytest.fixture
def team(workspace_node, monkeypatch):
    """The node the page reads; ``team.me`` is the person's session on its board."""
    monkeypatch.setattr(node_health, 'default_state', lambda: workspace_node.state)
    entries = [SimpleNamespace(name='board', load=lambda: fleet_routes.route), SimpleNamespace(name='jobs', load=lambda: job_routes.route)]
    monkeypatch.setattr(extension_routes, 'entry_points', lambda **kw: entries)
    workspace_node.me = person.session(Path.cwd(), workspace_node.client)
    return workspace_node


def capture(page, tmp_path, name):
    page.screenshot(path=str(tmp_path / f'{name}.png'), full_page=True)


def short_history_states(page, board, composer, tmp_path):
    from playwright.sync_api import expect

    composer.fill('First draft line\nSecond draft line')
    page.route('**/board/post', lambda route: route.fulfill(status=503, json={'error': 'Send temporarily unavailable'}))
    board.get_by_role('button', name='Send', exact=True).click()
    expect(board.get_by_role('alert')).to_contain_text('Send temporarily unavailable')
    expect(composer).to_have_value('First draft line\nSecond draft line')
    expect(composer).to_be_in_viewport()
    expect(board.get_by_role('button', name='Send', exact=True)).to_be_in_viewport()
    capture(page, tmp_path, 'short-history-send-error')
    page.unroute('**/board/post')
    board.get_by_role('button', name='Reply in thread').last.click()
    expect(board.get_by_role('button', name='Back to #general')).to_be_visible()
    expect(composer).to_be_in_viewport()
    capture(page, tmp_path, 'short-history-thread')
    board.get_by_role('button', name='Back to #general').click()
    expect(composer).to_have_value('First draft line\nSecond draft line')
    capture(page, tmp_path, 'short-history-thread-return')


def reveal_agent_history(page, board, tmp_path):
    from playwright.sync_api import expect

    expect(board.get_by_label('Hide agent chatter', exact=True)).to_be_checked()
    board.get_by_role('button', name='Show all messages', exact=True).click()
    expect(board.locator('.msg').first).to_be_visible()
    capture(page, tmp_path, 'history-retry-revealed')


def helper(node, native_id, parent=None):
    """A session of its own on the board, and its typed session."""
    member = node.member(native_id, parent=parent)
    return member, node.session(member)


def bodies(node, channel):
    """What the person reads in a room, oldest first."""
    return [entry.text for entry in node.me.read_all(channel=channel, kind='message')]


def display_name(session, name):
    """How the page names the session ``name``."""
    return describe(next(agent for agent in session.agents() if agent.name == name))['display_name']


def test_team_composer_survives_history_failure_and_retries_authenticated_send(chat_browser, team, tmp_path):
    from playwright.sync_api import expect

    _, session = helper(team, 'research-helper')
    session.room('create', '#research')
    for number in range(105):
        session.post('#research', 'note', f'Existing research message {number}')
    served, page = chat_browser
    # the live-update wait is never answered, so no background refresh asks for history beside the person's click
    page.route('**/board/wait?**', lambda route: None)
    page.goto(f'http://127.0.0.1:{served.port}/ui#board')
    page.get_by_label('Workspace', exact=True).select_option('local')
    page.locator('#conversation-channels').get_by_role('button', name='#research').click()
    board = page.locator('chat-view poolhouse-board')
    editor = board.get_by_role('textbox', name='Message', exact=True)
    expect(editor).to_be_visible()
    expect(board.get_by_role('region', name='Message focus').get_by_role('status')).to_be_visible()   # the history arrived
    capture(page, tmp_path, 'history-filtered')
    editor.fill('Keep this research draft')
    editor.evaluate('(node) => { window.retainedTeamEditor = node; }')
    observed = []

    def fail_history(route):
        observed.append(editor.is_visible())
        observed.append(editor.evaluate('(node) => node === window.retainedTeamEditor'))
        route.abort('failed')

    page.route('**/board/messages?**', fail_history)
    board.get_by_role('button', name='Messages', exact=True).click()
    expect(board.get_by_role('alert')).to_be_visible()
    capture(page, tmp_path, 'history-error')
    expect(editor).to_have_value('Keep this research draft')
    assert observed == [True, True]
    assert editor.evaluate('(node) => node === window.retainedTeamEditor')
    page.unroute('**/board/messages?**', fail_history)
    board.get_by_role('button', name='Retry', exact=True).click()
    reveal_agent_history(page, board, tmp_path)

    def fail_send(route):
        route.fulfill(status=503, content_type='application/json', body='{"error":"Send temporarily unavailable"}')

    page.route('**/board/post', fail_send)
    board.get_by_role('button', name='Send', exact=True).click()
    expect(board.get_by_role('alert')).to_contain_text('Send temporarily unavailable')
    capture(page, tmp_path, 'send-error-draft')
    expect(editor).to_have_value('Keep this research draft')
    page.unroute('**/board/post', fail_send)
    board.get_by_role('button', name='Send', exact=True).click()
    expect(editor).to_have_value('')
    expect(board.locator('.msg pre').last).to_contain_text('Keep this research draft')
    assert bodies(team, '#research')[-1] == 'Keep this research draft'
    capture(page, tmp_path, 'send-retried')
    board.get_by_role('button', name='Reply in thread').last.click()
    editor.fill('Authenticated thread reply')
    board.get_by_role('button', name='Send', exact=True).click()
    expect(board.locator('.msg pre').last).to_contain_text('Authenticated thread reply')
    assert 'Authenticated thread reply' in bodies(team, '#research')
    capture(page, tmp_path, 'thread-replied')


def test_shared_sidebar_routes_channels_dms_threads_and_saved_model_chats(chat_browser, team, tmp_path):
    from playwright.sync_api import expect

    worker, session = helper(team, 'research-helper')
    session.room('create', '#experiments')
    session.post('#experiments', 'note', 'The evaluation is ready.', subject='Model evaluation')
    session.post(team.me.name, 'note', 'Review the experiment criteria.')
    served, page = chat_browser
    saved = served.ui.conversations.start(model='model-a', title='Experiment plan')
    served.ui.conversations.append(saved.id, 'assistant', 'Compare the two evaluation runs.')
    page.goto(f'http://127.0.0.1:{served.port}/ui#board')
    page.get_by_label('Workspace', exact=True).select_option('local')
    expect(page.locator('#conversation-channels')).to_contain_text('#experiments')
    sidebar = page.locator('chat-view .chats')
    sidebar.get_by_role('button', name='#experiments').click()
    expect(page.locator('#conversation-team')).to_be_visible()
    expect(page.locator('#conversation-model')).to_be_hidden()
    board = page.locator('chat-view poolhouse-board')
    expect(board.get_by_role('region', name='Message focus').get_by_role('status')).to_have_text('1 agent message hidden on this loaded page.')
    expect(board.locator('.msg pre')).to_have_count(0)
    capture(page, tmp_path, 'channel-default-filter')
    reveal_agent_history(page, board, tmp_path)
    expect(board.locator('.msg pre')).to_contain_text('The evaluation is ready.')
    capture(page, tmp_path, 'channel-revealed')
    expect(board.locator('nav')).to_be_hidden()
    editor = board.get_by_role('textbox', name='Message', exact=True)
    editor.fill('Use the held-out dataset.')
    board.get_by_role('button', name='Send', exact=True).click()
    expect(board.locator('.msg pre')).to_contain_text(['The evaluation is ready.', 'Use the held-out dataset.'])
    assert 'Use the held-out dataset.' in bodies(team, '#experiments')
    board.get_by_role('button', name='Reply in thread').first.click()
    expect(board.get_by_role('button', name='Back to #experiments')).to_be_visible()
    capture(page, tmp_path, 'thread-open')
    expect(editor).to_be_in_viewport()
    expect(board.get_by_role('button', name='Send', exact=True)).to_be_in_viewport()

    worker_id = worker.name
    member = sidebar.locator(f'#conversation-direct button[title="{worker_id}"]')
    expect(member).to_contain_text(display_name(session, worker_id))
    expect(member).to_have_attribute('title', worker_id)
    member.click()
    assert board.evaluate('(node) => node.target().to') == worker_id
    expect(board.locator('.msg pre')).to_contain_text('Review the experiment criteria.')
    capture(page, tmp_path, 'direct-message')
    expect(editor).to_be_in_viewport()
    expect(board.get_by_role('button', name='Send', exact=True)).to_be_in_viewport()
    page.get_by_role('navigation', name='Main navigation').get_by_role('link', name='Chat', exact=True).click()
    sidebar.get_by_role('link', name='Experiment plan', exact=True).click()
    expect(page.locator('#conversation-model')).to_be_visible()
    expect(page.locator('#chat-messages')).to_contain_text('Compare the two evaluation runs.')
    expect(page.locator('#conversation-model').get_by_role('textbox', name='Message', exact=True)).to_be_in_viewport()
    expect(page.locator('#chat-send')).to_be_in_viewport()
    expect(sidebar).to_be_visible()
    page.screenshot(path=str(tmp_path / 'unified-conversations.png'), full_page=True)


def test_project_selection_never_falls_back_to_local_board(chat_browser):
    from playwright.sync_api import expect

    served, page = chat_browser
    project = '7' * 32
    seen = []
    page.route('**/ui/projects', lambda route: route.fulfill(json={'workspaces': [
        {'id': project, 'name': 'Experiment workspace', 'is_self': True, 'available': True, 'preferred': True}]}))

    def unavailable(route):
        seen.append(route.request.url)
        route.fulfill(status=503, json={'error': 'Board identity is unavailable.'})

    page.route(f'**/ui/projects/{project}/board/**', unavailable)
    page.goto(f'http://127.0.0.1:{served.port}/ui#chat')
    expect(page.get_by_label('Workspace', exact=True)).to_have_value(project)
    expect(page.locator('#conversation-channels')).to_contain_text('Board identity is unavailable')
    assert seen and all(f'/ui/projects/{project}/board/' in url for url in seen)
    assert page.locator('chat-view poolhouse-board').count() == 0
    assert page.get_by_label('Workspace', exact=True).input_value() != 'local'


def test_new_dm_from_the_agent_list_opens_a_subagent_conversation_and_survives_reload(chat_browser, team):
    from playwright.sync_api import expect

    parent, _ = helper(team, 'parent-agent')
    child, child_session = helper(team, 'child-agent', parent)
    identity = child.name
    child_session.post(team.me.name, 'note', 'Ready to review this experiment.')
    served, page = chat_browser
    page.goto(f'http://127.0.0.1:{served.port}/ui#board')
    page.get_by_label('Workspace', exact=True).select_option('local')
    page.locator(f'#conversation-directory button[title="{identity}"]').click()
    expect(page.locator('#conversation-team')).to_be_visible()
    expect(page.locator('#conversation-model')).to_be_hidden()
    board = page.locator('chat-view poolhouse-board')
    expect(board.locator('.msg pre')).to_contain_text('Ready to review this experiment.')
    assert board.evaluate("node => [...node.feed.childNodes].filter(child => child.nodeType === Node.TEXT_NODE).map(child => child.textContent.trim()).filter(Boolean)") == []
    assert board.evaluate('node => node.view.b') == identity
    board.get_by_label('Message', exact=True).fill('Review the held-out dataset.')
    board.get_by_role('button', name='Send', exact=True).click()
    expect(board.locator('.msg pre')).to_contain_text(['Ready to review this experiment.', 'Review the held-out dataset.'])
    page.reload()
    expect(page.locator('#conversation-team')).to_be_visible()
    expect(board.locator('.msg pre')).to_contain_text(['Ready to review this experiment.', 'Review the held-out dataset.'])
    assert board.evaluate('node => node.view.b') == identity


@pytest.mark.parametrize('theme_tokens', [
    ('light', '#ffffff', '#1b1f3a', '#ff5fa2', '#1b1f3a', 1),
    ('dark', '#242943', '#edf0fa', '#ff5fa2', '#1b1f3a', .8),
    ('custom', '#253d31', '#e8ffef', '#652891', '#ffffff', .65),
])
def test_conversation_surfaces_consume_resolved_theme_tokens(chat_browser, team, theme_tokens, tmp_path):
    from playwright.sync_api import expect

    theme, surface, ink, pink, pink_ink, density = theme_tokens

    helper(team, 'theme-reviewer')[1].room('create', '#theme')
    served, page = chat_browser
    page.goto(f'http://127.0.0.1:{served.port}/ui#chat')
    page.locator('#chat-model-button').wait_for(state='visible')
    page.evaluate('''settings => {
      const root = document.documentElement;
      root.dataset.theme = settings.theme;
      root.style.fontSize = '18px';
      for (const [key,value] of Object.entries(settings.tokens)) root.style.setProperty(key,value);
    }''', {'theme': theme, 'tokens': {
        '--poolhouse-ui-bg': surface, '--poolhouse-ui-surface': surface, '--poolhouse-ui-sunken': surface,
        '--poolhouse-ui-text': ink, '--poolhouse-ui-muted': ink, '--poolhouse-ui-accent': pink, '--poolhouse-ui-accent-ink': ink,
        '--poolhouse-ui-on-accent': pink_ink, '--poolhouse-pink': pink, '--poolhouse-cyan': '#2de2e6',
        '--poolhouse-pink-ink': pink_ink, '--ui-density': str(density), '--poolhouse-ui-font': 'Georgia, serif',
    }})
    expected = page.evaluate('''values => {
      const sample = document.createElement('span'); document.body.append(sample);
      const result = values.map(value => {sample.style.color=value; return getComputedStyle(sample).color;});
      sample.remove(); return result;
    }''', [surface, ink, pink, pink_ink])
    actual = page.locator('#conversation-model').evaluate('''node => ({
      background:getComputedStyle(node).backgroundColor, ink:getComputedStyle(node).color,
      font:getComputedStyle(node).fontFamily, padding:parseFloat(getComputedStyle(node.querySelector('.chat-toolbar')).paddingLeft),
      title:parseFloat(getComputedStyle(node.querySelector('h1')).fontSize)
    })''')
    assert actual['background'] == expected[0]
    assert actual['ink'] == expected[1]
    assert 'Georgia' in actual['font']
    assert actual['padding'] == pytest.approx(28 * density)
    assert actual['title'] > 20
    send = page.locator('#chat-send').evaluate('node => ({bg:getComputedStyle(node).backgroundColor,ink:getComputedStyle(node).color})')
    assert send == {'bg': expected[2], 'ink': expected[3]}
    page.locator('#chat-model-button').click()
    expect(page.locator('#chat-model-dialog')).to_be_visible()
    assert page.locator('#chat-model-dialog').evaluate('node => getComputedStyle(node).backgroundColor') == expected[0]
    page.get_by_role('button', name='Close', exact=True).click()
    page.get_by_role('navigation', name='Main navigation').get_by_role('link', name='Jobs', exact=True).click()
    page.get_by_label('Workspace', exact=True).select_option('local')
    page.locator('#conversation-channels').get_by_role('button', name='#theme', exact=True).click()
    board = page.locator('chat-view poolhouse-board')
    expect(board.get_by_label('Message', exact=True)).to_be_visible()
    assert board.locator('main header').evaluate('node => getComputedStyle(node).backgroundColor') == expected[0]
    assert board.locator('.composer').evaluate('node => getComputedStyle(node).backgroundColor') == expected[0]
    assert board.get_by_label('Message', exact=True).evaluate('node => getComputedStyle(node).color') == expected[1]
    page.screenshot(path=str(tmp_path / f'conversations-theme-{theme}.png'), full_page=True)


def test_unshared_workspace_is_selected_and_team_messages_render(chat_browser, team, monkeypatch, tmp_path):
    from playwright.sync_api import expect

    from poolhouse.fleet import project_client, project_source
    from poolhouse.fleet.projects import ProjectRegistry, identity
    from poolhouse.net import git

    monkeypatch.delenv('POOLHOUSE_BOARD')
    checkout = tmp_path / 'experiment-workspace'
    checkout.mkdir()
    git.run(['init'], cwd=checkout)
    git.run(['remote', 'add', 'origin', 'https://code.example.invalid/team/team-demo.git'], cwd=checkout)
    registry = ProjectRegistry(tmp_path / 'registry', 'fixture-device', (checkout,))
    project = identity(checkout)
    member_on(team, checkout, 'team-demo-helper').post('#general', 'note', 'The team experiment is ready.')
    monkeypatch.setattr(project_client, 'members', lambda ui: [])
    monkeypatch.setattr(project_source, 'build', lambda *args: pytest.fail('Board chooser published source'))
    served, page = chat_browser
    served.ui.projects = registry
    session = served.ui.sessions.open('fixture-person', 'launch-ticket')
    page.context.add_cookies([{'name': 'poolhouse_ui', 'value': session.sid,
                              'url': f'http://127.0.0.1:{served.port}/ui', 'httpOnly': True}])
    assert registry.get(project).shared is False
    assert registry.list() == []
    page.goto(f'http://127.0.0.1:{served.port}/ui#board')
    expect(page.get_by_label('Workspace', exact=True)).to_have_value(project)
    board = page.locator('chat-view poolhouse-board')
    assert board.get_attribute('endpoint') == f'/ui/projects/{project}/board'
    expect(page.locator('#conversation-direct').get_by_text('No direct messages yet.', exact=True)).to_be_visible()
    page.locator('#conversation-channels').get_by_role('button', name='#general', exact=False).click()
    expect(board.get_by_label('Hide agent chatter', exact=True)).to_be_checked()
    expect(board.get_by_role('region', name='Message focus').get_by_role('status')).to_have_text('1 agent message hidden on this loaded page.')
    expect(board.locator('.msg pre')).to_have_count(0)
    capture(page, tmp_path, 'channel-default-filter')
    reveal_agent_history(page, board, tmp_path)
    expect(board.locator('.msg pre')).to_contain_text('The team experiment is ready.')
    capture(page, tmp_path, 'unshared-workspace-revealed')
    assert registry.get(project).shared is False
    assert registry.list() == []
    assert not (tmp_path / 'registry' / 'project-bundles').exists()


def existing_dm_directory(team):
    """43 sessions on the board (one main session and 42 subagents of it, as the board allows at most 16 main sessions), one of which has a room and a conversation with the person: the sessions, that one's name and how the page names it."""
    worker, session = helper(team, 'helper-0')
    helpers = [(worker, session)] + [helper(team, f'helper-{number}', parent=worker) for number in range(1, 43)]
    session.room('create', '#experiments')
    session.post(team.me.name, 'note', 'Existing experiment discussion.')
    return helpers, worker.name, display_name(session, worker.name)


def test_sidebar_keeps_agent_directory_in_new_dm_and_searches_existing_conversations(chat_browser, team, tmp_path):
    from playwright.sync_api import expect

    helpers, worker_id, worker_label = existing_dm_directory(team)
    served, page = chat_browser
    saved = served.ui.conversations.start(model='model-a', title='Experiment plan')
    served.ui.conversations.append(saved.id, 'assistant', 'Recorded model conversation.')
    page.set_viewport_size({'width': 1440, 'height': 900})
    page.goto(f'http://127.0.0.1:{served.port}/ui#chat')
    page.get_by_label('Workspace', exact=True).select_option('local')
    expect(page.locator('#chat-list').get_by_role('link', name='Experiment plan', exact=True)).to_be_visible()
    expect(page.locator('#conversation-models').get_by_role('button', name='● model-a', exact=True)).to_be_in_viewport()
    page.screenshot(path=str(tmp_path / 'sidebar-existing-dms.png'), full_page=True)
    search = page.get_by_label('Search conversations and channels', exact=True)
    expect(search).to_have_attribute('placeholder', 'Search model chats…')
    search.fill('Experiment')
    expect(page.locator('#chat-list').get_by_role('link', name='Experiment plan', exact=True)).to_be_visible()
    search.fill('')
    page.get_by_role('navigation', name='Main navigation').get_by_role('link', name='Jobs', exact=True).click()
    direct = page.locator('#conversation-direct')
    expect(direct.locator(':scope > button')).to_have_count(1)
    expect(direct.locator('[aria-label="1 unread messages"]')).to_be_visible()
    expect(search).to_have_attribute('placeholder', 'Search boards and agents…')
    search.fill('Experiment')
    expect(page.locator('#conversation-channels').get_by_role('button', name='#experiments', exact=True)).to_be_visible()
    expect(direct.locator(':scope > button')).to_have_count(0)
    search.fill(worker_label)
    expect(direct.locator(':scope > button')).to_have_count(1)
    expect(page.locator('#conversation-channels > button')).to_have_count(0)
    search.fill('')
    directory = page.locator('#conversation-directory')
    assert directory.locator('button').count() >= 43
    selected_id = helpers[-1][0].name
    directory.locator(f'button[title="{selected_id}"]').click()
    board = page.locator('chat-view poolhouse-board')
    expect(page.locator('#conversation-team')).to_be_visible()
    assert board.evaluate('node => node.target().to') == selected_id
    expect(direct.locator(':scope > button')).to_have_count(2)
    active = direct.locator(f':scope > button[title="{selected_id}"]')
    expect(active).to_have_attribute('aria-current', 'true')
    assert len(board_page.conversations(team.me)['conversations']) == 1
    page.reload()
    expect(active).to_have_attribute('aria-current', 'true')
    expect(direct.locator(':scope > button')).to_have_count(2)
    assert len(board_page.conversations(team.me)['conversations']) == 1
    direct.locator(f':scope > button[title="{worker_id}"]').click()
    expect(board.locator('.msg pre')).to_contain_text('Existing experiment discussion.')
    page.reload()
    expect(direct.locator(':scope > button')).to_have_count(1)
    expect(board.locator('.msg pre')).to_contain_text('Existing experiment discussion.')


def test_channel_history_scrolls_with_composer_visible_at_all_viewport_sizes(chat_browser, team, tmp_path):
    from playwright.sync_api import expect

    _, session = helper(team, 'history-helper')
    for number in range(24):
        session.post('#general', 'note', f'History message {number}\nRecorded experiment details.\nRecorded evaluation details.')
    served, page = chat_browser
    page.goto(f'http://127.0.0.1:{served.port}/ui#board')
    page.get_by_label('Workspace', exact=True).select_option('local')
    page.locator('#conversation-channels').get_by_role('button', name='#general', exact=False).click()
    board = page.locator('chat-view poolhouse-board')
    expect(board.get_by_label('Hide agent chatter', exact=True)).to_be_checked()
    board.get_by_role('button', name='Show all messages', exact=True).click()
    expect(board.locator('.msg pre')).to_have_count(24)
    composer = board.get_by_role('textbox', name='Message', exact=True)
    for width, height in [(1360, 900), (1360, 640), (1360, 420), (390, 844)]:
        page.set_viewport_size({'width': width, 'height': height})
        expect(composer).to_be_in_viewport()
        expect(board.get_by_role('button', name='Send', exact=True)).to_be_in_viewport()
        bounds = composer.bounding_box()
        assert bounds['y'] >= 0 and bounds['y'] + bounds['height'] <= height
        geometry = board.evaluate('node => ({history:node.feed.scrollHeight, visible:node.feed.clientHeight, height:node.getBoundingClientRect().height})')
        assert 0 < geometry['visible'] < geometry['history']
        assert geometry['height'] <= height
        assert page.evaluate('document.documentElement.scrollHeight <= innerHeight'), page.evaluate('''() => ({width:innerWidth,height:innerHeight,scroll:document.documentElement.scrollHeight,rail:document.querySelector('.workspace-rail').getBoundingClientRect().bottom,workspace:document.querySelector('#workspace').getBoundingClientRect().bottom,chat:document.querySelector('#chat').getBoundingClientRect().bottom,team:document.querySelector('#conversation-team').getBoundingClientRect().bottom})''')
        if height == 420:
            links = page.get_by_role('navigation', name='Main navigation').get_by_role('link')
            links.first.focus()
            for _ in range(page.locator('.workspace-rail a, .workspace-rail button').count()):
                if page.get_by_role('link', name='Settings', exact=True).evaluate('node => node === document.activeElement'):
                    break
                page.keyboard.press('Tab')
            settings = page.get_by_role('link', name='Settings', exact=True)
            expect(settings).to_be_focused()
            expect(settings).to_be_in_viewport()
            assert page.evaluate('document.documentElement.scrollHeight <= innerHeight')
        board.evaluate('node => { node.feed.scrollTop = node.feed.scrollHeight; }')
        capture(page, tmp_path, f'history-bottom-{width}-{height}')
        expect(board.locator('.msg pre').last).to_be_in_viewport()
        expect(composer).to_be_in_viewport()
        if height == 420:
            short_history_states(page, board, composer, tmp_path)
        composer.fill('Unsent channel draft')
        page.screenshot(path=str(tmp_path / f'channel-fixed-{width}-{height}.png'))
        composer.fill('')

    page.get_by_role('button', name='Message boards and direct messages ▾').click()
    expect(page.locator('chat-view .chats')).to_be_visible()
    expect(composer).to_be_in_viewport()
    expect(board.get_by_role('button', name='Send', exact=True)).to_be_in_viewport()
    assert page.evaluate('document.documentElement.scrollHeight <= innerHeight')
    page.screenshot(path=str(tmp_path / 'channel-fixed-mobile-expanded.png'))


def test_bounded_history_navigation_keeps_message_nodes_scroll_and_draft(chat_browser, team):
    from playwright.sync_api import expect

    from poolhouse.workspace.board_pages import page as message_page

    served, browser = chat_browser
    rows = [{'seq': seq, 'from': 'owner', 'role': 'human', 'type': 'note',
             'ts': 1, 'body': f'Message {seq}'} for seq in range(1, 100001)]
    calls = []

    def messages(route):
        from urllib.parse import parse_qs, urlsplit
        query = parse_qs(urlsplit(route.request.url).query)
        after = int(query.get('after', ['0'])[0])
        before = int(query.get('before', ['0'])[0])
        calls.append((after, before))
        route.fulfill(json=message_page(rows, lambda row: row, 100, after, before))

    browser.route('**/ui/board/messages?*', messages)
    browser.goto(f'http://127.0.0.1:{served.port}/ui#board')
    browser.get_by_label('Workspace', exact=True).select_option('local')
    browser.locator('#conversation-channels').get_by_role('button', name='#general').click()
    board = browser.locator('chat-view poolhouse-board')
    expect(board.locator('.msg')).to_have_count(100)
    editor = board.get_by_role('textbox', name='Message', exact=True)
    editor.fill('Keep this draft while reading history.')
    board.evaluate('node => { node.retained = node.feed.querySelector("[data-seq=\\"99901\\"]"); node.feed.scrollTop = 90; node.anchor = [...node.feed.querySelectorAll("[data-seq]")].find(item => item.offsetTop >= node.feed.scrollTop); node.anchorDelta = node.anchor.offsetTop - node.feed.scrollTop; }')
    board.get_by_role('button', name='Load older messages').click()
    expect(board.locator('.msg')).to_have_count(200)
    assert board.evaluate('node => node.retained === node.feed.querySelector("[data-seq=\\"99901\\"]")')
    expect(editor).to_have_value('Keep this draft while reading history.')
    assert board.evaluate('node => Math.abs(node.anchor.offsetTop - node.feed.scrollTop - node.anchorDelta)') <= 1, board.evaluate('node => ({top:node.feed.scrollTop,height:node.feed.clientHeight,total:node.feed.scrollHeight,anchor:node.anchor.offsetTop,delta:node.anchorDelta,main:node.main.clientHeight,host:node.clientHeight})')
    board.get_by_role('button', name='Load older messages').click()
    expect(board.locator('.msg').first).to_contain_text('Message 99701')
    expect(board.locator('.msg')).to_have_count(200)
    board.evaluate('node => node.load()')
    expect(board.locator('.msg').first).to_contain_text('Message 99701')
    expect(board.locator('.msg').last).to_contain_text('Message 99900')
    board.get_by_role('button', name='Load newer messages').click()
    expect(board.locator('.msg').last).to_contain_text('Message 100000')
    expect(board.locator('.msg').first).to_contain_text('Message 99801')
    assert (99900, 0) in calls
    board.get_by_role('button', name='Jump to latest').click()
    expect(board.locator('.msg').last).to_contain_text('Message 100000')
    browser.get_by_role('navigation', name='Main navigation').get_by_role('link', name='Chat', exact=True).click()
    browser.locator('#chat-new').click()
    assert board.evaluate('node => node.stopped') is False
