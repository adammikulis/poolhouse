"""Native app compilation happens before cases and reuses only verified source-keyed artifacts."""
import json
import os
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest
import testapp


def artifact(build, path, **changes):
    source = build.staged / 'src-tauri'
    row = {'reason': 'compiler-artifact', 'target': {'name': 'poolhouse-app', 'kind': ['bin'],
           'src_path': str(source / 'src' / 'main.rs')}, 'manifest_path': str(source / 'Cargo.toml'),
           'package_id': 'path+file:///app#poolhouse-app@0.3.0', 'profile': {'test': True}, 'executable': str(path)}
    return {**row, **changes}


@pytest.fixture
def preparation(tmp_path, monkeypatch):
    cache = tmp_path / 'cache'
    target = cache / 'targets' / 'compiler'
    staged = cache / 'workspaces' / 'source-a' / 'app'
    staged.mkdir(parents=True)
    target.mkdir(parents=True)
    build = SimpleNamespace(staged=staged, target=target)
    monkeypatch.setattr(testapp.testnode, 'shared_build', lambda root, **_kwargs: build)
    monkeypatch.setattr(testapp.testnode, 'account', lambda: tmp_path / 'toolchain')
    monkeypatch.setattr(testapp.testnode, 'tool', lambda name: name)
    calls, fetched = [], []
    monkeypatch.setattr(testapp.testnode, 'fetch', lambda cargo, work, env: fetched.append((work, env['CARGO_HOME'])))
    def compile(argv, work, env):
        assert fetched[-1] == (work, env['CARGO_HOME']), 'what the offline build needs is fetched first'
        assert '--no-run' in argv and '--offline' in argv and '--locked' in argv
        assert env['HOME'] != str(tmp_path / 'toolchain')
        made = target / 'debug' / 'deps' / 'poolhouse_app-fixed'
        made.parent.mkdir(parents=True, exist_ok=True)
        made.write_bytes(b'compiled actual source ' + work.parent.name.encode())
        calls.append(argv)
        return json.dumps(artifact(build, made))
    monkeypatch.setattr(testapp, 'run', compile)
    return tmp_path, build, calls


def test_selector_only_prepares_cases_that_use_the_app(tmp_path):
    tests = tmp_path / 'tests'
    tests.mkdir()
    (tests / 'test_plain.py').write_text('def test_plain(): pass\n')
    (tests / 'test_app.py').write_text('VALUE = ' + repr(testapp.ENV) + '\n')
    assert not testapp.needed(tmp_path, ['tests/test_plain.py'])
    assert testapp.needed(tmp_path, ['tests/test_app.py'])
    assert testapp.needed(tmp_path, [])


def test_prepared_artifact_reuses_exact_sources_and_tamper_rebuilds(preparation):
    root, build, calls = preparation
    first = testapp.ensure(root)
    assert testapp.ensure(root) == first and len(calls) == 1
    first.write_bytes(b'tampered')
    assert testapp.ensure(root) == first and len(calls) == 2
    first.with_name('receipt.json').write_text('{"version":1,"path":"/untrusted"}')
    assert testapp.ensure(root) == first and len(calls) == 3
    build.staged = build.staged.parent.parent / 'source-b' / 'app'
    build.staged.mkdir(parents=True)
    second = testapp.ensure(root)
    assert second != first and len(calls) == 4
    assert first.read_bytes() != second.read_bytes()


def test_concurrent_preparation_attaches_to_one_build(preparation):
    root, _, calls = preparation
    admissions = []
    @contextmanager
    def admit():
        admissions.append(True)
        yield
    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(lambda _: testapp.ensure(root, admit=admit), range(2)))
    assert results[0] == results[1] and len(calls) == 1 and admissions == [True]


def test_cache_parent_links_are_never_followed(preparation):
    root, build, calls = preparation
    cache = build.target.parent.parent
    outside = root / 'outside'
    outside.mkdir()
    (cache / 'app-tests').symlink_to(outside, target_is_directory=True)
    with pytest.raises(testapp.testnode.BuildError, match='directory links'):
        testapp.ensure(root)
    assert not calls and list(outside.iterdir()) == []


def test_unexpected_compiler_artifacts_are_not_executable(preparation):
    root, build, _ = preparation
    for target in ['other-app', 'poolhouse-app']:
        output = json.dumps(artifact(build, root / 'outside', target={'name': target, 'kind': ['bin']},
                                     package_id='path+file:///app#other@1'))
        with pytest.raises(testapp.testnode.BuildError):
            testapp.executable(output, build.target, build.staged)


def test_cargo_reported_test_executable_in_its_owned_build_directory(preparation):
    _, build, _ = preparation
    made = build.target / 'debug/build/poolhouse-app/6276f00c5d36babd/out/poolhouse_app-6276f00c5d36babd'
    made.parent.mkdir(parents=True)
    made.write_bytes(b'test artifact')
    output = json.dumps(artifact(build, made))
    assert testapp.executable(output, build.target, build.staged) == made


def test_cargo_artifact_directory_junction_is_not_accepted(preparation, monkeypatch):
    _, build, _ = preparation
    parent = build.target / 'debug' / 'artifacts'
    parent.mkdir(parents=True)
    made = parent / 'poolhouse_app-candidate'
    made.write_bytes(b'test artifact')
    monkeypatch.setattr(Path, 'is_junction', lambda self: self == parent)
    output = json.dumps(artifact(build, made))
    with pytest.raises(testapp.testnode.BuildError):
        testapp.executable(output, build.target, build.staged)


def test_cargo_artifact_symlinked_ancestor_is_not_accepted(preparation):
    root, build, _ = preparation
    parent = build.target / 'debug' / 'artifacts'
    parent.mkdir(parents=True)
    outside = root / 'outside'
    outside.mkdir()
    (outside / 'poolhouse_app-candidate').write_bytes(b'outside')
    (parent / 'redirect').symlink_to(outside, target_is_directory=True)
    output = json.dumps(artifact(build, parent / 'redirect' / 'poolhouse_app-candidate'))
    with pytest.raises(testapp.testnode.BuildError):
        testapp.executable(output, build.target, build.staged)


@pytest.mark.parametrize('field', ['manifest_path', 'src_path'])
def test_cargo_artifact_must_belong_to_the_staged_workspace(preparation, field):
    root, build, _ = preparation
    made = build.target / 'debug' / 'deps' / 'poolhouse_app-candidate'
    made.parent.mkdir(parents=True)
    made.write_bytes(b'test artifact')
    record = artifact(build, made)
    if field == 'manifest_path':
        record['manifest_path'] = str(root / 'other/Cargo.toml')
    else:
        record['target']['src_path'] = str(root / 'other/src/main.rs')
    output = json.dumps(record)
    with pytest.raises(testapp.testnode.BuildError):
        testapp.executable(output, build.target, build.staged)


@pytest.mark.parametrize('changed', [
    {'target': {'name': 'other-app', 'kind': ['bin']}},
    {'target': {'name': 'poolhouse-app', 'kind': ['lib']}},
    {'package_id': 'path+file:///app#other@0.3.0'},
    {'profile': {'test': False}},
])
def test_cargo_artifact_metadata_must_match_the_requested_test(preparation, changed):
    _, build, _ = preparation
    made = build.target / 'debug' / 'artifacts' / 'poolhouse_app-candidate'
    made.parent.mkdir(parents=True)
    made.write_bytes(b'test artifact')
    record = artifact(build, made)
    if 'target' in changed:
        changed = {'target': {**record['target'], **changed['target']}}
    with pytest.raises(testapp.testnode.BuildError):
        testapp.executable(json.dumps({**record, **changed}), build.target, build.staged)


@pytest.mark.parametrize('kind', ['outside', 'traversal', 'symlink', 'hardlink'])
def test_cargo_reported_artifact_cannot_escape_or_alias_the_owned_target(preparation, kind):
    root, build, _ = preparation
    parent = build.target / 'debug' / 'artifacts'
    parent.mkdir(parents=True)
    outside = root / 'poolhouse_app-outside'
    outside.write_bytes(b'outside')
    if kind == 'outside':
        named = outside
    elif kind == 'traversal':
        named = parent / '..' / '..' / '..' / '..' / '..' / outside.name
    else:
        named = parent / 'poolhouse_app-alias'
        if kind == 'symlink':
            named.symlink_to(outside)
        else:
            os.link(outside, named)
    output = json.dumps(artifact(build, named))
    with pytest.raises(testapp.testnode.BuildError):
        testapp.executable(output, build.target, build.staged)


def test_cancelled_compilation_terminates_owned_process_group(monkeypatch):
    calls = []
    process = SimpleNamespace(poll=lambda: None, cancel=lambda: calls.append('cancel'))

    def check():
        calls.append('check')
        if len(calls) == 2:
            raise KeyboardInterrupt

    monkeypatch.setattr(testapp.testprocess.owned_process, 'start', lambda *args, **kwargs: process)
    token = testapp.testprocess.testslots.CHECK_CANCELLED.set(check)
    try:
        with pytest.raises(KeyboardInterrupt):
            testapp.run(['cargo'], '.', {})
    finally:
        testapp.testprocess.testslots.CHECK_CANCELLED.reset(token)
    assert calls == ['check', 'check', 'cancel']


def test_changed_swift_sdk_identity_rebuilds_app_without_changing_dependency_target(preparation, monkeypatch):
    root, build, calls = preparation
    target = build.target
    metadata = ['swift-sdk-a']
    monkeypatch.setattr(testapp.testswift, 'identity', lambda _app: metadata[0])
    def staged(_app, *, source_key_extra):
        build.staged = target.parent.parent / 'workspaces' / source_key_extra / 'app'
        build.staged.mkdir(parents=True, exist_ok=True)
        return build
    monkeypatch.setattr(testapp.testnode, 'shared_build', staged)
    first = testapp.ensure(root)
    assert testapp.ensure(root) == first and len(calls) == 1
    metadata[0] = 'swift-sdk-b'
    second = testapp.ensure(root)
    assert second != first and len(calls) == 2 and build.target == target
