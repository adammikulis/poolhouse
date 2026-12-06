"""Coding uses the session-authorized registered project for each turn."""
from pathlib import Path
from types import SimpleNamespace

import pytest

from poolhouse.workspace import coding_routes


def test_coding_project_is_resolved_by_id_with_current_session(tmp_path, monkeypatch):
    calls = []
    def current():
        return True
    registry = SimpleNamespace(resolve_coding_project=lambda ident, *, current: calls.append((ident, current)) or SimpleNamespace(root=str(tmp_path)))
    conversation = SimpleNamespace(settings={'project_id': 'a' * 32}, policy_revision=4)
    request = SimpleNamespace(ui=SimpleNamespace(projects=registry, conversations=SimpleNamespace(get=lambda _: conversation)))
    monkeypatch.setattr(coding_routes.setup_context, 'bind', lambda _: SimpleNamespace(current=current))
    assert coding_routes.project(request, 'chat', 'a' * 32, 4) == Path(tmp_path)
    assert calls == [('a' * 32, current)]


def test_coding_project_requires_registered_selection(monkeypatch):
    request = SimpleNamespace(ui=SimpleNamespace(projects=None, conversations=SimpleNamespace(get=lambda _: None)))
    monkeypatch.setattr(coding_routes.setup_context, 'bind', lambda _: SimpleNamespace(current=lambda: True))
    with pytest.raises(ValueError, match='project'):
        coding_routes.project(request, 'chat', 'a' * 32, 4)


def test_coding_project_rejects_expired_session(tmp_path, monkeypatch):
    def current():
        return False
    registry = SimpleNamespace(resolve_coding_project=lambda ident, *, current: SimpleNamespace(root=str(tmp_path)))
    conversation = SimpleNamespace(settings={'project_id': 'a' * 32}, policy_revision=4)
    request = SimpleNamespace(ui=SimpleNamespace(projects=registry, conversations=SimpleNamespace(get=lambda _: conversation)))
    monkeypatch.setattr(coding_routes.setup_context, 'bind', lambda _: SimpleNamespace(current=current))
    with pytest.raises(PermissionError):
        coding_routes.project(request, 'chat', 'a' * 32, 4)


def test_windows_git_path_separator_is_accepted_for_selected_project(tmp_path, monkeypatch):
    import os
    import threading

    from poolhouse.fleet import projects

    if os.name != 'nt':
        pytest.skip('Windows Git outputs forward slashes')
    root = tmp_path.resolve()
    ident = 'a' * 32
    selected = SimpleNamespace(root=str(root), id=ident)
    registry = object.__new__(projects.ProjectRegistry)
    registry.lock = threading.RLock()
    monkeypatch.setattr(registry, 'get', lambda _ident: selected)
    monkeypatch.setattr(projects.source_snapshot, 'validate_storage', lambda *_: None)
    monkeypatch.setattr(projects.source_snapshot, 'protected_roots', lambda *_: ())
    monkeypatch.setattr(projects, 'identity', lambda _: ident)
    monkeypatch.setattr(projects.git, 'run', lambda *_, **__: SimpleNamespace(stdout=root.as_posix() + '\n'))
    assert registry.resolve_coding_project(ident, current=lambda: True) is selected


def test_revoked_project_binding_does_not_start_a_worker(tmp_path, monkeypatch):
    from poolhouse.workspace import coding_turns

    calls = []
    conversation = SimpleNamespace(settings={'harness': 'pi', 'permissions': 'read-only', 'execution_mode': 'execute', 'project_id': 'a' * 32}, policy_revision=4)
    store = SimpleNamespace(get=lambda _: conversation, root=tmp_path / 'chats', append=lambda *args: calls.append(args))
    monkeypatch.setattr(coding_turns.harnessing, 'installed_binary', lambda _: 'fixture')
    first = True
    def binding(_id, _revision):
        nonlocal first
        if first:
            first = False
            return tmp_path / 'project'
        raise PermissionError('session ended')
    (tmp_path / 'project').mkdir()
    manager = coding_turns.Manager(store)
    with pytest.raises(PermissionError, match='session ended'):
        manager.start('chat', 'inspect', binding)
    assert calls == [] and manager.turns == {}
