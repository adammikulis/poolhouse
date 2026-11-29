import os

import pytest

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
