"""Plumbing only: a manager object that records the spec it is asked to lease and returns a
lease with a port; no server, no Strata install, no network, no model."""
from __future__ import annotations

import threading
from types import SimpleNamespace

import pytest

from poolhouse.fleet import serving
from poolhouse.fleet.api import Daemon, make_handler
from poolhouse.fleet.daemon import load_or_create_token
from poolhouse.fleet.jobs import JobRunner
from poolhouse.fleet.models import Models
from poolhouse.fleet.remote import Member, MemberError
from poolhouse.fleet.serving import Hosting, Serving
from poolhouse.http import Server
from poolhouse.serve.backend import ServerSpec
from poolhouse.serve.engines import ENGINES
from tests.kit.gguf import write_gguf
from tests.kit.ports import free_port


@pytest.fixture
def model(tmp_path):
    """A minimal GGUF file with architecture and context metadata."""
    return write_gguf(tmp_path / 'engine-model.gguf', {
        'general.architecture': 'llama', 'llama.context_length': 4096})


@pytest.fixture
def recording_manager():
    """A manager whose broker records the spec it is asked to lease and returns a lease with a port."""
    recorded = []

    def take(spec, **_kwargs):
        recorded.append(spec)
        return SimpleNamespace(port=23456)

    return SimpleNamespace(broker=SimpleNamespace(take=take, drop=lambda _lease: None)), recorded


def test_an_engine_start_leases_a_spec_with_only_the_engine_and_sizes(model, recording_manager, tmp_path):
    """An engine start leases ServerSpec with engine, context*parallel, parallel; no llama.cpp fields."""
    manager, recorded = recording_manager
    
    # With a context
    settings = serving.ServeSettings(engine='strata', context=4096, parallel=2)
    serving.start_model(tmp_path, model, settings=settings, manager=manager)
    assert len(recorded) == 1
    spec = recorded[0]
    assert spec.engine == 'strata'
    assert spec.context == 4096 * 2  # context * parallel
    assert spec.parallel == 2
    # No llama.cpp fields
    assert spec.draft is None
    assert spec.mmproj is None
    assert spec.cache_type_k == ServerSpec(model='').cache_type_k
    assert spec.cache_type_v == ServerSpec(model='').cache_type_v
    assert spec.spec_draft_type_k == ServerSpec(model='').spec_draft_type_k
    assert spec.spec_draft_type_v == ServerSpec(model='').spec_draft_type_v
    assert spec.spec_type == ''
    assert spec.spec_draft_ngl is None
    
    # With context 0 (stays 0, not fitted)
    recorded.clear()
    settings = serving.ServeSettings(engine='strata', context=0, parallel=1)
    serving.start_model(tmp_path, model, settings=settings, manager=manager)
    assert len(recorded) == 1
    spec = recorded[0]
    assert spec.engine == 'strata'
    assert spec.context == 0
    assert spec.parallel == 1


def test_hosting_start_with_an_engine_skips_fitting(model, tmp_path, monkeypatch):
    """Hosting.start skips fitted_settings and fits_in for an engine."""
    fitted_called = []
    original_fitted = serving.fitted_settings
    def tracking_fitted(path, settings):
        fitted_called.append((path, settings))
        return original_fitted(path, settings)
    monkeypatch.setattr(serving, 'fitted_settings', tracking_fitted)
    
    fits_called = []
    original_fits_in = serving.Hosting.fits_in
    def tracking_fits_in(self, name, **kwargs):
        fits_called.append((name, kwargs))
        return original_fits_in(self, name, **kwargs)
    monkeypatch.setattr(serving.Hosting, 'fits_in', tracking_fits_in)
    
    # a stand-in manager, so no real node is reached
    mock_manager = SimpleNamespace(broker=SimpleNamespace(take=lambda spec, **_kw: SimpleNamespace(port=23456),
                                                          drop=lambda _lease: None))
    monkeypatch.setattr(serving, 'ServerManager', lambda **_kw: mock_manager)
    
    registry = SimpleNamespace(live=lambda **_kwargs: [], unregister=lambda _port: None,
                               register=lambda *args, **kwargs: SimpleNamespace(port=23456))
    hosting = serving.Hosting(tmp_path, registry)
    settings = serving.ServeSettings(engine='strata', context=4096)
    hosting.start(model, settings)
    
    assert not fitted_called, 'fitted_settings should be skipped for an engine start'
    assert not fits_called, 'fits_in should be skipped for an engine start'


def test_a_llamacpp_start_after_an_engine_start_makes_its_manager_with_ensure_server(model, tmp_path, monkeypatch):
    """After an engine start, a later llama.cpp start must get a manager made with ensure_server."""
    ensure_called = []
    monkeypatch.setattr('poolhouse.fleet.llama.ensure_server',
                        lambda root: ensure_called.append(root) or '/fake/binary')
    
    # Mock ServerManager for the engine start
    mock_engine_manager = SimpleNamespace(broker=SimpleNamespace(take=lambda spec, **_kw: SimpleNamespace(port=23456),
                                                                 drop=lambda _lease: None))
    monkeypatch.setattr(serving, 'ServerManager', lambda **_kw: mock_engine_manager)
    
    registry = SimpleNamespace(live=lambda **_kwargs: [], unregister=lambda _port: None,
                               register=lambda *args, **kwargs: SimpleNamespace(port=23456))
    hosting = serving.Hosting(tmp_path, registry)
    
    # First: engine start
    engine_settings = serving.ServeSettings(engine='strata', context=4096)
    hosting.start(model, engine_settings)
    
    # Now a llama.cpp start (no engine)
    # Mock estimate/verdict for the llama.cpp path
    monkeypatch.setattr(serving, 'estimate', lambda *a, **kw: object())
    monkeypatch.setattr(serving, 'verdict', lambda *a, **kw: 'green')
    monkeypatch.setattr(serving, 'machine_memory', lambda: None)
    
    llama_settings = serving.ServeSettings(context=4096)
    hosting.start(model, llama_settings)
    
    # ensure_server should have been called for the llama.cpp start
    assert len(ensure_called) >= 1, 'ensure_server should be called for a llama.cpp start after an engine start'


def test_the_start_request_refuses_an_engine_it_does_not_have_naming_the_engines(tmp_path):
    """POST /serve with an unknown engine returns 400 and names the available engines."""
    root = tmp_path / "daemon"
    (root / "files").mkdir(parents=True)
    (root / "models").mkdir()
    token = load_or_create_token(root)
    runner = JobRunner(root)
    serving_instance = Serving(root / "serving.json")
    hosting = Hosting(root, serving_instance)
    models = Models([root / "models"], root / "store")
    
    # Create a minimal model file
    model_file = root / "models" / "test.gguf"
    model_file.write_bytes(b"GGUF" + b"\x00" * 1024)
    
    # Find a free port
    port = free_port()
    
    httpd = Server(("127.0.0.1", port), make_handler(Daemon(
        runner, root / "files", token, "test-daemon",
        report=lambda: {"room_bytes": 1 << 30},
        serving=serving_instance,
        models=models,
        hosting=hosting
    )))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    
    try:
        client = Member(f"http://127.0.0.1:{port}", token)
        
        # Try to serve with an unknown engine
        engine = "nonexistent-engine"
        
        # The request should fail with 400 and name the available engines
        with pytest.raises(MemberError) as exc_info:
            client._json("POST", "/serve", {
                "model": "test.gguf",
                "engine": engine,
                "context": 4096
            })
        
        error_text = str(exc_info.value)
        
        # Verify it's a 400 error
        assert "400" in error_text, f"Expected 400, got: {error_text}"
        
        # Verify the error message mentions the unknown engine
        assert "unknown engine" in error_text.lower() or "nonexistent-engine" in error_text
        
        # Verify all available engines are named in the error
        for engine_name in ENGINES:
            assert engine_name in error_text, f"Engine {engine_name} not named in error: {error_text}"
        
        # Verify strata is one of the engines
        assert 'strata' in ENGINES, "strata should be in ENGINES"
        
    finally:
        runner.shutdown()
        httpd.shutdown()
        httpd.server_close()


def test_a_start_request_with_no_engine_is_the_same(model, tmp_path, monkeypatch):
    """Without an engine, start_model uses the llama.cpp path (ensure_server, estimate, etc.)."""
    estimate_called = []
    monkeypatch.setattr(serving, 'estimate', lambda *a, **kw: estimate_called.append(True) or object())
    monkeypatch.setattr(serving, 'verdict', lambda *a, **kw: 'green')
    monkeypatch.setattr(serving, 'machine_memory', lambda: None)
    monkeypatch.setattr('poolhouse.fleet.llama.ensure_server', lambda root: '/fake/binary')
    
    manager = SimpleNamespace(broker=SimpleNamespace(take=lambda spec, **_kw: SimpleNamespace(port=23456)))
    settings = serving.ServeSettings(context=4096)  # No engine
    serving.start_model(tmp_path, model, settings=settings, manager=manager)
    
    assert estimate_called, 'estimate should be called for a llama.cpp start'