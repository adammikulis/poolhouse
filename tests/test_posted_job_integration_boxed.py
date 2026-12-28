"""The checks of work another device posted run in a box: on the real Seatbelt fence, a run writes nothing outside its own folder and
takes nothing of the launcher's environment, and no hook runs while the candidate is merged. Its own module because a run of
`sandbox-exec` cannot sit under the real-state write denial (`tests/seatbelt-modules.txt`)."""

import shlex

import pytest
from jobboard_kit import accepted
from node_kit import node_binary, workspace_node  # noqa: F401
from sandbox_kit import seatbelt  # noqa: F401
from test_posted_job_integration import (  # noqa: F401  (the fixtures and the steps of the integration tests)
    PULL,
    board,
    integrate,
    posted_elsewhere,
    project,
)

from poolhouse.isolation import test_run
from poolhouse.workspace import integration_git as repo


@pytest.mark.redteam
@pytest.mark.parametrize('follow', [test_run.FOLLOW, 0.2], ids=['answered', 'waited_for'])
def test_checks_on_work_another_device_posted_run_boxed(board, project, monkeypatch, seatbelt, follow):  # noqa: F811
    board.board.review(board.task['id'], accepted())
    posted_elsewhere(monkeypatch)
    monkeypatch.setattr(test_run, 'FOLLOW', follow)   # short: each check outlasts its call and is asked for again by its id
    hooked = project['primary'].parent / 'hooked'
    hook = project['primary'] / '.git' / 'hooks' / 'post-merge'
    hook.write_text(f'#!/bin/sh\ntouch {shlex.quote(str(hooked))}\n')   # what a hook of the candidate's own tree would be
    hook.chmod(0o755)
    before = repo.git(project['primary'], 'rev-parse', 'HEAD')
    waiting = integrate(board)
    assert waiting['state'] == 'blocked' and PULL in waiting['reason'], waiting.get('reason') or waiting['state']
    assert not project['escaped'].exists(), 'the run wrote outside its box'
    assert not hooked.exists(), 'a hook ran on the candidate'
    assert not project['log'].exists(), 'the launcher environment reached the run'
    assert [check['passed'] for check in waiting['checks']] == [True, True, True], waiting['checks']
    assert repo.git(project['primary'], 'rev-parse', 'HEAD') == before
