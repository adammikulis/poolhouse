"""Prepare source-keyed native app test executables before pytest's timed cases."""
from __future__ import annotations

import contextlib
import hashlib
import json
import stat
import tempfile
from pathlib import Path

import testnode
import testprocess
import testswift

from poolhouse.files import write_json
from poolhouse.lock import held

ENV = 'DEV_TEST_APP_TESTS'


def needed(root, files, facts=None):
    if not files:
        return True
    import testreuse_key as keys
    closures = keys.Closures(root, facts)
    names = {*closures.closure(files)[0], *(c for f in files for c in keys.conftests(root, f))}
    closures.save()
    return any(ENV in keys.text_of(root / name) for name in names if name.startswith('tests/'))


def regular(path):
    try:
        return (not any(item.is_symlink() or item.is_junction() for item in (path, *path.parents))
                and stat.S_ISREG(path.lstat().st_mode) and path.lstat().st_nlink == 1)
    except FileNotFoundError:
        return False


def checksum(path):
    return testprocess.file_digest(path)


def run(argv, work, environment):
    done = testprocess.run(argv, cwd=work, env=environment, timeout=testnode.BUILD_TIMEOUT_S)
    if done.returncode:
        raise testnode.BuildError('The native app test build failed:\n' + done.stderr[-2000:])
    return done.stdout


def executable(output, target, staged):
    for line in output.splitlines():
        row = json.loads(line)
        spec = row.get('target', {})
        if (row.get('reason') == 'compiler-artifact' and spec.get('name') == 'poolhouse-app'
                and spec.get('kind') == ['bin'] and row.get('profile', {}).get('test') is True
                and row.get('package_id', '').rsplit('#', 1)[-1].startswith('poolhouse-app@')
                and row.get('manifest_path') == str(staged / 'src-tauri' / 'Cargo.toml')
                and spec.get('src_path') == str(staged / 'src-tauri' / 'src' / 'main.rs')):
            path = Path(row.get('executable') or '')
            if (path.is_absolute() and path.is_relative_to(target / 'debug') and '..' not in path.parts
                    and path.name.startswith('poolhouse_app-') and regular(path)):
                return path
    raise testnode.BuildError('Cargo did not produce the expected native app test executable')


def ensure(root, *, admit=contextlib.nullcontext, say=lambda text: None):
    build = testnode.shared_build(root / 'app', source_key_extra=testswift.identity(root / 'app'))
    key = hashlib.sha256((build.staged.parent.name + checksum(Path(__file__))).encode()).hexdigest()
    base = build.target.parent.parent / 'app-tests' / key
    binary, receipt = base / 'poolhouse-app-tests', base / 'receipt.json'
    testnode.seeded(base, say=say)
    if any(item.is_symlink() for item in (base, *base.parents)):
        raise testnode.BuildError('The native app test cache cannot contain directory links')
    base.mkdir(parents=True, exist_ok=True)
    with held(build.target / 'app-tests.lock', announce=say, note='preparing native app tests', check=testprocess.check_cancelled):
        if regular(binary) and regular(receipt):
            try:
                row = json.loads(receipt.read_text())
            except (ValueError, OSError):
                row = None
            if row == {'version': 1, 'key': key, 'sha256': checksum(binary)}:
                return binary
        say('test: preparing the native app test executable for ' + key[:20])
        with tempfile.TemporaryDirectory(prefix='poolhouse-app-build-') as work, admit() as admitted:
            temporary = Path(work)
            isolated = temporary / 'home'
            isolated.mkdir()
            environment = {name: value for name, value in testnode.account_environment().items()
                           if not name.startswith(('CARGO_', 'RUSTFLAGS', 'RUSTC_WRAPPER', 'RUSTC_WORKSPACE_WRAPPER'))}
            account = testnode.account()
            environment.update(HOME=str(isolated), TMPDIR=str(temporary), POOLHOUSE_HOME=str(temporary / 'state'),
                               RUSTUP_HOME=str(account / '.rustup'), CARGO_HOME=str(account / '.cargo'),
                               CARGO_TARGET_DIR=str(build.target), CARGO_BUILD_JOBS=str(getattr(admitted, 'workers', 1)))
            testnode.fetch(testnode.tool('cargo'), build.staged, environment)
            argv = [testnode.tool('cargo'), 'test', '--no-run', '--locked', '--offline',
                    '-p', 'poolhouse-app', '--bin', 'poolhouse-app', '--message-format=json']
            made = executable(run(argv, build.staged, environment), build.target, build.staged)
            testprocess.copy_file(made, binary, mode=0o700)
            write_json(receipt, {'version': 1, 'key': key, 'sha256': checksum(binary)})
    return binary
