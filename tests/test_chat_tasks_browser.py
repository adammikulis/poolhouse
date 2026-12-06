"""Tasks use the selected workspace while conversations remain accessible."""

import pytest
from browser_expect import expect
from test_chat_workspace_discovery_browser import (  # noqa: F401
    activity_workspace,
    chat_browser,
    founded_node,
    governed,
    team,
)

pytest_plugins = ['node_kit']
pytestmark = pytest.mark.slow


def test_workspace_tasks_remain_accessible_in_team_and_model_chat(activity_workspace, tmp_path):  # noqa: F811
    app, page, identifier, _member = activity_workspace
    calls = []
    def tasks(route):
        calls.append((route.request.method, route.request.url, route.request.post_data_json))
        if route.request.method == 'POST':
            route.fulfill(json={'id': 'one'})
        else:
            route.fulfill(json={'tasks': [{'id': 'one', 'title': 'Ship the feature', 'description': 'Useful work',
                                          'acceptance': ['Tests pass'], 'state': 'queued'}]})
    page.route(f'**/ui/projects/{identifier}/tasks', tasks)
    page.goto(f'http://127.0.0.1:{app.port}/ui/#chat')
    expect(page.get_by_label('Workspace', exact=True)).to_have_value(identifier)
    expect(page.locator('.chat-task-list')).to_contain_text('Ship the feature')
    page.locator('.chat-task-list button').click()
    expect(page.locator('.chat-task-detail')).to_contain_text('Tests pass')
    page.screenshot(path=str(tmp_path / 'task-panel-model.png'))
    page.locator('#conversation-tasks-toggle').click()
    expect(page.locator('.task-panel')).to_be_hidden()
    page.locator('#conversation-tasks-toggle').click()
    expect(page.locator('.task-panel')).to_be_visible()
    page.goto(f'http://127.0.0.1:{app.port}/ui/#board')
    expect(page.locator('#conversation-team')).to_be_visible()
    page.locator('#conversation-tasks-toggle').click()
    expect(page.locator('.task-panel')).to_be_hidden()
    page.locator('#conversation-tasks-toggle').click()
    expect(page.locator('.task-panel')).to_be_visible()
    page.screenshot(path=str(tmp_path / 'task-panel-team.png'))
    page.locator('.chat-task-create summary').click()
    page.locator('.chat-task-form [name=title]').fill('Add a test')
    page.locator('.chat-task-form [name=acceptance]').fill('Test passes')
    page.locator('.chat-task-form button').click()
    expect(page.locator('.chat-task-form [name=title]')).to_have_value('')
    assert any(method == 'POST' and doc.get('spec', {}).get('title') == 'Add a test' for method, _, doc in calls)
    page.locator('.chat-task-list button').click()
    page.locator('.chat-task-detail').get_by_role('button', name='Hold', exact=True).click()
    expect(page.locator('.chat-task-detail')).to_contain_text('Ship the feature')
    assert any(method == 'POST' and doc.get('action') == 'hold' and doc['held'] is True for method, _, doc in calls)


def test_tasks_open_and_close_on_a_narrow_screen(activity_workspace, tmp_path):  # noqa: F811
    app, page, identifier, _member = activity_workspace
    page.set_viewport_size({'width': 390, 'height': 844})
    page.route(f'**/ui/projects/{identifier}/tasks', lambda route: route.fulfill(json={'tasks': [
        {'id': 'one', 'title': 'Review changes', 'description': 'Inspect the result',
         'acceptance': ['Changes are reviewed'], 'state': 'queued'}]}))
    page.goto(f'http://127.0.0.1:{app.port}/ui/#chat')
    expect(page.get_by_label('Workspace', exact=True)).to_have_value(identifier)
    expect(page.locator('.task-panel')).to_be_hidden()
    page.locator('#conversation-tasks-toggle').click()
    expect(page.locator('.task-panel')).to_be_visible()
    page.locator('.chat-task-list button').click()
    expect(page.locator('.chat-task-detail')).to_contain_text('Changes are reviewed')
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
    assert page.locator('#chat').evaluate('e => getComputedStyle(e).gridTemplateColumns.split(\" \").length') == 1
    page.screenshot(path=str(tmp_path / 'task-panel-mobile-open.png'))
    page.locator('#conversation-tasks-toggle').click()
    expect(page.locator('.task-panel')).to_be_hidden()
    page.screenshot(path=str(tmp_path / 'task-panel-mobile-closed.png'))
