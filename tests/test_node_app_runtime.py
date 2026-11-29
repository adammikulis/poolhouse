"""The LAN node bundle records which runtime its node was built from."""
import json

from poolhouse import node_app


def test_bundle_rebuilds_when_identical_binary_belongs_to_new_runtime(tmp_path, monkeypatch):
    bundle = tmp_path / 'apps' / 'Poolhouse.app'
    monkeypatch.setattr(node_app, 'bundle_path', lambda: bundle)
    binary = tmp_path / 'runtimes' / 'identity' / 'a' / 'new' / 'node' / 'poolhouse-node'
    binary.parent.mkdir(parents=True)
    binary.write_bytes(b'node')
    executable = node_app.executable_path()
    executable.parent.mkdir(parents=True)
    executable.write_bytes(b'signed node')
    record = bundle / 'Contents' / 'Resources' / node_app.SOURCE_RECORD
    record.parent.mkdir(parents=True)
    record.write_text(json.dumps({'sha256': 'same', 'runtime': str(tmp_path / 'old')}))
    built = []
    monkeypatch.setattr(node_app, 'build', lambda source: built.append(source))

    assert node_app.bundled(binary, 'same') == executable
    assert built == [binary]
