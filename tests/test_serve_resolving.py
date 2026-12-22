"""What a model reference resolves to on this machine: a bare name in the Hub cache, a draft head beside the weights, the projector."""

from __future__ import annotations

from pathlib import Path

from tests.kit.procs import executable

MODEL = "tinyfixture-4B-Q4_K_M.gguf"


class TestResolveModel:
    """A bare model name -- no `/`, no `hf:` -- used to be read as a relative path and fail
    preflight saying 'shards missing' for a model already in the Hub cache."""

    def test_a_path_or_hf_reference_is_not_a_file_this_machine_holds(self):
        import poolhouse.hub as hub_module

        assert hub_module.located("hf:maker/thing-GGUF/thing.gguf") is None
        assert hub_module.located("some/dir/thing.gguf") is None

    def test_a_bare_name_found_in_the_hub_cache_resolves_to_its_real_path(
            self, tmp_path, monkeypatch):
        import poolhouse.hub as hub_module

        cache = tmp_path / "hub"
        snapshot = cache / "models--maker--thing-GGUF" / "snapshots" / "abc123"
        snapshot.mkdir(parents=True)
        gguf = snapshot / MODEL
        gguf.write_bytes(b"x")
        monkeypatch.setattr(hub_module, "default_roots", lambda root: [cache])

        assert str(hub_module.located(MODEL)) == str(gguf.resolve())

    def test_a_bare_name_found_nowhere_is_none(self, tmp_path, monkeypatch):
        import poolhouse.hub as hub_module

        monkeypatch.setattr(hub_module, "default_roots", lambda root: [tmp_path / "empty"])
        assert hub_module.located(MODEL) is None


def test_a_sharded_model_in_the_hub_cache_resolves_to_its_name_not_its_blob(tmp_path, monkeypatch):
    """A Hub cache entry is a symlink into blobs/; llama.cpp finds the other shards by the
    name, and handed the blob path said 'invalid split file name' (gpt-oss-120b, 2026-09-02).
    The link is returned, and its size still reads through to the blob."""
    import poolhouse.hub as hub_module

    cache = tmp_path / "hub"
    blobs = cache / "models--maker--big-GGUF" / "blobs"
    snapshot = cache / "models--maker--big-GGUF" / "snapshots" / "abc123"
    blobs.mkdir(parents=True)
    snapshot.mkdir(parents=True)
    for n, blob in ((1, "aa" * 32), (2, "bb" * 32)):
        (blobs / blob).write_bytes(b"x" * (100 * n))
        (snapshot / f"big-Q4_K_M-0000{n}-of-00002.gguf").symlink_to(blobs / blob)
    monkeypatch.setattr(hub_module, "default_roots", lambda root: [cache])

    found = str(hub_module.located("big-Q4_K_M-00001-of-00002.gguf"))
    assert found == str(snapshot / "big-Q4_K_M-00001-of-00002.gguf")
    assert Path(found).is_symlink() and Path(found).stat().st_size == 100


def test_a_draft_is_passed_through_and_auto_asks_the_one_chooser(monkeypatch, tmp_path, capsys):
    """`--draft auto` is `hub.choose_head`'s decision for the binary that will serve, and
    the decision is said out loud; anything else is taken as written."""
    import huggingface_hub

    import poolhouse.hub as hub
    from poolhouse.serve.resolving import drafted

    hub._DRAFT_NOTES.clear()
    shelves = {"maker/thing-GGUF": [("weights.gguf", 4_000_000_000),
                                    ("mtp-model.gguf", 40_000_000)]}
    monkeypatch.setattr(hub, "files", lambda repo, **kw: shelves.get(repo, []))

    def no_readme(*a, **k):
        raise OSError("no readme")

    monkeypatch.setattr(huggingface_hub, "hf_hub_download", no_readme)
    binary = executable(tmp_path / "llama-server")

    assert drafted("hf:maker/thing-GGUF/weights.gguf", "auto", binary=binary) == \
        "hf:maker/thing-GGUF/mtp-model.gguf"
    assert "shipped beside the weights" in capsys.readouterr().err

    # anything else is taken as written, and asked for nothing
    assert drafted("hf:maker/thing-GGUF/weights.gguf", "/models/small.gguf") == "/models/small.gguf"
    assert drafted("hf:maker/thing-GGUF/weights.gguf", "") == ""

    # a local file from nowhere the Hub knows, with nothing beside it, has no head
    assert drafted(str(tmp_path / "big.gguf"), "auto", binary=binary) == ""
    assert "no head shipped" in capsys.readouterr().err


def test_auto_finds_the_draft_head_lying_beside_a_local_model(tmp_path):
    """A cached repository puts the mtp- head in the model's own directory, so a local path
    resolves by looking rather than by asking the Hub about a file already on the disk."""
    from poolhouse.serve.resolving import drafted

    where = tmp_path / "snapshots" / "abc123"
    where.mkdir(parents=True)
    (where / "thing-it-qat-UD-Q4_K_XL.gguf").write_bytes(b"weights")
    (where / "mmproj-BF16.gguf").write_bytes(b"vision, not a draft")

    model = where / "thing-it-qat-UD-Q4_K_XL.gguf"
    assert drafted(str(model), "auto") == ""          # nothing shipped one

    (where / "mtp-thing-it.gguf").write_bytes(b"draft head")
    assert drafted(str(model), "auto") == str(where / "mtp-thing-it.gguf")

    # and the projector is never mistaken for one
    assert "mmproj" not in drafted(str(model), "auto")


def test_a_head_is_found_across_revisions_of_the_same_repository(tmp_path):
    """A Hub cache keeps one folder per revision. Weights fetched in August and a draft head
    fetched today land in different ones, so "beside the weights" finds nothing -- which is
    what happened: `--draft auto` reported no head for a model that ships three, and would
    have run a whole experiment unaccelerated without saying so."""
    from poolhouse.serve.resolving import drafted

    snaps = tmp_path / "models--maker--thing-GGUF" / "snapshots"
    old = snaps / "aaaaaaaa" / "UD-IQ4_XS"
    new = snaps / "bbbbbbbb" / "MTP"
    old.mkdir(parents=True)
    new.mkdir(parents=True)
    model = old / "thing-UD-IQ4_XS-00001-of-00003.gguf"
    model.write_bytes(b"weights")
    (new / "mtp-thing-Q8_0.gguf").write_bytes(b"head")

    assert not sorted(model.parent.glob("mtp-*.gguf")), "nothing beside the weights"
    assert drafted(str(model), "auto").endswith("mtp-thing-Q8_0.gguf")

    # the near cases still win over the far one
    (model.parent / "mtp-thing-right-here.gguf").write_bytes(b"head")
    assert drafted(str(model), "auto").endswith("mtp-thing-right-here.gguf")


def test_a_head_named_for_its_method_is_found_and_says_which_kind(tmp_path):
    """`mtp-` and `eagle3-` are both draft heads; a rule knowing only one reported no draft
    for gpt-oss, which ships two EAGLE3 heads and no mtp- file."""
    from poolhouse.hub import spec_for
    from poolhouse.serve.resolving import drafted

    where = tmp_path / "m"
    where.mkdir()
    model = where / "oss-MXFP4.gguf"
    model.write_bytes(b"weights")
    (where / "eagle3-oss-Q8_0.gguf").write_bytes(b"head")

    found = drafted(str(model), "auto")
    assert found.endswith("eagle3-oss-Q8_0.gguf")
    assert spec_for(found) == "draft-eagle3"

    assert drafted(str(model), "") == "", "not asked for, not looked for"
    assert drafted(str(model), "/explicit/path.gguf") == "/explicit/path.gguf"


def test_the_most_precise_projector_is_taken_not_the_first_alphabetically():
    """A projector is a fraction of the weights and carries all of the seeing, so quantising
    it is a false economy -- and sorted by name, `mmproj-BF16` beats `mmproj-F32` on B."""
    import tempfile

    from poolhouse.serve.resolving import alongside

    with tempfile.TemporaryDirectory() as d:
        where = Path(d)
        for name in ("mmproj-BF16.gguf", "mmproj-F32.gguf", "mmproj-Q8_0.gguf"):
            (where / name).write_bytes(b"x")
        model = where / "thing-Q4_K_M.gguf"
        model.write_bytes(b"x")

        assert sorted(where.glob("mmproj-*.gguf"))[0].name == "mmproj-BF16.gguf"
        assert alongside(str(model), "auto", "mmproj-", best=True).endswith("mmproj-F32.gguf")
        # a draft head is the other way about and takes what is there
        (where / "mtp-thing-Q4_0.gguf").write_bytes(b"x")
        assert alongside(str(model), "auto", "mtp-").endswith("mtp-thing-Q4_0.gguf")
