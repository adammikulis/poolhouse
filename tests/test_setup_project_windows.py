import os

import pytest


def test_a_chosen_folder_becomes_a_registered_project_and_repeats_attach(tmp_path):
    """The whole flow, on every system: the pull request's Windows job runs it where the receipt and git's paths differ."""
    from poolhouse.fleet.projects import ProjectRegistry
    from poolhouse.fleet.setup_projects import Projects

    root = tmp_path.resolve() / 'state'
    root.mkdir(mode=0o700)
    projects = Projects(root, ProjectRegistry(root, 'fixture-device'))
    chosen = tmp_path.resolve() / 'chosen'
    chosen.mkdir()
    assert projects.select(chosen, 'a' * 32, current=lambda: True)['status'] == 'needs-project'
    result = projects.create('a' * 32, current=lambda: True)
    assert (chosen / '.git' / 'poolhouse-setup-receipt').is_file()
    assert projects.create('a' * 32, current=lambda: True) == result
    assert projects.select(chosen, 'b' * 32, current=lambda: True) == {'status': 'complete', 'project': result}


def test_a_repository_git_made_is_verified_whatever_slashes_git_names_the_folder_with(tmp_path):
    """git for Windows prints the folder as C:/dir; the folder is C:\\dir."""
    from poolhouse.fleet.setup_projects import Projects
    from poolhouse.net import git

    folder = tmp_path.resolve() / 'chosen'
    folder.mkdir()
    git.run(['init', '--initial-branch=workspace', '--template='], cwd=folder, protocols='')
    assert Projects._verify_git(folder, 'a' * 32, committed=False) == ''


@pytest.mark.skipif(os.name != 'nt', reason='native Windows receipt')
def test_a_missing_receipt_is_an_os_error_the_setup_route_answers(tmp_path):
    from poolhouse.fleet.setup_projects import Projects

    with pytest.raises(OSError):
        Projects(tmp_path, None)._receipt(tmp_path, 'a' * 64, lambda: True, write=False)


@pytest.mark.skipif(os.name != 'nt', reason='native Windows receipt')
def test_new_project_receipt_is_private_and_reusable_on_windows(tmp_path):
    from poolhouse import windows_private
    from poolhouse.fleet.setup_projects import Projects

    folder = tmp_path / 'project'
    folder.mkdir()
    projects = Projects(tmp_path, None)
    value = 'a' * 64
    projects._receipt(folder, value, lambda: True, write=True)
    projects._receipt(folder, value, lambda: True, write=False)
    assert not windows_private.problem(folder / 'poolhouse-setup-receipt')
    with pytest.raises(ValueError):
        projects._receipt(folder, 'b' * 64, lambda: True, write=False)

@pytest.mark.skipif(os.name != 'nt', reason='native Windows receipt')
def test_new_project_receipt_refuses_a_hard_link_without_changing_target(tmp_path):
    from poolhouse.fleet.setup_projects import Projects

    folder = tmp_path / 'project'
    folder.mkdir()
    target = tmp_path / 'unrelated'
    target.write_text('untouched')
    os.link(target, folder / 'poolhouse-setup-receipt')
    with pytest.raises(ValueError):
        Projects(tmp_path, None)._receipt(folder, 'a' * 64, lambda: True, write=True)
    assert target.read_text() == 'untouched'

@pytest.mark.skipif(os.name != 'nt', reason='native Windows receipt')
def test_new_project_receipt_refuses_junction_without_touching_target(tmp_path):
    import subprocess

    from poolhouse.fleet.setup_projects import Projects

    folder = tmp_path / 'project'
    folder.mkdir()
    target = tmp_path / 'unrelated'
    target.mkdir()
    marker = folder / 'poolhouse-setup-receipt'
    made = subprocess.run(['cmd', '/c', 'mklink', '/J', str(marker), str(target)], capture_output=True, check=False)
    assert made.returncode == 0
    with pytest.raises(ValueError):
        Projects(tmp_path, None)._receipt(folder, 'a' * 64, lambda: True, write=True)
    assert list(target.iterdir()) == []

@pytest.mark.skipif(os.name != 'nt', reason='native Windows receipt')
def test_new_receipt_creation_requests_a_protected_acl(tmp_path, monkeypatch):
    import win32con
    import win32file
    import win32security

    from poolhouse.fleet.setup_projects import Projects

    original = win32file.CreateFile
    seen = []
    def checked(path, access, share, attributes, disposition, *rest):
        if disposition == win32con.CREATE_NEW:
            control, _ = attributes.SECURITY_DESCRIPTOR.GetSecurityDescriptorControl()
            seen.append(bool(control & win32security.SE_DACL_PROTECTED))
        return original(path, access, share, attributes, disposition, *rest)
    monkeypatch.setattr(win32file, 'CreateFile', checked)
    Projects(tmp_path, None)._receipt(tmp_path, 'a' * 64, lambda: True, write=True)
    assert seen == [True]
