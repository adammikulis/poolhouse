"""Coding controls preserve conversations when the selected runtime is unavailable."""
from __future__ import annotations

import pytest
from coding_kit import fixture_worker
from launch_support import sign_in
from node_kit import node_binary, workspace_node  # noqa: F401

from poolhouse.fleet.conversation_settings import DEFAULTS
from poolhouse.fleet.conversations import Conversations
from poolhouse.fleet.projects import ProjectRegistry, identity
from poolhouse.net import git
from poolhouse.workspace import coding_turns
from tests.isolation_kit import without_a_sandbox
from tests.kit.daemon import Serving
from tests.sandbox_kit import AbsentBackend

pytestmark = pytest.mark.slow


@pytest.fixture
def coding_browser(tmp_path, monkeypatch, browser_owner, workspace_node):  # noqa: F811
    monkeypatch.setenv("POOLHOUSE_WORKSPACE_HOME", str(tmp_path / "workspace"))
    without_a_sandbox(monkeypatch, AbsentBackend)
    monkeypatch.setattr(coding_turns, "worker", fixture_worker)
    monkeypatch.setattr(coding_turns.harnessing, "binary_for", lambda name: "fixture-cli" if name == "codex" else "")
    monkeypatch.setattr(coding_turns.harnessing, "installed_binary", lambda name: "")
    served = Serving(tmp_path)
    try:
        served.ui.settings.setup_done = True
        served.ui.conversations = Conversations(tmp_path / "chats")
        served.ui.root = served.ui.conversations.root.parent  # creating a conversation binds it to the daemon's root
        project = tmp_path / "project"
        project.mkdir()
        git.run(["init", "-q"], cwd=project)
        git.run(["remote", "add", "origin", "https://code.example.invalid/team/repo.git"], cwd=project)
        served.ui.projects = ProjectRegistry(tmp_path / "registry", "test-device")
        served.ui.projects.discover((project,))
        with browser_owner.pages() as page:
            name, value = sign_in(served).split("=", 1)
            page.context.add_cookies([{"name": name, "value": value, "url": f"http://127.0.0.1:{served.port}/ui",
                                       "httpOnly": True}])
            page.route("**/ui/conversations/defaults", lambda route: route.fulfill(json={"settings": {**DEFAULTS, "max_output_tokens": 13579}}))
            page.route("**/ui/chat", lambda route: route.fulfill(json={"models": [{"model": "test-model", "local": True}]}))
            page.route("**/ui/coding/catalogue", lambda route: route.fulfill(json={
                "ok": True, "harnesses": [{"name": "pi", "available": True}, {"name": "codex", "available": True}],
                "roles": [{"name": "read-only", "summary": "Inspect without editing"}],
                "default_role": "read-only", "context": 262144,
                "default_model": "test-model", "models": [{"name": "Fixture coding model", "ref": "test-model"}]}))
            yield served, page, project
    finally:
        try:
            if hasattr(served.ui, "coding_turns"):
                for turn in served.ui.coding_turns.turns.values():
                    if turn.state in ("starting", "running", "cancelling"):
                        turn.cancel()
        finally:
            served.close()



def refused(page, composer, prompt):
    from playwright.sync_api import expect

    composer.fill(prompt)
    composer.press("Enter")
    expect(page.locator("#chat-note")).to_contain_text("the selected tool runtime")
    expect(composer).to_have_value(prompt)
    expect(page.get_by_role("button", name="Stop", exact=True)).to_be_hidden()


def test_the_chat_previews_the_selected_projects_site_live_inside_an_isolated_frame(coding_browser):
    from playwright.sync_api import expect

    served, page, project = coding_browser
    site = project / "public"
    site.mkdir()
    (site / "index.html").write_text('<body><script src="app.js"></script></body>', encoding="utf-8")
    script = ('try { parent.document.title; document.body.dataset.parent = "read"; } catch (error) { document.body.dataset.parent = "blocked"; }'
              'try { document.cookie; document.body.dataset.cookie = "read"; } catch (error) { document.body.dataset.cookie = "blocked"; }'
              'document.body.dataset.ran = "{round}";')
    (site / "app.js").write_text(script.replace("{round}", "first"), encoding="utf-8")
    page.goto(f"http://127.0.0.1:{served.port}/ui#chat")
    page.get_by_label("Tools", exact=True).check()
    page.get_by_label("Coding project", exact=True).select_option(identity(project))
    page.get_by_role("button", name="Preview", exact=True).click()
    body = page.frame_locator("#preview-frame").locator("body")
    expect(body).to_have_attribute("data-ran", "first")
    expect(body).to_have_attribute("data-parent", "blocked")
    expect(body).to_have_attribute("data-cookie", "blocked")
    assert page.locator("#preview-frame").get_attribute("sandbox") == "allow-scripts"
    (site / "app.js").write_text(script.replace("{round}", "second"), encoding="utf-8")   # the agent edits the page; the preview follows
    expect(body).to_have_attribute("data-ran", "second")
    page.get_by_role("button", name="Preview", exact=True).click()
    expect(page.locator("#html-preview")).to_be_hidden()


def test_coding_settings_persist_without_recording_a_refused_turn(coding_browser):
    from playwright.sync_api import expect

    served, page, project = coding_browser
    page.goto(f"http://127.0.0.1:{served.port}/ui#chat")
    page.get_by_label("Tools", exact=True).check()
    page.get_by_label("Tool runtime", exact=True).select_option("codex")
    page.get_by_label("Tool permissions", exact=True).select_option("read-only")
    page.get_by_label("Coding project", exact=True).select_option(identity(project))
    expect(page.locator("chat-view #model")).to_have_value("test-model")
    page.get_by_role("button", name="Options", exact=True).click()
    output_tokens = page.get_by_role("slider", name="Maximum output tokens", exact=True)
    expect(output_tokens).to_have_attribute("aria-valuetext", "Custom · 13,579 tokens")
    output_tokens.press("Home")
    output_tokens.press("ArrowRight")
    output_tokens.press("Tab")
    expect(output_tokens).to_have_attribute("aria-valuetext", "512 tokens")
    page.get_by_role("button", name="Options", exact=True).click()
    composer = page.get_by_role("textbox", name="Message", exact=True)
    refused(page, composer, "inspect the brakes")
    cid = page.locator("chat-view").evaluate("chat => chat.open")
    saved = served.ui.conversations.get(cid)
    assert saved.settings["project_id"] == identity(project)
    assert saved.settings["harness"] == "codex"
    assert saved.settings["role"] == "read-only"
    assert saved.settings["max_output_tokens"] == 512
    assert "mode" not in saved.settings
    assert saved.messages == []
    assert served.ui.coding_turns.turns == {}
    page.reload()
    expect(page.get_by_label("Tools", exact=True)).to_be_checked()
    expect(page.get_by_label("Coding project", exact=True)).to_have_value(identity(project))
    expect(page.get_by_label("Tool runtime", exact=True)).to_have_value("codex")
    expect(page.get_by_label("Tool permissions", exact=True)).to_have_value("read-only")
    page.get_by_role("button", name="Options", exact=True).click()
    expect(page.get_by_role("slider", name="Maximum output tokens", exact=True)).to_have_attribute("aria-valuetext", "512 tokens")
    page.get_by_role("button", name="Options", exact=True).click()
    assert served.ui.conversations.get(cid).settings == saved.settings
    refused(page, page.get_by_role("textbox", name="Message", exact=True), "inspect the sensors")
    assert served.ui.conversations.get(cid).messages == []


def test_reload_of_refused_turn_preserves_existing_conversation(coding_browser):
    from playwright.sync_api import expect

    served, page, project = coding_browser
    saved = served.ui.conversations.start(model="test-model", title="Coding history", settings={
        "project_id": identity(project), "role": "read-only", "harness": "codex"})
    served.ui.conversations.append(saved.id, "user", "Existing request")
    served.ui.conversations.append(saved.id, "assistant", "Existing response")
    before = served.ui.conversations.get(saved.id).messages
    page.goto(f"http://127.0.0.1:{served.port}/ui#chat")
    page.get_by_role("link", name=saved.title, exact=True).click()
    expect(page.get_by_label("Tools", exact=True)).to_be_checked()
    expect(page.locator("#chat-send")).to_be_enabled()
    refused(page, page.get_by_role("textbox", name="Message", exact=True), "wait until cancelled")
    assert served.ui.conversations.get(saved.id).messages == before
    assert served.ui.coding_turns.turns == {}
    page.reload()
    expect(page.get_by_role("button", name="Stop", exact=True)).to_be_hidden()
    expect(page.locator("#chat-messages")).to_contain_text("Existing response")
    expect(page.locator("#chat-send")).to_be_enabled()
    refused(page, page.get_by_role("textbox", name="Message", exact=True), "continue inspection")
    assert served.ui.conversations.get(saved.id).messages == before


def test_enter_preserves_draft_until_project_and_runtime_are_ready(coding_browser):
    from playwright.sync_api import expect

    served, page, project = coding_browser
    page.goto(f"http://127.0.0.1:{served.port}/ui#chat")
    page.get_by_label("Tools", exact=True).check()
    page.get_by_label("Tool runtime", exact=True).select_option("codex")
    page.get_by_label("Tool permissions", exact=True).select_option("read-only")
    composer = page.get_by_role("textbox", name="Message", exact=True)
    composer.fill("inspect project")
    expect(page.locator("chat-view #chat-send")).to_be_disabled()
    composer.press("Enter")
    expect(composer).to_have_value("inspect project")
    assert not served.ui.conversations.all()
    page.get_by_label("Coding project", exact=True).select_option(identity(project))
    expect(page.locator("chat-view #chat-send")).to_be_enabled()
    refused(page, composer, "inspect project")
    assert all(conversation.messages == [] for conversation in served.ui.conversations.all())
    assert served.ui.coding_turns.turns == {}


def test_missing_chat_runtime_does_not_bypass_missing_coding_runtime(coding_browser):
    from playwright.sync_api import expect

    served, page, project = coding_browser
    page.unroute("**/ui/chat")
    page.route("**/ui/chat", lambda route: route.fulfill(json={"models": [{"model": "test-model", "local": True}], "runtime_ready": False}))
    page.goto(f"http://127.0.0.1:{served.port}/ui#chat")
    page.get_by_label("Tools", exact=True).check()
    page.get_by_label("Tool runtime", exact=True).select_option("codex")
    page.get_by_label("Tool permissions", exact=True).select_option("read-only")
    page.get_by_label("Coding project", exact=True).select_option(identity(project))
    expect(page.locator("chat-view #chat-send")).to_be_enabled()
    refused(page, page.get_by_role("textbox", name="Message", exact=True), "inspect without chat runtime")
    assert all(conversation.messages == [] for conversation in served.ui.conversations.all())
    assert served.ui.coding_turns.turns == {}


def test_project_picker_selects_a_registered_project_without_a_path(coding_browser, tmp_path):
    from playwright.sync_api import expect

    served, page, project = coding_browser
    selected = identity(project)
    page.add_init_script(f'''window.__TAURI__ = {{core: {{invoke: async () => ({{
      purpose: 'coding-project', status: 'complete', project: {{id: '{selected}', title: 'project'}}
    }})}}}};''')
    page.route('**/ui/setup/projects/pick', lambda route: route.fulfill(json={'ok': True, 'request_id': 'r', 'nonce': 'n'}))
    page.goto(f'http://127.0.0.1:{served.port}/ui#chat')
    page.get_by_label('Tools', exact=True).check()
    page.get_by_role('button', name='Choose a folder…').click()
    expect(page.get_by_label('Coding project', exact=True)).to_have_value(selected)
    expect(page.locator('#chat-project-note')).to_contain_text('Selected project')
    page.screenshot(path=str(tmp_path / 'coding-project-picked.png'))
    settings = page.locator('chat-view').evaluate('chat => chat.coding.settings()')
    assert settings['project_id'] == selected and 'project' not in settings


def test_project_picker_offers_to_create_a_repository(coding_browser):
    from playwright.sync_api import expect

    served, page, project = coding_browser
    selected = identity(project)
    calls = []
    page.add_init_script('''window.__TAURI__ = {core: {invoke: async () => ({
      purpose: 'coding-project', status: 'needs-project', project: {id: 'candidate', title: 'New folder'}
    })}};''')
    page.route('**/ui/setup/projects/pick', lambda route: route.fulfill(json={'ok': True, 'request_id': 'r', 'nonce': 'n'}))
    def create(route):
        calls.append(route.request.post_data_json)
        route.fulfill(json={'ok': True, 'selected': True, 'project': {'id': selected, 'title': 'project'}})
    page.route('**/ui/setup/projects/create', create)
    page.goto(f'http://127.0.0.1:{served.port}/ui#chat')
    page.get_by_label('Tools', exact=True).check()
    page.get_by_role('button', name='Choose a folder…').click()
    expect(page.get_by_role('button', name='Create project', exact=True)).to_be_visible()
    assert calls == []
    page.get_by_role('button', name='Create project', exact=True).click()
    expect(page.get_by_label('Coding project', exact=True)).to_have_value(selected)
    assert calls == [{'candidate_id': 'candidate'}]


def test_opening_local_project_workspace_does_not_require_sharing(coding_browser, tmp_path):
    from playwright.sync_api import expect

    served, page, project = coding_browser
    page.goto(f'http://127.0.0.1:{served.port}/ui#chat')
    expect(page.get_by_label('Workspace', exact=True)).to_have_value(identity(project))
    expect(page.locator('#conversation-channels')).to_contain_text('#general')
    expect(page.locator('.job-panel [role=status]')).to_have_text('No jobs yet.')
    page.locator('.chat-job-create summary').click()
    page.locator('.chat-job-form [name=title]').fill('Inspect the project')
    page.locator('.chat-job-form [name=acceptance]').fill('Inspection is recorded')
    page.locator('.chat-job-form button').click()
    expect(page.locator('.chat-job-list')).to_contain_text('Inspect the project')
    expect(page.locator('#chat-note')).to_be_empty()
    page.screenshot(path=str(tmp_path / 'local-project-created-task.png'))
    assert served.ui.projects.get(identity(project)).shared is False
