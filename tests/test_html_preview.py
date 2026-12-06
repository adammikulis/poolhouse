"""Preview data is confined to the chosen workspace, and reflects live edits."""
import base64
import os

import pytest

from poolhouse.fleet.html_preview import snapshot


def test_snapshot_serves_live_html_and_assets_but_not_private_files(tmp_path):
    public = tmp_path / 'public'
    public.mkdir()
    (public / 'index.html').write_text('<script src="game.js"></script>', encoding='utf-8')
    (public / 'game.js').write_text('before', encoding='utf-8')
    (public / '.env').write_text('secret', encoding='utf-8')
    (public / 'credentials.json').write_text('secret', encoding='utf-8')
    (public / 'unreferenced.js').write_text('secret', encoding='utf-8')
    hidden = public / '.private'
    hidden.mkdir()
    (hidden / 'secret.js').write_text('secret', encoding='utf-8')
    first = snapshot(tmp_path)
    assert [asset['path'] for asset in first['assets']] == ['game.js']
    assert base64.b64decode(first['assets'][0]['data']) == b'before'
    (public / 'game.js').write_text('after', encoding='utf-8')
    second = snapshot(tmp_path)
    assert second['revision'] != first['revision']
    assert base64.b64decode(second['assets'][0]['data']) == b'after'


def test_missing_index_waits_without_scanning_project(tmp_path):
    assert snapshot(tmp_path)['error'] == 'Waiting for public/index.html'


def test_symlink_outside_workspace_never_returns_its_bytes(tmp_path):
    root = tmp_path / 'project'
    root.mkdir()
    public = root / 'public'
    public.mkdir()
    (public / 'index.html').write_text('<script src="public.js"></script>', encoding='utf-8')
    secret = tmp_path / 'secret.js'
    secret.write_text('private bytes', encoding='utf-8')
    try:
        (public / 'public.js').symlink_to(secret)
    except OSError:
        pytest.skip('this account cannot create symlinks')
    assert snapshot(root)['assets'] == []


def test_stylesheet_references_its_own_relative_assets(tmp_path):
    public = tmp_path / 'public'
    public.mkdir()
    (public / 'css').mkdir()
    (public / 'img').mkdir()
    (public / 'index.html').write_text('<link rel="stylesheet" href="css/app.css">', encoding='utf-8')
    (public / 'css' / 'app.css').write_text('body{background:url(../img/bg.png)}', encoding='utf-8')
    (public / 'img' / 'bg.png').write_bytes(b'PNG')
    assert {a['path'] for a in snapshot(tmp_path)['assets']} == {'css/app.css', 'img/bg.png'}


@pytest.mark.skipif(os.name != 'nt', reason='native Windows junctions')
def test_referenced_junction_never_reads_outside_workspace(tmp_path):
    import subprocess
    root = tmp_path / 'project'
    root.mkdir()
    public = root / 'public'
    public.mkdir()
    outside = tmp_path / 'outside'
    outside.mkdir()
    (outside / 'public.js').write_text('private bytes', encoding='utf-8')
    (outside / 'index.html').write_text('private page', encoding='utf-8')
    (public / 'index.html').write_text('<script src="assets/public.js"></script>', encoding='utf-8')
    made = subprocess.run(['cmd', '/c', 'mklink', '/J', str(public / 'assets'), str(outside)], capture_output=True)
    assert made.returncode == 0, made.stderr
    try:
        result = snapshot(root)
        assert result['assets'] == []
        assert 'assets' not in result['folders']
    finally:
        (public / 'assets').rmdir()


@pytest.mark.skipif(os.name != 'nt', reason='native Windows directory handle')
def test_workspace_cannot_be_replaced_during_snapshot(tmp_path, monkeypatch):
    from poolhouse.fleet import html_preview
    root = tmp_path / 'project'
    root.mkdir()
    public = root / 'public'
    public.mkdir()
    (public / 'index.html').write_text('hello', encoding='utf-8')
    read = html_preview._read
    def attempt(path, name, pinned=None, output='', metadata_only=False):
        with pytest.raises(OSError):
            root.rename(tmp_path / 'moved')
        return read(path, name, pinned, output, metadata_only)
    monkeypatch.setattr(html_preview, '_read', attempt)
    assert html_preview.snapshot(root)['html'] == 'hello'


def test_a_replaced_workspace_is_refused_before_reading(tmp_path):
    root = tmp_path / 'project'
    root.mkdir()
    public = root / 'public'
    public.mkdir()
    (public / 'index.html').write_text('first', encoding='utf-8')
    stamp = root.stat()
    root.rename(tmp_path / 'old')
    root.mkdir()
    public = root / 'public'
    public.mkdir()
    (public / 'index.html').write_text('replacement', encoding='utf-8')
    with pytest.raises(ValueError, match='workspace changed'):
        snapshot(root, (stamp.st_dev, stamp.st_ino))


def test_hardlinked_external_asset_is_not_returned(tmp_path):
    root = tmp_path / 'project'
    root.mkdir()
    public = root / 'public'
    public.mkdir()
    (public / 'index.html').write_text('<script src="asset.js"></script>', encoding='utf-8')
    outside = tmp_path / 'other.js'
    outside.write_text('not public', encoding='utf-8')
    os.link(outside, public / 'asset.js')
    assert snapshot(root)['assets'] == []


def test_snapshot_includes_static_local_fetch_and_blocks_hidden_files(tmp_path):
    from poolhouse.fleet.html_preview import snapshot

    (tmp_path / 'public').mkdir()
    (tmp_path / 'public/index.html').write_text('<script src="game.js"></script>', encoding='utf-8')
    (tmp_path / 'public/game.js').write_text('fetch("level.json"); fetch(".env.json");', encoding='utf-8')
    (tmp_path / 'public/level.json').write_text('{"level": 7}', encoding='utf-8')
    (tmp_path / 'public/.env.json').write_text('{"secret": "fixture"}', encoding='utf-8')
    found = snapshot(tmp_path)
    assert {entry['path'] for entry in found['assets']} == {'game.js', 'level.json'}


def test_root_preview_does_not_expose_project_configuration(tmp_path):
    from poolhouse.fleet.html_preview import snapshot

    (tmp_path / 'index.html').write_text('<script src="config.js"></script><script>fetch("data.json")</script>', encoding='utf-8')
    (tmp_path / 'config.js').write_text('const password = "fixture"', encoding='utf-8')
    (tmp_path / 'data.json').write_text('{"key": "fixture"}', encoding='utf-8')
    assert snapshot(tmp_path)['assets'] == []
    assert not snapshot(tmp_path)['html']


def test_output_folder_is_explicit_and_confined(tmp_path):
    (tmp_path / 'index.html').write_text('project root', encoding='utf-8')
    (tmp_path / 'dist').mkdir()
    (tmp_path / 'dist/index.html').write_text('built site', encoding='utf-8')
    assert snapshot(tmp_path)['html'] == ''
    assert snapshot(tmp_path, output='dist')['html'] == 'built site'
    assert snapshot(tmp_path, output='root')['html'] == 'project root'
    with pytest.raises(ValueError, match='preview asset'):
        snapshot(tmp_path, output='../outside')


def test_discovers_and_reads_explicit_output_folder(tmp_path):
    (tmp_path / 'examples' / 'game').mkdir(parents=True)
    (tmp_path / 'examples' / 'game' / 'index.html').write_text('<script src="play.js"></script>', encoding='utf-8')
    (tmp_path / 'examples' / 'game' / 'play.js').write_text('game', encoding='utf-8')
    (tmp_path / '.private').mkdir()
    (tmp_path / '.private' / 'index.html').write_text('secret', encoding='utf-8')
    found = snapshot(tmp_path)
    assert found['folders'] == ['examples/game', 'root']
    result = snapshot(tmp_path, output='examples/game')
    assert result['html'].startswith('<script')
    assert [asset['path'] for asset in result['assets']] == ['play.js']
    with pytest.raises(ValueError):
        snapshot(tmp_path, output='../outside')


def test_folder_named_root_can_be_selected_separately(tmp_path):
    (tmp_path / 'root').mkdir()
    (tmp_path / 'root' / 'index.html').write_text('nested', encoding='utf-8')
    assert snapshot(tmp_path, output='root')['folders'] == ['root', 'root/']
    assert snapshot(tmp_path, output='root/')['html'] == 'nested'


def test_folder_discovery_checks_metadata_without_reading_index_bytes(tmp_path, monkeypatch):
    from poolhouse.fleet import html_preview
    nested = tmp_path / 'demo'
    nested.mkdir()
    (nested / 'index.html').write_text('not loaded during discovery', encoding='utf-8')
    original = html_preview._read
    seen = []
    def checked(root, name, pinned=None, output='', metadata_only=False):
        seen.append((name, metadata_only))
        return original(root, name, pinned, output, metadata_only)
    monkeypatch.setattr(html_preview, '_read', checked)
    assert 'demo' in snapshot(tmp_path)['folders']
    assert ('demo/index.html', True) in seen
    assert ('demo/index.html', False) not in seen


def test_a_preview_is_bounded_in_bytes_per_file_and_in_assets(tmp_path, monkeypatch):
    from poolhouse.fleet import html_preview
    public = tmp_path / 'public'
    public.mkdir()
    (public / 'index.html').write_text('<script src="a.js"></script><script src="b.js"></script>', encoding='utf-8')
    (public / 'a.js').write_bytes(b'x' * 600)
    (public / 'b.js').write_bytes(b'y' * 600)
    assert len(snapshot(tmp_path)['assets']) == 2
    monkeypatch.setattr(html_preview, 'MAX_TOTAL', 1000)
    with pytest.raises(ValueError, match='too large'):
        snapshot(tmp_path)   # together the files are over the bound of one response
    monkeypatch.setattr(html_preview, 'MAX_TOTAL', 10_000)
    monkeypatch.setattr(html_preview, 'MAX_FILE', 500)
    assert snapshot(tmp_path)['assets'] == []   # a file over the bound is left out, never read whole
    monkeypatch.setattr(html_preview, 'MAX_FILE', 1000)
    monkeypatch.setattr(html_preview, 'MAX_ASSETS', 1)
    with pytest.raises(ValueError, match='too many'):
        snapshot(tmp_path)


def test_a_script_of_one_repeated_word_cannot_hold_the_daemon_and_real_imports_are_still_followed(tmp_path):
    import time
    (tmp_path / 'index.html').write_text('<script type="module" src="game.js"></script><script type="module" src="loop.js"></script>', encoding='utf-8')
    (tmp_path / 'game.js').write_text('import a from "./a.js";\nexport * from "./b.js";\nimport("./c.js");\nimport "./d.js";\nimport {x, y} from \'./e.js\';\n', encoding='utf-8')
    for name in 'abcde':
        (tmp_path / f'{name}.js').write_text('1', encoding='utf-8')
    (tmp_path / 'loop.js').write_text('import ' * 20000 + 'export ' * 20000 + 'import ' + ' ' * 200000 + 'from', encoding='utf-8')
    began = time.monotonic()
    shown = snapshot(tmp_path, output='root')
    assert time.monotonic() - began < 2, 'a hostile script held the scan'
    assert {asset['path'] for asset in shown['assets']} == {'game.js', 'loop.js', 'a.js', 'b.js', 'c.js', 'd.js', 'e.js'}


@pytest.mark.parametrize('name', ['con.js', 'CON.css', 'nul.css', 'dir/com1.png', 'aux.min.js', 'lpt9.html', 'dir./a.js', 'dir /a.js',
                                  'con .js', 'nul  .css', 'dir/prn . .png', 'com¹.js', 'LPT².png', 'dir/com³.css', 'conin$.js', 'CONOUT$.css',
                                  'conin$ .js'])
def test_names_windows_opens_as_devices_or_rewrites_are_never_preview_assets(name):
    """Only the name is matched: the hang a device name causes is Windows', which this test cannot run on macOS or Linux."""
    from poolhouse.fleet.html_preview import allowed
    with pytest.raises(ValueError):
        allowed(name)


@pytest.mark.parametrize('name', ['console.js', 'confetti.png', 'icon.png', 'a/nullable.css', 'com10.js', 'com⁴.js', 'price$.js', 'coninx.js', 'a b.js'])
def test_ordinary_names_that_start_like_a_device_are_preview_assets(name):
    from poolhouse.fleet.html_preview import allowed
    assert allowed(name)[-1] == name.rsplit('/', 1)[-1]


def test_a_poll_with_the_last_stamp_reads_no_file_and_an_edit_changes_the_stamp(tmp_path, monkeypatch):
    from poolhouse.fleet import html_preview
    (tmp_path / 'index.html').write_text('<script src="game.js"></script>', encoding='utf-8')
    (tmp_path / 'game.js').write_text('before', encoding='utf-8')
    first = snapshot(tmp_path, output='root')
    assert first['stamp'] and first['assets']
    monkeypatch.setattr(html_preview, '_read', lambda *args, **kwargs: pytest.fail('a file was read for an unchanged poll'))
    assert snapshot(tmp_path, output='root', known=first['stamp']) == {'unchanged': True, 'stamp': first['stamp']}
    monkeypatch.undo()
    (tmp_path / 'game.js').write_text('after, longer', encoding='utf-8')
    (tmp_path / 'notes.json').write_text('{}', encoding='utf-8')
    second = snapshot(tmp_path, output='root', known=first['stamp'])
    assert 'unchanged' not in second and second['stamp'] != first['stamp'] and second['revision'] != first['revision']
    assert snapshot(tmp_path, output='root', known='not-a-stamp')['assets'] == second['assets']
