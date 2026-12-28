"""Person-authorized Coding route schemas and native subprocess lifecycle."""
from __future__ import annotations

import base64
import json
import shutil
import time

import pytest
from coding_kit import SESSION, fixture_worker
from confined_kit import repository
from launch_support import signed
from node_kit import node_binary, workspace_node  # noqa: F401

from poolhouse import coding_policy
from poolhouse.board import person
from poolhouse.fleet.conversations import Conversations
from poolhouse.fleet.projects import ProjectRegistry, identity
from poolhouse.net import git
from poolhouse.workspace import coding_turns
from tests.kit.daemon import Serving


@pytest.fixture
def coding_api(tmp_path, monkeypatch, workspace_node):  # noqa: F811
    monkeypatch.setenv("POOLHOUSE_WORKSPACE_HOME", str(tmp_path / "workspace"))
    monkeypatch.setattr(coding_turns, "worker", fixture_worker)
    monkeypatch.setattr(coding_turns.harnessing, "binary_for", lambda name: "fixture-cli" if name == "codex" else "")
    server = signed(Serving(tmp_path))
    server.ui.settings.setup_done = True
    server.ui.root = tmp_path
    server.ui.conversations = Conversations(tmp_path / "chats")
    folder = tmp_path / "project"
    repository(folder)
    git.run(["remote", "add", "origin", "https://code.example.invalid/team/repo.git"], cwd=folder)
    owner = workspace_node.member("project-owner")
    workspace_node.allow(owner, "source_add")
    workspace_node.client.call("project_add", "", owner.token, id=workspace_node.board, kind="folder", path=str(folder))
    server.ui.projects = ProjectRegistry(tmp_path / "registry", "test-device")
    server.ui.projects.discover((folder,))
    made =server.ui.conversations.start(model="test-model", settings={"project_id": identity(folder), "permissions": "read-only", "execution_mode": "execute", "harness": "codex"})
    try:
        yield server, made, workspace_node
    finally:
        if hasattr(server.ui, "coding_turns"):
            for turn in server.ui.coding_turns.turns.values():
                if turn.state in ("starting", "running", "cancelling"):
                    turn.cancel()
        server.close()


def sessions(node, retired=False):
    """The sessions of the board as the person's session sees them, without the members the test registered itself."""
    own = {member.name for member in node.members.values()}
    return [a for a in person.on(node.client, node.board).agents(retired=retired) if a.name not in own]


def post(server, cid, operation, body, **options):
    return server.call(f"/ui/coding/{cid}/{operation}", method="POST", body=body, **options,
                       headers={"Origin": f"http://127.0.0.1:{server.port}", "Sec-Fetch-Site": "same-origin"})


def finished(server, cid):
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        status, result, _ = server.call(f"/ui/coding/{cid}/status")
        assert status == 200
        if result["state"] in ("completed", "failed", "cancelled"):
            return result
        time.sleep(.02)
    pytest.fail("coding turn did not finish")


def test_native_turns_resume_and_revoke_only_their_agent(coding_api):
    server, conversation, node = coding_api
    assert post(server, conversation.id, "start", {"message": "inspect the brakes"})[0] == 202
    first = finished(server, conversation.id)
    assert first["state"] == "completed", first
    assert post(server, conversation.id, "start", {"message": "inspect the sensors"})[0] == 202
    final = finished(server, conversation.id)
    assert final["state"] == "completed"
    assert final["session"] == SESSION
    saved = server.ui.conversations.get(conversation.id)
    assert [message.content for message in saved.messages] == ["inspect the brakes", "[CANNED RESPONSE, NOT A MODEL] Inspected: inspect the brakes",
                                                              "inspect the sensors", "[CANNED RESPONSE, NOT A MODEL] Inspected: inspect the sensors"]
    persons = person.on(node.client, node.board)
    live = {a.name: a for a in sessions(node)}
    assert [a.harness for a in live.values()] == ["poolhouse-ui"] and persons.name in live
    ended = [a for a in sessions(node, retired=True) if a.retired]
    assert [a.parent for a in ended] == [persons.name, persons.name]
    kept = {path.name for path in (node.state / "client" / node.board).glob("*.token")}
    assert kept == {f"{persons.name}.token", *(f"{member.name}.token" for member in node.members.values())}


def test_preview_turn_keeps_the_users_message_and_delivers_preview_instructions(coding_api):
    server, conversation, _node = coding_api
    assert post(server, conversation.id, "start", {"message": "Make a game", "preview": True})[0] == 202
    assert finished(server, conversation.id)["state"] == "completed"
    messages = server.ui.conversations.get(conversation.id).messages
    assert messages[0].content == "Make a game"
    assert messages[1].content.startswith("[CANNED RESPONSE, NOT A MODEL] Inspected: Make a game")
    assert "public/" in messages[1].content


@pytest.mark.parametrize("preview", ["yes", 1, None, [], {}])
def test_preview_choice_must_be_a_boolean(coding_api, preview):
    server, conversation, _node = coding_api
    assert post(server, conversation.id, "start", {"message": "Make a game", "preview": preview})[0] == 400
    assert server.ui.conversations.get(conversation.id).messages == []


def test_preview_snapshot_is_the_selected_projects_page_for_the_signed_in_page_only(coding_api):
    server, conversation, _node = coding_api
    folder = server.ui.root / "project"
    site = folder / "public"
    site.mkdir()
    (site / "index.html").write_text('<script src="game.js"></script><script src="../notes.js"></script><img src="https://elsewhere.invalid/x.png">', encoding="utf-8")
    (site / "game.js").write_text("play()", encoding="utf-8")
    (site / ".env").write_text("TOKEN=hunter2", encoding="utf-8")
    (site / "credentials.json").write_text("hunter2", encoding="utf-8")
    (folder / "notes.js").write_text("OUTSIDE-THE-SITE-FOLDER", encoding="utf-8")
    path =f"/ui/coding/{conversation.id}/preview"
    window = {"Sec-Fetch-Site": "same-origin"}
    status, shown, headers = server.call(path, headers=window)
    assert status == 200 and headers["Cache-Control"] == "no-store", shown
    assert [asset["path"] for asset in shown["assets"]] == ["game.js"] and "hunter2" not in json.dumps(shown)
    assert "OUTSIDE-THE-SITE-FOLDER" not in json.dumps(shown) and base64.b64encode(b"OUTSIDE-THE-SITE-FOLDER").decode() not in json.dumps(shown)
    for refused in (server.call(path, cookie="", headers=window), server.call(path, cookie="poolhouse_session=not-a-session", headers=window),
                    server.call(path, headers={"Sec-Fetch-Site": "cross-site"}), server.call(path, ui_header=False, headers=window),
                    server.call(path, headers={**window, "Origin": "https://evil.invalid"})):
        assert refused[0] in (401, 403) and "html" not in refused[1], refused
    assert server.call(path + "?output=../..", headers=window)[0] != 200
    by_project = f"/ui/projects/{conversation.settings['project_id']}/preview"   # the chat before it has a conversation asks here
    assert server.call(by_project, headers=window)[1]["assets"] == shown["assets"]
    for asked in (path, by_project):   # a poll that holds the last stamp is told nothing changed, with no file read or sent
        assert server.call(f"{asked}?known={shown['stamp']}", headers=window)[1] == {"unchanged": True, "stamp": shown["stamp"]}
    for refused in (server.call(by_project, cookie="", headers=window), server.call(by_project, headers={"Sec-Fetch-Site": "cross-site"}),
                    server.call(by_project, cookie="", headers={"Sec-Fetch-Site": "cross-site"})):
        assert refused[0] in (401, 403, 409) and "html" not in refused[1], refused


def test_preview_of_a_project_folder_that_was_removed_says_so_instead_of_failing(coding_api):
    server, conversation, _node = coding_api
    shutil.rmtree(server.ui.root / "project")
    window = {"Sec-Fetch-Site": "same-origin"}
    status, body, _ = server.call(f"/ui/coding/{conversation.id}/preview", headers=window)
    assert status == 200 and body["error"] == "The project folder is not available.", (status, body)
    # the project route checks the folder before it reads anything, and says so in its own words
    status, body, _ = server.call(f"/ui/projects/{conversation.settings['project_id']}/preview", headers=window)
    assert status == 403 and "moved or changed" in body["error"], (status, body)


def test_preview_snapshot_of_a_conversation_that_does_not_exist_is_refused(coding_api):
    server, _conversation, _node = coding_api
    assert server.call("/ui/coding/no-such-conversation/preview", headers={"Sec-Fetch-Site": "same-origin"})[0] == 400


def test_cancel_stops_native_process_and_the_next_turn_can_start(coding_api):
    server, conversation, _node = coding_api
    assert post(server, conversation.id, "start", {"message": "wait until cancelled"})[0] == 202
    deadline = time.monotonic() + 10
    while server.ui.coding_turns.status(conversation.id)["session"] != SESSION:
        assert time.monotonic() < deadline
        time.sleep(.02)
    assert post(server, conversation.id, "start", {"message": "second"})[0] == 400
    began = time.monotonic()
    assert post(server, conversation.id, "cancel", {})[0] == 200
    assert finished(server, conversation.id)["state"] == "cancelled"
    assert time.monotonic() - began < 5
    assert post(server, conversation.id, "start", {"message": "continue inspection"})[0] == 202
    resumed = finished(server, conversation.id)
    assert resumed["state"] == "completed"
    assert resumed["session"] == SESSION


@pytest.mark.parametrize("body", [{"message": []}, {"message": ""}, {"message": "hello", "role": "admin"},
                                  {"message": "hello", "parent": "owner"}, [], {"message": "hello", "token": "secret"}])
def test_client_cannot_supply_identity_or_unsupported_fields(coding_api, body):
    server, conversation, _node = coding_api
    assert post(server, conversation.id, "start", body)[0] == 400
    assert server.ui.conversations.get(conversation.id).messages == []


def test_coding_start_requires_person_page_origin_and_ui_header(coding_api):
    server, conversation, _node = coding_api
    path = f"/ui/coding/{conversation.id}/start"
    body = {"message": "hello"}
    assert server.call(path, method="POST", body=body)[0] == 403
    assert server.call(path, method="POST", body=body, headers={"Origin": "https://evil.invalid"})[0] == 403
    assert server.call(path, method="POST", body=body, ui_header=False,
                       headers={"Origin": f"http://127.0.0.1:{server.port}"})[0] == 403
    assert server.ui.conversations.get(conversation.id).messages == []


def test_coding_extension_is_declared_in_installed_metadata():
    from importlib.metadata import entry_points
    entries = [entry for entry in entry_points(group="poolhouse.ui_routes") if entry.name == "coding"]
    assert len(entries) == 1
    assert entries[0].value == "poolhouse.workspace.coding_routes:route"
    assert entries[0].load().__module__ == "poolhouse.workspace.coding_routes"


def test_launcher_refusal_is_failed_instead_of_a_completed_empty_turn(coding_api):
    server, conversation, node = coding_api
    assert post(server, conversation.id, "start", {"message": "startup rejected"})[0] == 202
    status = finished(server, conversation.id)
    assert status["state"] == "failed"
    assert "status 2" in status["error"]
    assert [a.harness for a in sessions(node, retired=True) if a.harness != "poolhouse-ui"] == []
    assert len(server.ui.conversations.get(conversation.id).messages) == 1


def test_joined_coding_session_is_required_before_starting_a_worker(coding_api, monkeypatch):
    server, conversation, _node = coding_api
    monkeypatch.setattr(server.ui, "founded", lambda: True)
    assert post(server, conversation.id, "start", {"message": "unsigned"}, cookie="")[0] == 401
    assert server.ui.conversations.get(conversation.id).messages == []
    cookie = server.ui.sessions.cookie_header(server.ui.sessions.open("person", "launch-ticket"))
    status, _result, _headers = server.call(f"/ui/coding/{conversation.id}/start", method="POST",
        body={"message": "signed"}, cookie=cookie,
        headers={"Origin": f"http://127.0.0.1:{server.port}", "Sec-Fetch-Site": "same-origin"})
    assert status == 202


def test_catalogue_uses_real_modelinfo_paths_and_coding_profile(monkeypatch, tmp_path):
    from poolhouse.hub.discover import ModelInfo
    from poolhouse.workspace import coding_routes, localmodel

    installed = ModelInfo(id="model", name="Qwen3.8-27B-Q4_K_XL.gguf", path=tmp_path / "model.gguf",
                          format="gguf", size_bytes=1234, source="local")
    monkeypatch.setattr(coding_routes.hub, "discover", lambda **kwargs: [installed])
    calls = []
    def choose(**kwargs):
        calls.append(kwargs)
        return localmodel.Pick(ref=installed.id, name=installed.name)
    monkeypatch.setattr(coding_routes.localmodel, "choose", choose)
    result = coding_routes.catalogue()
    assert result["models"] == [{"name": installed.name, "ref": str(installed.path)}]
    assert result["default_model"] == str(installed.path)
    selection = calls[0]["selection"]
    assert selection.coding is True and selection.search is False
    assert selection.context == 0
    assert calls[0]["installed"] == [installed]


def test_launch_adapter_forwards_exact_context_and_mtp_head(monkeypatch):
    from poolhouse import coding

    calls = []
    monkeypatch.setitem(coding.HARNESSES, "codex", lambda argv, **options: calls.append(argv) or 0)
    assert coding.launch_coding_agent("/models/qwen.gguf", coding_policy.Policy("read-only"), "/project", harness="codex", context=262144,
                                     draft="/models/mtp-qwen.gguf") == 0
    assert calls[0][calls[0].index("--ctx") + 1] == "262144"
    assert calls[0][calls[0].index("--draft") + 1] == "/models/mtp-qwen.gguf"


def test_cancel_and_status_stay_responsive_while_conversation_graph_is_locked(coding_api):
    from concurrent.futures import ThreadPoolExecutor

    from poolhouse.lock import only_one

    server, conversation, _node = coding_api
    assert post(server, conversation.id, "start", {"message": "wait until cancelled"})[0] == 202
    deadline = time.monotonic() + 10
    while server.ui.coding_turns.status(conversation.id)["session"] != SESSION:
        assert time.monotonic() < deadline
        time.sleep(.02)
    with (ThreadPoolExecutor(max_workers=1) as requests,
          only_one(server.ui.conversations.root / "conversations.lock")):
        began = time.monotonic()
        assert post(server, conversation.id, "cancel", {})[0] == 200
        status = requests.submit(server.call, f"/ui/coding/{conversation.id}/status")
        assert status.result(timeout=1)[0] == 200
        assert finished(server, conversation.id)["state"] == "cancelled"
        assert not server.ui.coding_turns.turns[conversation.id].process.is_alive()
        assert time.monotonic() - began < 5
    assert server.call("/ui/coding/ffffffffffff/status")[0] == 400
    assert post(server, conversation.id, "start", {"message": "continue inspection"})[0] == 202
    assert finished(server, conversation.id)["state"] == "completed"


@pytest.mark.parametrize("settings", [{"harness": ""}, {"harness": "missing-runtime"}, {"project_id": ""}])
def test_incomplete_tool_capability_never_appends_or_launches(coding_api, settings):
    server, conversation, _node = coding_api
    server.ui.conversations.update(conversation.id, settings=settings, expected_revision=conversation.policy_revision)
    assert post(server, conversation.id, "start", {"message": "must not execute"})[0] == 400
    assert server.ui.conversations.get(conversation.id).messages == []
    assert server.ui.coding_turns.turns == {}


def test_unavailable_runtime_never_appends_or_launches(coding_api, monkeypatch):
    server, conversation, _node = coding_api
    monkeypatch.setattr(coding_turns.harnessing, "binary_for", lambda name: "")
    assert post(server, conversation.id, "start", {"message": "must not execute"})[0] == 400
    assert server.ui.conversations.get(conversation.id).messages == []
    assert server.ui.coding_turns.turns == {}
