"""Fixed publication origins and private Git credential transport."""

import base64
import io
import subprocess
import sys
import time
import types

import pytest

from poolhouse import httpguard, procscan
from poolhouse.http import Server
from poolhouse.net import github_release as net
from poolhouse.workspace import github_release as holder


@pytest.mark.parametrize('path', [
    'https://host.invalid/repos/demo/project/releases', '//host.invalid/a',
    '/repos/demo/project/../../secrets', '/repos/demo/project/actions/workflows',
    '/repos/demo/project/releases?token=secret', '/repos/demo/project/releases\r\nHost: hostile',
])
def test_invalid_api_paths_never_connect(path, monkeypatch):
    monkeypatch.setattr(httpguard, 'fetch', lambda *a, **k: pytest.fail('unexpected connection'))
    with pytest.raises(net.Failed):
        net.request('POST', path, bearer='fixture-secret')


def test_redirect_is_returned_without_following_and_refused(monkeypatch):
    calls = []

    def fetch(url, **kwargs):
        calls.append((url, kwargs))
        assert kwargs['limits'].follow_redirects is False
        with pytest.raises(net.Failed):
            kwargs['limits'].vet('https://host.invalid/escape')
        return httpguard.Fetched(url, 302, {'location': 'https://host.invalid/escape'}, b'', ())

    monkeypatch.setattr(httpguard, 'fetch', fetch)
    with pytest.raises(net.Failed, match='302'):
        net.request('GET', '/repos/demo/project/releases', bearer='fixture-secret')
    assert len(calls) == 1
    assert calls[0][0] == 'https://api.github.com/repos/demo/project/releases'


def test_fixed_upload_origin_and_pinned_body(monkeypatch):
    calls = []

    def fetch(url, **kwargs):
        calls.append((url, kwargs))
        return httpguard.Fetched(url, 201, {}, b'{"id":7}', ())

    monkeypatch.setattr(httpguard, 'fetch', fetch)
    assert net.upload('demo/project', 7, ('artifact.whl', b'wheel'), 'fixture-secret') == {'id': 7}
    url, options = calls[0]
    assert url == 'https://uploads.github.com/repos/demo/project/releases/7/assets?name=artifact.whl'
    assert options['data'] == b'wheel'
    assert options['headers']['Authorization'] == 'Bearer fixture-secret'
    assert options['limits'].context is None
    assert options['limits'].follow_redirects is False


def test_child_credentials_are_absent_from_arguments_parent_and_errors(tmp_path, monkeypatch, capsys):
    original = holder.environment(tmp_path)
    captured = []

    def start(argv, **kwargs):
        captured.append((argv, kwargs))
        return Run(1)

    monkeypatch.setattr(net.owned_process, 'start', start)
    monkeypatch.setattr(net, '_exchange', lambda run: run.returncode)
    plan = net.GitPush('demo/project', '0.3dev', 'a' * 40, 'fixture-secret')
    assert 'fixture-secret' not in repr(plan)
    with pytest.raises(net.Failed, match='development push failed') as error:
        net.push(plan, tmp_path, original)
    assert 'fixture-secret' not in str(error.value)
    argv, kwargs = captured[0]
    assert argv[-1] == 'a' * 40 + ':refs/heads/0.3dev'
    assert '--force' not in argv and '--tags' not in argv
    assert 'fixture-secret' not in repr(argv)
    assert 'GIT_CONFIG_COUNT' not in original
    config = {kwargs['env'][f'GIT_CONFIG_KEY_{i}']: kwargs['env'][f'GIT_CONFIG_VALUE_{i}']
              for i in range(int(kwargs['env']['GIT_CONFIG_COUNT']))}
    secret = base64.b64encode(b'x-access-token:fixture-secret').decode()
    assert config['http.https://github.com/.extraHeader'] == f'Authorization: Basic {secret}'
    assert config['credential.helper'] == ''
    assert config['http.followRedirects'] == 'false'
    assert config['http.proxy'] == ''
    assert not list((tmp_path / 'no-transport-hooks').iterdir())
    assert 'fixture-secret' not in repr(list(tmp_path.rglob('*')))
    assert capsys.readouterr() == ('', '')


@pytest.mark.parametrize('repo,branch', [('demo/project', 'main'), ('demo/project', 'master'),
                                        ('demo/project', 'x:refs/tags/unsafe'), ('https://host.invalid/a', '0.3dev')])
def test_push_rejects_alternate_targets_before_spawn(tmp_path, monkeypatch, repo, branch):
    monkeypatch.setattr(net.owned_process, 'start', lambda *a, **k: pytest.fail('unexpected spawn'))
    with pytest.raises(net.Failed):
        net.push(net.GitPush(repo, branch, 'a' * 40, 'fixture-secret'), tmp_path, {})


def test_environment_discards_ambient_credential_and_execution_settings(tmp_path, monkeypatch):
    for name in ('GH_TOKEN', 'GITHUB_TOKEN', 'GIT_TRACE', 'GIT_CURL_VERBOSE', 'GIT_CONFIG_COUNT',
                 'GIT_CONFIG_VALUE_0', 'GIT_ASKPASS', 'HTTPS_PROXY', 'GIT_SSH_COMMAND', 'GIT_DIR'):
        monkeypatch.setenv(name, 'hostile-ambient')
    env = holder.environment(tmp_path)
    assert 'hostile-ambient' not in repr(env)
    assert env['GIT_CONFIG_GLOBAL'] == '/dev/null'
    assert env['GIT_CONFIG_NOSYSTEM'] == '1'
    assert env['GIT_ALLOW_PROTOCOL'] == 'https'
    assert env['GIT_TERMINAL_PROMPT'] == '0'


def test_network_errors_never_echo_bearer(monkeypatch):
    def fail(*args, **kwargs):
        raise ValueError('invalid header Bearer fixture-secret')

    monkeypatch.setattr(httpguard, 'fetch', fail)
    with pytest.raises(net.Failed, match='transport failed') as error:
        net.request('GET', '/repos/demo/project/releases', bearer='fixture-secret')
    assert 'fixture-secret' not in str(error.value)


class Run:
    """Stands in for `owned_process.Run` where only what `push` does with the run is under test: it keeps no process."""

    def __init__(self, code=0, *, cancel=None):
        self.returncode = code
        self.pid = 12345
        self.process = types.SimpleNamespace(stdout=io.BytesIO(), stderr=io.BytesIO())
        self.cancelled = 0
        self._cancel = cancel

    def poll(self):
        return self.returncode

    def cancel(self):
        self.cancelled += 1
        if self._cancel is not None:
            self._cancel()


def _start_real(monkeypatch, program='import time; time.sleep(60)'):
    """Have `push` start a real child in an owned group of its own where it would start git; the run that was started."""
    started = []
    original = net.owned_process.start

    def start(argv, **kwargs):
        run = original([sys.executable, '-c', program], **kwargs)
        started.append(run)
        return run

    monkeypatch.setattr(net.owned_process, 'start', start)
    return started


@pytest.mark.parametrize('failure', [subprocess.TimeoutExpired('git', 180), KeyboardInterrupt()])
def test_timeout_and_cancel_end_the_owned_group_collect_the_child_and_close_pipes(tmp_path, monkeypatch, failure):
    started = _start_real(monkeypatch)

    def exchange(run):
        raise failure

    monkeypatch.setattr(net, '_exchange', exchange)
    with pytest.raises((net.Failed, KeyboardInterrupt)):
        net.push(net.GitPush('demo/project', '0.3dev', 'a' * 40, 'fixture-secret'), tmp_path,
                 holder.environment(tmp_path))
    [run] = started
    assert run.process.returncode is not None, 'the leader is collected'
    assert not procscan.in_group(run.pid), 'nothing of its group is left'
    assert run.process.stdout.closed and run.process.stderr.closed


def test_a_child_that_has_ended_is_still_collected_and_its_pipes_closed():
    run = net.owned_process.start([sys.executable, '-c', 'pass'], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    deadline = time.monotonic() + 20
    while run.poll() is None and time.monotonic() < deadline:
        time.sleep(0.02)
    net._reap(run)
    assert run.process.returncode == 0
    assert run.process.stdout.closed and run.process.stderr.closed


def test_start_failure_has_constant_error(tmp_path, monkeypatch):
    def fail(*a, **k):
        raise OSError('fixture-secret')

    monkeypatch.setattr(net.owned_process, 'start', fail)
    with pytest.raises(net.Failed, match='transport failed') as error:
        net.push(net.GitPush('demo/project', '0.3dev', 'a' * 40, 'fixture-secret'), tmp_path, {})
    assert 'fixture-secret' not in str(error.value)


def test_failed_reap_is_explicit_and_closes_pipes(tmp_path, monkeypatch):
    run = Run(None, cancel=lambda: (_ for _ in ()).throw(PermissionError('denied')))
    monkeypatch.setattr(net.owned_process, 'start', lambda *a, **k: run)
    monkeypatch.setattr(net, '_exchange', lambda child: (_ for _ in ()).throw(KeyboardInterrupt()))
    with pytest.raises(KeyboardInterrupt) as error:
        net.push(net.GitPush('demo/project', '0.3dev', 'a' * 40, 'fixture-secret'), tmp_path, {})
    assert 'the owned Git transport cleanup is unconfirmed' in error.value.__notes__
    assert run.cancelled == 1
    assert run.process.stdout.closed and run.process.stderr.closed


def _git_fixture(tmp_path):
    source = tmp_path / 'source'
    source.mkdir()
    clean = holder.environment(source)

    def git(*args, cwd=source):
        return subprocess.run(['git', *args], cwd=cwd, env=clean, capture_output=True, check=True).stdout.strip()

    git('init', '--quiet', '--initial-branch=0.3dev')
    (source / 'value.txt').write_text('fixed artifact\n')
    git('add', 'value.txt')
    git('-c', 'user.name=Codex', '-c', 'user.email=codex@agents.invalid', 'commit', '-qm', 'chore: fixture')
    commit = git('rev-parse', 'HEAD').decode()
    remote_root = tmp_path / 'remote'
    remote_root.mkdir()
    git('init', '--quiet', '--bare', str(remote_root / 'repository.git'))
    git('--git-dir=' + str(remote_root / 'repository.git'), 'config', 'http.receivepack', 'true')
    return source, clean, commit, remote_root, git


def test_actual_git_smart_https_uses_child_token_and_verified_ca(tmp_path, monkeypatch):
    import http.server
    import ssl
    import threading
    import urllib.parse

    from tests.test_http_trust import _self_signed

    source, clean, commit, remote_root, git = _git_fixture(tmp_path)
    expected = 'Basic ' + base64.b64encode(b'x-access-token:fixture-secret').decode()
    seen = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def answer(self):
            address = urllib.parse.urlsplit(self.path)
            seen.append(self.headers.get('Authorization'))
            if self.headers.get('Authorization') != expected or not address.path.startswith('/repository.git/'):
                self.send_error(403)
                return
            size = int(self.headers.get('Content-Length', '0'))
            assert 0 <= size <= 1 << 20
            env = holder.environment(remote_root)
            env.update(GIT_PROJECT_ROOT=str(remote_root), GIT_HTTP_EXPORT_ALL='1',
                       PATH_INFO=address.path, QUERY_STRING=address.query, REQUEST_METHOD=self.command,
                       CONTENT_TYPE=self.headers.get('Content-Type', ''), CONTENT_LENGTH=str(size),
                       REMOTE_USER='fixture')
            response = subprocess.run(['git', 'http-backend'], env=env, input=self.rfile.read(size),
                                      capture_output=True, check=True).stdout
            headers, body = response.split(b'\r\n\r\n', 1)
            self.send_response(200)
            for line in headers.decode().splitlines():
                name, value = line.split(':', 1)
                if name.lower() != 'status':
                    self.send_header(name, value.strip())
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        do_GET = answer
        do_POST = answer

    cert, key = _self_signed(tmp_path)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)
    server = Server(('127.0.0.1', 0), Handler)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    original = net.owned_process.start

    def fixed_fixture_transport(argv, **kwargs):
        assert argv[-2] == 'https://github.com/demo/project.git'
        assert argv[-1] == commit + ':refs/heads/0.3dev'
        env = dict(kwargs['env'])
        count = int(env['GIT_CONFIG_COUNT'])
        for index in range(count):
            if env[f'GIT_CONFIG_KEY_{index}'] == 'http.https://github.com/.extraHeader':
                env[f'GIT_CONFIG_KEY_{index}'] = f'http.https://127.0.0.1:{server.server_port}/.extraHeader'
        env['GIT_CONFIG_KEY_' + str(count)] = 'http.sslCAInfo'
        env['GIT_CONFIG_VALUE_' + str(count)] = cert
        env['GIT_CONFIG_COUNT'] = str(count + 1)
        kwargs['env'] = env
        address = f'https://127.0.0.1:{server.server_port}/repository.git'
        return original([*argv[:-2], address, argv[-1]], **kwargs)

    monkeypatch.setattr(net.owned_process, 'start', fixed_fixture_transport)
    try:
        net.push(net.GitPush('demo/project', '0.3dev', commit, 'fixture-secret'), source, clean)
        assert seen and all(value == expected for value in seen)
        actual = git('--git-dir=' + str(remote_root / 'repository.git'), 'rev-parse', 'refs/heads/0.3dev')
        assert actual.decode() == commit
    finally:
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()
    assert not thread.is_alive()


def _gone(helper, seconds=10):
    """Whether the process ``helper`` ends (a kill is delivered, and the process leaves, a moment after it is sent)."""
    import psutil

    try:
        helper.wait(timeout=seconds)
    except psutil.TimeoutExpired:
        return False
    except psutil.NoSuchProcess:
        pass
    return not helper.is_running() or helper.status() == psutil.STATUS_ZOMBIE


def test_exited_leader_retains_group_custody_until_lingering_helper_is_killed(tmp_path):
    import os

    import psutil

    record = tmp_path / 'helper.pid'
    program = ('import subprocess,sys; from pathlib import Path; '
               'child=subprocess.Popen([sys.executable,"-c","import time; time.sleep(60)"]); '
               'Path(sys.argv[1]).write_text(str(child.pid))')
    run = net.owned_process.start([sys.executable, '-c', program, str(record)], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    cleaned = False
    try:
        with pytest.raises(subprocess.TimeoutExpired):
            net._exchange(run, timeout=0.5)
        helper = psutil.Process(int(record.read_text()))
        assert helper.is_running()
        net._reap(run)
        cleaned = True
        assert run.process.returncode == 0
        assert _gone(helper), 'the lingering helper of the group is killed'
        with pytest.raises(ChildProcessError):
            os.waitid(os.P_PID, run.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
    finally:
        if not cleaned:
            net._reap(run)


def test_output_cap_ends_the_owned_child_without_collecting_it_early():
    run = net.owned_process.start([sys.executable, '-c', 'import os,time; os.write(1,b"x"*(2<<20)); time.sleep(60)'],
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        with pytest.raises(net.Failed, match='output exceeded'):
            net._exchange(run, timeout=5)
        assert run.process.returncode is None
    finally:
        net._reap(run)
    assert run.process.returncode is not None


def test_term_resistant_helper_is_killed_before_owned_leader_is_reaped():
    helper = 'import os,signal,time; signal.signal(signal.SIGTERM,signal.SIG_IGN); os.write(1,b"ready"); time.sleep(60)'
    program = 'import subprocess,sys; subprocess.Popen([sys.executable,"-c",sys.argv[1]])'
    run = net.owned_process.start([sys.executable, '-c', program, helper], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        assert run.process.stdout.read(5) == b'ready'
        with pytest.raises(subprocess.TimeoutExpired):
            net._exchange(run, timeout=0.5)
        assert procscan.in_group(run.pid), 'the helper outlives its leader'
    finally:
        net._reap(run)
    assert not procscan.in_group(run.pid)
    assert run.process.returncode == 0


@pytest.mark.parametrize('bearer', ['', ' fixture-token '])
@pytest.mark.parametrize('status', [200, 401])
def test_api_authorization_headers_do_not_send_empty_bearers(monkeypatch, bearer, status):
    calls = []

    def fetch(url, **options):
        headers = options['headers']
        assert headers.get('Authorization') != 'Bearer '
        if bearer == '':
            assert 'Authorization' not in headers
        else:
            assert headers['Authorization'] == f'Bearer {bearer}'
        calls.append(url)
        return httpguard.Fetched(url, status, {}, b'{"id":7}', ())

    monkeypatch.setattr(httpguard, 'fetch', fetch)
    if status == 401:
        with pytest.raises(net.Failed, match='401'):
            net.request("GET", "/repos/demo/project/releases", bearer=bearer)
    else:
        assert net.request("GET", "/repos/demo/project/releases", bearer=bearer) == {'id': 7}
    assert len(calls) == 1
