"""Scope enforcement and prerequisite planning distinguish selectors from option values."""
import pytest
import testapp
import testjobs
import testoptions
import testreuse_run
import testscope
import testslots_runner


@pytest.fixture
def project(tmp_path):
    root = tmp_path / 'project'
    folder = root / 'tests'
    folder.mkdir(parents=True)
    (folder / 'test_hook.py').write_text('def test_hook(): pass\n')
    (folder / 'test_app.py').write_text('VALUE = ' + repr(testapp.ENV) + '\n')
    return root


@pytest.mark.parametrize('words', [
    ['--ignore', 'tests/test_hook.py'], ['--ignore=tests/test_hook.py'],
    ['-k', 'tests/test_hook.py'], ['--deselect', 'tests/test_hook.py::test_hook'],
    ['--deselect=tests/test_hook.py::test_hook']])
def test_option_values_never_authorize_an_agent_scope(project, words):
    assert testscope.named_files(words, project) == set()
    assert testscope.tier_refusal('all', words, project, {'POOLHOUSE_AGENT': 'fixture-agent'}) == testscope.REFUSAL
    planned = testscope.prerequisite_files(words, project)
    assert planned is None or 'tests/test_app.py' in planned
    assert testapp.needed(project, planned)


def test_app_node_with_ignored_hook_keeps_native_prerequisite(project):
    words = ['tests/test_app.py::test_native', '--ignore', 'tests/test_hook.py']
    assert testscope.named_files(words, project) == {str(project / 'tests' / 'test_app.py')}
    planned = testscope.prerequisite_files(words, project)
    assert planned == ['tests/test_app.py']
    assert testapp.needed(project, planned)


def test_hook_node_plans_its_file_without_enabling_partial_pass_reuse(project):
    words = ['tests/test_hook.py::test_hook']
    planned = testscope.prerequisite_files(words, project)
    assert planned == ['tests/test_hook.py']
    assert not testapp.needed(project, planned)
    assert testreuse_run.selectors(['python', '-m', 'pytest', *words], project) is None


def test_directory_and_default_collection_keep_native_prerequisite(project):
    assert testscope.prerequisite_files(['tests'], project) == ['tests/test_app.py', 'tests/test_hook.py']
    assert testapp.needed(project, testscope.prerequisite_files([], project))


def test_cached_selector_results_are_defensive_copies(project):
    words = ['tests/test_hook.py::test_hook']
    testoptions.explicit(words).clear()
    testoptions.positional(words).clear()
    assert testoptions.explicit(words) == words
    assert testoptions.positional(words) == words


def test_outside_root_is_not_reinterpreted_as_a_local_prerequisite(project, tmp_path):
    outside = tmp_path / 'test_outside.py'
    outside.write_text('def test_outside(): pass\n')
    with pytest.raises(ValueError):
        testscope.prerequisite_files([str(outside)], project)
    outside.unlink()


@pytest.mark.parametrize('flag', ['--background', '--no-reuse'])
def test_runner_flags_preserve_real_explicit_scope(project, flag):
    env = {'POOLHOUSE_AGENT': 'fixture-agent'}
    assert testscope.runner_refusal(['all', 'tests/test_hook.py', flag], project, env) == ''
    assert testscope.runner_refusal(['all', '--base', 'tests/test_hook.py', flag], project, env) == testscope.REFUSAL
    assert not testjobs.is_full(['all', 'tests/test_hook.py', flag], project)
    assert testjobs.is_full(['all', '--base', 'tests/test_hook.py', flag], project)


def test_job_submission_parses_runner_flags_before_scope(project, monkeypatch):
    jobs = testjobs.Jobs(project / 'jobs')
    monkeypatch.setenv('POOLHOUSE_AGENT', 'fixture-agent')

    class Reached(Exception):
        pass

    def reached():
        raise Reached

    monkeypatch.setattr(jobs, 'prune', reached)
    with pytest.raises(Reached):
        jobs.start(['all', 'tests/test_hook.py', '--background'], {'id': 'fixture-agent'}, project,
                   project / 'runner.py', {})
    with pytest.raises(testjobs.Refused, match='whole suite'):
        jobs.start(['all', '--base', 'tests/test_hook.py'], {'id': 'fixture-agent'}, project,
                   project / 'runner.py', {})
    assert jobs.ids() == []


def test_scope_parser_materializes_only_a_copy_of_worker_template(project, monkeypatch):
    command = ['python', '-m', 'pytest', '-n', '{workers}', 'tests/test_hook.py']
    captured = []
    monkeypatch.setattr(testslots_runner, 'ROOT', project)
    monkeypatch.setattr(testslots_runner.testwritedeny, 'passes', lambda *a: None)
    monkeypatch.setattr(testslots_runner, 'run_once', lambda argv, *a, **kw: captured.append(argv) or 0)
    assert testslots_runner.run_pytest(command, 2, env={'POOLHOUSE_AGENT': 'fixture-agent'}) == 0
    assert captured == [command] and command[4] == '{workers}'


def test_gate_prerequisites_union_every_pytest_lane(project):
    steps = [['python', 'scripts/check'],
             ['python', '-m', 'pytest', '-n', '{workers}', 'tests/test_hook.py::test_hook'],
             ['python', '-m', 'pytest', 'tests/test_app.py::test_native']]
    planned = testscope.command_prerequisites(steps, project, 2)
    assert planned == ['tests/test_app.py', 'tests/test_hook.py']
    assert testapp.needed(project, planned)
    assert steps[1][4] == '{workers}'
    default = testscope.command_prerequisites([['python', '-m', 'pytest']], project, 2)
    assert default is None or testapp.needed(project, default)
