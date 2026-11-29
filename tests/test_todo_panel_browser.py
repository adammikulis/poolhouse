"""The task list beside Chat: edited in place, reordered, held and deleted; panels fold away, and a phone has a Tasks tab."""

import pytest
from browser_expect import expect
from test_chat_workspace_discovery_browser import (
    activity_workspace,
    chat_browser,
    founded_node,
    governed,
    team,
)

from poolhouse.fleet import todo

__all__ = ['activity_workspace', 'chat_browser', 'founded_node', 'governed', 'team']
pytest_plugins = ['node_kit', 'testfarm_kit']
pytestmark = pytest.mark.slow


def kept(page, root, wanted):
    for _ in range(100):
        if (found := [row['text'] for row in todo.items(root)]) == wanted:
            return
        page.wait_for_timeout(100)
    assert found == wanted


def test_tasks_are_edited_in_place_beside_the_chat(activity_workspace, tmp_path):
    app, page, _identifier, _member = activity_workspace
    root = tmp_path / 'active-workspace'
    page.goto(f'http://127.0.0.1:{app.port}/ui/#chat')
    panel = page.locator('todo-panel')
    new = panel.get_by_label('New task', exact=True)
    for text in ('PLUMBING first', 'PLUMBING second'):
        new.fill(text)
        new.press('Enter')
        expect(new).to_have_value('')
    rows = panel.locator('.todo-list li')
    expect(rows).to_have_count(2)
    chat, side = page.locator('#conversation-model').bounding_box(), panel.locator('aside').bounding_box()
    assert side['x'] >= chat['x'] + chat['width'] - 1, 'the task list is on the right of the conversation'
    field = rows.nth(0).get_by_label('Task', exact=True)
    field.fill('PLUMBING first, edited')
    field.press('Enter')
    kept(page, root, ['PLUMBING first, edited', 'PLUMBING second'])
    rows.nth(1).hover()
    rows.nth(1).get_by_role('button', name='Move up').click()
    kept(page, root, ['PLUMBING second', 'PLUMBING first, edited'])
    rows.nth(0).hover()
    rows.nth(0).get_by_role('button', name='Hold').click()
    expect(rows.nth(0)).to_have_attribute('data-held', 'true')
    rows.nth(1).hover()
    rows.nth(1).get_by_role('button', name='Delete').click()
    expect(rows).to_have_count(1)
    assert [(row['text'], row['held']) for row in todo.items(root)] == [('PLUMBING second', True)]
    toggle = page.locator('#todo-toggle')
    toggle.click()
    expect(panel.locator('aside')).to_be_hidden()
    toggle.click()
    expect(panel.locator('aside')).to_be_visible()
    page.locator('#conversation-list-toggle').click()
    expect(page.locator('#conversation-sidebar')).to_be_hidden()
    page.locator('#conversation-list-toggle').click()
    expect(page.locator('#conversation-sidebar')).to_be_visible()


def test_on_a_phone_the_task_list_is_a_tab(activity_workspace):
    app, page, _identifier, _member = activity_workspace
    page.set_viewport_size({'width': 390, 'height': 800})
    page.goto(f'http://127.0.0.1:{app.port}/ui/#chat')
    aside = page.locator('todo-panel aside')
    expect(aside).to_be_hidden()
    page.locator('#todo-toggle').click()
    expect(aside).to_be_in_viewport()
    page.get_by_label('New task', exact=True).fill('PLUMBING from the phone')
    page.get_by_label('New task', exact=True).press('Enter')
    expect(page.locator('todo-panel .todo-list li')).to_have_count(1)
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
    page.locator('#todo-toggle').click()
    expect(aside).to_be_hidden()
