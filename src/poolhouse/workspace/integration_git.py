"""Bounded argv-only Git operations for reviewed development integration."""

import contextlib
import hashlib
import re
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Iterator
from functools import partial
from pathlib import Path

from poolhouse import runtime_git, testentry, trees, worktreerules
from poolhouse.errors import Denied
from poolhouse.isolation import test_run
from poolhouse.sentinel.redaction import redact

COMMIT = re.compile(r'[0-9a-f]{40}')
CHECK_S = 900.0
"""The longest one check of a candidate goes on."""


class GateFailed(Denied):
    def __init__(self, phase: str, checks: list[dict]):
        super().__init__(f'integration {phase} gate failed; candidate preserved for rework')
        self.checks = checks


def _run(root: Path, *arguments: str, timeout: float = 120, binary: bool = False, hooks: bool = True) -> subprocess.CompletedProcess:
    """Git on the person's repository: their configuration, credentials and hooks; a push says an agent makes it."""
    env = runtime_git.environment(account=True, protocols=runtime_git.TRANSPORTS)
    if arguments[0] == 'push':
        env['CLAUDECODE'] = '1'
    return runtime_git.run(root, *arguments, env=env, timeout=timeout, hooks=hooks, decode=None if binary else ("utf-8", "replace"))


def git(root: Path, *arguments: str, binary: bool = False, hooks: bool = True):
    result = _run(root, *arguments, binary=binary, hooks=hooks)
    if result.returncode:
        detail = result.stderr.decode(errors='replace') if binary else result.stderr
        raise RuntimeError(f'Git {arguments[0]} failed (exit {result.returncode}): {redact(detail)[-2000:]}')
    return result.stdout if binary else result.stdout.strip()


def clean(root: Path, *, allow_changes: bool = False) -> None:
    for marker in ('MERGE_HEAD', 'CHERRY_PICK_HEAD', 'REVERT_HEAD', 'rebase-merge', 'rebase-apply'):
        path = root / git(root, 'rev-parse', '--git-path', marker)
        if path.exists():
            raise Denied(f'{root} has an unfinished {marker} operation')
    if not allow_changes and git(root, 'status', '--porcelain'):
        raise Denied(f'{root} has uncommitted changes; commit or preserve them before integration')


def ancestor(root: Path, before: str, after: str) -> bool:
    result = _run(root, 'merge-base', '--is-ancestor', before, after, timeout=30)
    if result.returncode not in (0, 1):
        raise RuntimeError('Git could not establish the reviewed commit ancestry')
    return result.returncode == 0


def reviewed_files(root: Path, commit: str, artifacts: dict[str, str]) -> None:
    for name, digest in artifacts.items():
        path = Path(name)
        if path.anchor or '..' in path.parts or '\\' in name or '\x00' in name:
            raise Denied('integration artifacts must be tracked relative repository paths')
        entry = git(root, 'ls-tree', commit, '--', name)
        if not entry.startswith(('100644 blob ', '100755 blob ')):
            raise Denied(f'the reviewed artifact is not a tracked regular file: {name}')
        content = git(root, 'show', f'{commit}:{name}', binary=True)
        if hashlib.sha256(content).hexdigest() != digest:
            raise Denied(f'the reviewed artifact hash changed: {name}')


def native_patch(root: Path, commit: str, baseline: str, artifacts: dict[str, str]) -> None:
    if not {'.job.patch', '.job-report.md'} <= set(artifacts):
        raise Denied('native integration requires the reviewed full patch and committed task report')
    parents = git(root, 'rev-list', '--parents', '-n', '1', commit).split()
    if len(parents) != 2 or not ancestor(root, baseline, parents[1]):
        raise Denied('the native artifact commit must follow its assigned source baseline')
    metadata = set(git(root, 'diff', '--name-only', parents[1], commit).splitlines())
    if metadata != {'.job.patch', '.job-report.md'}:
        raise Denied('the final artifact commit changed source after recording the reviewed patch')
    patch = git(root, 'show', f'{commit}:.job.patch', binary=True)
    expected = git(root, 'diff', '--binary', '--full-index', baseline, parents[1], binary=True)
    if patch != expected:
        raise Denied('the committed native patch does not describe the exact reviewed source changes')


def repository(source: Path, *, require_clean: bool = True) -> tuple[Path, str, str]:
    checkout = worktreerules.checkouts(source)
    if not checkout or checkout[0] != source.resolve() or checkout[0] == checkout[1]:
        raise Denied('reviewed work must belong to a prepared isolated Git worktree')
    primary = checkout[1]
    branch = git(primary, 'branch', '--show-current')
    if not branch or branch == 'main':
        raise Denied('integration only targets the checked-out development branch, never main')
    git(primary, 'check-ref-format', '--branch', branch)
    if require_clean:
        clean(primary)
    return primary, branch, git(primary, 'rev-parse', 'HEAD')


def can_box() -> bool:
    """Whether a check run here can be held in a box: `isolation.test_run` fences its runs with macOS's Seatbelt."""
    return sys.platform == 'darwin'


def _unboxed(candidate: Path, arguments: list[str]) -> tuple[int, str]:
    result = subprocess.run(testentry.command(*arguments), cwd=candidate, env=testentry.environment(candidate), capture_output=True,
                            check=False, timeout=CHECK_S)
    return result.returncode, hashlib.sha256(result.stdout + result.stderr).hexdigest()


@contextlib.contextmanager
def _box(candidate: Path) -> Iterator[Callable[[list[str]], tuple[int, str]]]:
    """Checks of ``candidate``'s commit in a box (`isolation.test_run`), each on a copy of a clone of it: no run reads this account's
    credentials, writes outside its own folder, the checkouts included, or takes the launcher's environment."""
    env = runtime_git.environment(protocols='file')
    with tempfile.TemporaryDirectory(prefix='poolhouse-integration-') as made:
        stage = Path(made) / 'stage'
        runtime_git.git(None, 'clone', '-q', '--no-hardlinks', '--no-checkout', str(candidate), str(stage), env=env, timeout=600)
        runtime_git.git(stage, 'checkout', '-q', '--detach', git(candidate, 'rev-parse', 'HEAD'), env=env, timeout=600)
        runs = test_run.Runs(str(stage), python=sys.executable)

        def run(arguments: list[str]) -> tuple[int, str]:
            until = time.monotonic() + CHECK_S
            answer = runs([*test_run.OWN, *arguments])
            ident = runs.went[-1] if answer['exit'] == test_run.STILL else ''
            while answer['exit'] == test_run.STILL and (left := until - time.monotonic()) >= 1:
                answer = runs([*test_run.OWN, 'wait', ident, '--timeout', str(int(left))])
            if answer['exit'] == test_run.STILL:
                answer = runs([*test_run.OWN, 'cancel', ident])
            return answer['exit'], answer['digest']

        try:
            yield run
        finally:
            runs.stop()


def gates(candidate: Path, baseline: str, *, boxed: bool = False) -> list[dict]:
    """The candidate's three maintained checks. Those of work another device sent run only in a box (docs/agent-policy.md, section 3);
    where nothing here can box them none runs, and none is listed."""
    if boxed and not can_box():
        return []
    outcomes: list[dict] = []
    before = git(candidate, 'rev-parse', 'HEAD')
    with _box(candidate) if boxed else contextlib.nullcontext(partial(_unboxed, candidate)) as run:
        for arguments in (['quick', '--base', baseline], ['gate'],
                          ['all', 'tests/test_serve_no_bypass.py', '--redteam']):
            status, digest = run(arguments)
            outcomes.append({'command': testentry.command(*arguments), 'passed': status == 0, 'exit': status, 'output_hash': digest})
            if status:
                raise GateFailed(arguments[0], outcomes)
    clean(candidate)
    if git(candidate, 'rev-parse', 'HEAD') != before:
        raise Denied('the candidate commit changed during its gates')
    return outcomes


def has_origin(root: Path) -> bool:
    return 'origin' in git(root, 'remote').splitlines()


def remote_baseline(root: Path, branch: str, baseline: str) -> None:
    """Refuse a baseline behind or diverged from freshly fetched development."""
    if not has_origin(root):
        return
    git(root, 'fetch', 'origin', branch)
    remote = git(root, 'rev-parse', 'FETCH_HEAD')
    if not ancestor(root, remote, baseline):
        raise Denied('development moved remotely; reconcile the latest remote before integration')


def _gh(root: Path, *arguments: str) -> str:
    result = subprocess.run(['gh', *arguments], cwd=root, capture_output=True, text=True, check=False, timeout=60)
    if result.returncode:
        raise RuntimeError(f'gh {arguments[0]} failed (exit {result.returncode}): {redact(result.stderr)[-2000:]}')
    return result.stdout.strip()


def open_pull_request(root: Path, tip: str, head: str, base: str, body: str) -> tuple[str, str]:
    """Push ``tip`` to origin as the branch ``head`` and open its pull request into ``base``: the pull request's address and no
    reason, or, the branch pushed and none opened (an origin that is not GitHub, `gh` missing or signed out), none and why."""
    git(root, 'push', 'origin', f'{tip}:refs/heads/{head}')
    title = git(root, 'log', '-1', '--no-merges', '--format=%s', tip)
    try:
        return _gh(root, 'pr', 'create', '--base', base, '--head', head, '--title', title, '--body', body).splitlines()[-1], ''
    except (OSError, RuntimeError, subprocess.SubprocessError) as error:
        return '', str(error)


def published(root: Path, branch: str, commit: str) -> bool:
    """Whether origin's ``branch``, freshly fetched, contains ``commit``, the fetched tip left in FETCH_HEAD; with no origin, whether
    the checkout's own HEAD does, where whoever reviewed it landed it."""
    if not has_origin(root):
        return ancestor(root, commit, 'HEAD')
    git(root, 'fetch', 'origin', branch)
    return ancestor(root, commit, 'FETCH_HEAD')


def remove_merged(primary: Path, path: Path, branch: str, landed: str, *, lock_reason: str = '') -> None:
    """Remove a clean merged checkout and branch, preserving unique files and commits."""
    entries = git(primary, 'worktree', 'list', '--porcelain').splitlines()
    listed = any(line.startswith('worktree ') and Path(line[9:]).resolve() == path.resolve()
                 for line in entries)
    if listed:
        try:
            head = trees.removal_content(path)
        except trees.Refused as error:
            raise Denied(str(error)) from error
        if not ancestor(primary, head, landed):
            raise Denied(f'{path} still has commits outside the landed development tree')
        locked = path / git(path, 'rev-parse', '--git-path', 'locked')
        if locked.exists():
            if not lock_reason or locked.read_text().strip() != lock_reason:
                raise Denied(f'{path} has a worktree lock owned by another operation')
            git(primary, 'worktree', 'unlock', str(path))
        try:
            current = trees.removal_content(path)
        except trees.Refused as error:
            raise Denied(str(error)) from error
        if current != head:
            raise Denied(f'{path} changed HEAD before cleanup')
        git(primary, 'worktree', 'remove', str(path))
    elif path.exists():
        raise Denied(f'{path} exists without its registered task worktree; preserve it before completion')
    refs = git(primary, 'for-each-ref', '--format=%(refname)', f'refs/heads/{branch}').splitlines()
    if f'refs/heads/{branch}' in refs:
        tip = git(primary, 'rev-parse', f'refs/heads/{branch}')
        if not ancestor(primary, tip, landed):
            raise Denied(f'{branch} still has unique commits')
        git(primary, 'branch', '-d', branch)
    if path.exists() or any(line.startswith('worktree ') and Path(line[9:]).resolve() == path.resolve()
                           for line in git(primary, 'worktree', 'list', '--porcelain').splitlines()):
        raise Denied(f'{path} remains after task cleanup')
