"""Which draft head a model is served with: found on a Hub or on disk, what it says about needing a fork, and which binary loads it."""

from __future__ import annotations

from contextlib import contextmanager
from typing import ClassVar

import pytest

from poolhouse.testing.fakehub import fake_hub
from tests.kit.hub import _fresh_draft_notes  # noqa: F401  (a fixture: autouse)


@contextmanager
def readmes(monkeypatch, files: dict[str, dict[str, str]]):
    """A local Hub serving ``{repo: {path: text}}``, which ``HF_ENDPOINT`` points at."""
    repos = {repo: {path: text.encode() for path, text in held.items()}
             for repo, held in files.items()}
    with fake_hub(repos) as server:
        server.point(monkeypatch)
        yield server


_OPEN: list = []


def held_readmes(monkeypatch, files):
    """`readmes`, closed when the test ends."""
    manager = readmes(monkeypatch, files)
    server = manager.__enter__()
    _OPEN.append(manager)
    return server


@pytest.fixture(autouse=True)
def _close_hubs():
    yield
    while _OPEN:
        _OPEN.pop().__exit__(None, None, None)


def test_a_draft_head_is_found_wherever_the_publisher_put_it(monkeypatch):
    """Not every repository puts it in the same place, and one rule missed two of three."""
    import poolhouse.hub as hub

    shelves = {
        # gemma's QAT repos carry it at the root and again under MTP/
        "maker/gem-GGUF": [("gem-Q4.gguf", 4_000_000_000),
                           ("MTP/mtp-gem-Q4_0.gguf", 56_000_000),
                           ("mtp-gem.gguf", 56_000_000)],
        # Qwen3.8-27B carries it only under MTP/, which a "no slashes" rule skipped entirely
        "maker/big-GGUF": [("big-Q4.gguf", 17_000_000_000),
                           ("MTP/mtp-big-Q4_0.gguf", 1_300_000_000)],
        # nothing at all, and no sibling either
        "maker/bare-GGUF": [("bare-Q4.gguf", 9_000_000_000)],
        # the head shipped as its own repository beside the weights
        "maker/split-GGUF": [("split-Q4.gguf", 9_000_000_000)],
        "maker/split-MTP-GGUF": [("mtp-split.gguf", 300_000_000)],
        # a "-MTP-" repository that is NOT a draft: the whole model rebuilt with the
        # prediction layers in it, to be served with --spec-type, not as a second model
        "maker/moe-GGUF": [("moe-Q4.gguf", 20_000_000_000)],
        "maker/moe-MTP-GGUF": [("moe-UD-Q8_K_XL.gguf", 36_400_000_000)],
    }
    monkeypatch.setattr(hub, "files", lambda repo, **kw: shelves.get(repo, []))

    assert hub.draft_for("maker/gem-GGUF") == "hf:maker/gem-GGUF/mtp-gem.gguf"
    assert hub.draft_for("maker/big-GGUF") == "hf:maker/big-GGUF/MTP/mtp-big-Q4_0.gguf"
    assert hub.draft_for("maker/split-GGUF") == "hf:maker/split-MTP-GGUF/mtp-split.gguf"
    assert hub.draft_for("maker/bare-GGUF") == ""
    # 36G of weights is not a draft head, whatever the repository is called
    assert hub.draft_for("maker/moe-GGUF") == ""


def test_a_repository_that_is_not_there_is_not_a_draft(monkeypatch):
    import poolhouse.hub as hub

    def missing(repo, **kw):
        raise OSError("404")

    monkeypatch.setattr(hub, "files", missing)
    assert hub.draft_for("maker/whatever-GGUF") == ""


def test_a_draft_head_is_found_whatever_method_it_implements(monkeypatch):
    """A head is named by its method, not by being a draft. Knowing only `mtp-` reported
    "no draft" for gpt-oss-120b, which ships two EAGLE3 heads and no mtp- file -- so it was
    served unaccelerated with nothing saying why."""
    import poolhouse.hub as hub

    shelves = {
        "maker/oss-GGUF": [("oss-MXFP4.gguf", 60_000_000_000),
                           ("eagle3-oss-BF16.gguf", 1_500_000_000),
                           ("eagle3-oss-Q8_0.gguf", 810_000_000)],
        "maker/gem-GGUF": [("gem-Q4.gguf", 4_000_000_000),
                           ("mtp-gem.gguf", 56_000_000)],
        "maker/bare-GGUF": [("bare-Q4.gguf", 9_000_000_000)],
    }
    monkeypatch.setattr(hub, "files", lambda repo, **kw: shelves.get(repo, []))

    assert hub.draft_for("maker/oss-GGUF") == "hf:maker/oss-GGUF/eagle3-oss-BF16.gguf"
    assert hub.draft_for("maker/gem-GGUF") == "hf:maker/gem-GGUF/mtp-gem.gguf"
    assert hub.draft_for("maker/bare-GGUF") == ""


def test_a_head_says_which_kind_of_speculation_it_needs():
    """A head implements one method. An EAGLE3 head served as draft-simple is not slower,
    it is being asked to do something it does not do."""
    from poolhouse.hub import spec_for

    assert spec_for("hf:maker/x/eagle3-oss-Q8_0.gguf") == "draft-eagle3"
    assert spec_for("/models/mtp-gemma-4-E4B-it.gguf") == "draft-mtp"
    assert spec_for("MTP/mtp-thing.gguf") == "draft-mtp"
    # a whole model used as a draft implements nothing in particular, and says so
    assert spec_for("/models/gpt-oss-20b-MXFP4.gguf") == ""
    assert spec_for("") == ""


class TestDraftForBorrows:
    """`--draft auto` must not offer a head that needs a fork unless the binary about to
    serve it can borrow -- measured for real: every `mtp-` head under
    unsloth/Qwen3.8-Flash-Next-GGUF/MTP/ fails on mainline llama.cpp master with
    `check_tensor_dims: tensor 'output_hc_norm.weight' not found`."""

    SHELVES: ClassVar[dict] = {
        "maker/thing-GGUF": [
            ("thing-Q4.gguf", 4_000_000_000),
            ("MTP/mtp-thing-shared-BF16.gguf", 5_000_000_000),
            ("MTP/mtp-thing-shared-Q8_0.gguf", 2_600_000_000),
            ("MTP/mtp-thing-Q8_0.gguf", 3_900_000_000),
        ],
    }

    def _repo(self, monkeypatch, tmp_path, *, note: str = ""):
        import poolhouse.hub as hub

        hub._DRAFT_NOTES.clear()
        monkeypatch.setattr(hub, "files", lambda repo, **kw: self.SHELVES.get(repo, []))
        held = {"maker/thing-GGUF": {"MTP/README.md": note} if note else {"other": "x"}}
        held_readmes(monkeypatch, held)
        return hub

    def test_mainline_takes_the_head_that_carries_its_own_embeddings(self, monkeypatch, tmp_path):
        """A README written before a publisher re-exported its heads still says mainline cannot
        load them; the file's own name says which head borrows, so the sentence decides nothing."""
        hub = self._repo(monkeypatch, tmp_path,
                         note="These do not work on mainline ggml-org/llama.cpp yet.")

        own = "hf:maker/thing-GGUF/MTP/mtp-thing-Q8_0.gguf"
        assert hub.draft_for("maker/thing-GGUF") == own
        assert hub.draft_for("maker/thing-GGUF", borrows=False) == own

    def test_a_repository_of_borrowing_heads_offers_mainline_none(self, monkeypatch, tmp_path):
        hub = self._repo(monkeypatch, tmp_path)
        monkeypatch.setattr(hub, "files", lambda repo, **kw: [
            one for one in self.SHELVES.get(repo, []) if one[0] != "MTP/mtp-thing-Q8_0.gguf"])

        assert hub.draft_for("maker/thing-GGUF") == ""
        assert hub.draft_for("maker/thing-GGUF", borrows=True).endswith("mtp-thing-shared-Q8_0.gguf")

    def test_the_same_head_is_offered_when_the_binary_can_borrow(self, monkeypatch, tmp_path):
        hub = self._repo(monkeypatch, tmp_path,
                         note="These do not work on mainline ggml-org/llama.cpp yet.")

        found = hub.draft_for("maker/thing-GGUF", borrows=True)
        # the recommended shared-Q8_0 head is preferred over its shared-BF16 sibling
        assert found == "hf:maker/thing-GGUF/MTP/mtp-thing-shared-Q8_0.gguf"


class TestDraftNote:
    """The sentence a draft head's own README says about needing a fork -- unsloth's MTP
    heads for Qwen3.8-Flash-Next fail to load on mainline with a tensor error, and their
    README says why in one line."""

    def test_reads_the_sentence_naming_mainline(self, monkeypatch):
        import poolhouse.hub as hub

        text = ("# MTP heads\n\nThese heads are trained alongside the model. "
                "These do not work on mainline ggml-org/llama.cpp yet. "
                "Use unslothai/llama.cpp instead.\n")
        with readmes(monkeypatch, {"maker/thing-GGUF": {"MTP/README.md": text}}) as server:
            note = hub.draft_note("maker/thing-GGUF")
            assert "mainline" in note.lower()
            asked = [p for _m, p, _r, _a in server.hub_seen if p.endswith("README.md")]
            assert asked == ["/maker/thing-GGUF/resolve/main/MTP/README.md"]

            # cached -- a second call does not fetch again
            assert hub.draft_note("maker/thing-GGUF") == note
            assert len([p for _m, p, _r, _a in server.hub_seen if p.endswith("README.md")]) == 1

    def test_falls_back_to_the_plain_readme_when_there_is_no_mtp_one(self, monkeypatch):
        import poolhouse.hub as hub

        text = "This repository requires the unsloth fork of llama.cpp.\n"
        with readmes(monkeypatch, {"maker/plain-GGUF": {"README.md": text}}):
            assert "requires" in hub.draft_note("maker/plain-GGUF").lower()

    def test_a_card_with_nothing_to_say_about_either_returns_empty(self, monkeypatch):
        import poolhouse.hub as hub

        text = "Just an ordinary model card, nothing special here.\n"
        with readmes(monkeypatch, {"maker/quiet-GGUF": {"README.md": text}}):
            assert hub.draft_note("maker/quiet-GGUF") == ""

    def test_invisible_characters_in_a_card_are_stripped_before_it_is_read(self, monkeypatch):
        import poolhouse.hub as hub

        text = "This requires the fork\u200b of llama.cpp \U000e0041.\n"
        with readmes(monkeypatch, {"maker/odd-GGUF": {"README.md": text}}):
            note = hub.draft_note("maker/odd-GGUF")
        assert note == "This requires the fork of llama.cpp ."


class TestChooseHead:
    """One resolver for `serve up`, the bench and the app, told which binary will serve.

    The bench's own `--serve-draft auto` chose Qwen3.8-Flash-Next's BF16 MTP head for
    mainline twice on 2026-09-01 and paid an 87G load each time to reach `tensor
    'output_hc_norm.weight' not found`. The gate lived in `draft_for(borrows=)` and only
    `serve up` used it. Now `choose_head` reads the build off the binary itself."""

    FORK_ONLY = "These do not work on mainline ggml-org/llama.cpp yet."

    SHELVES: ClassVar[dict] = {
        # a sharded model with three heads under MTP/, one of which borrows the target's
        # embeddings and is the publisher's own recommendation -- the Flash-Next shape
        "maker/flash-GGUF": [
            ("UD-IQ4_XS/flash-UD-IQ4_XS-00001-of-00002.gguf", 40_000_000_000),
            ("UD-IQ4_XS/flash-UD-IQ4_XS-00002-of-00002.gguf", 40_000_000_000),
            ("MTP/mtp-flash-shared-BF16.gguf", 5_000_000_000),
            ("MTP/mtp-flash-shared-Q8_0.gguf", 2_600_000_000),
            ("MTP/mtp-flash-Q8_0.gguf", 3_900_000_000),
        ],
        # a QAT repository with its head at the root, the gemma shape
        "maker/gem-GGUF": [
            ("gem-Q4_K_M.gguf", 4_000_000_000),
            ("mtp-gem.gguf", 40_000_000),
        ],
        "maker/bare-GGUF": [("bare-Q4_K_M.gguf", 4_000_000_000)],
    }

    def _hub(self, monkeypatch, tmp_path, *, notes: dict[str, str] | None = None):
        import poolhouse.hub as hub

        hub._DRAFT_NOTES.clear()
        monkeypatch.setattr(hub, "files", lambda repo, **kw: self.SHELVES.get(repo, []))
        held = {repo: {"MTP/README.md": text} for repo, text in (notes or {}).items()}
        held.setdefault("maker/unrelated", {"x": "x"})
        held_readmes(monkeypatch, held)
        return hub

    @staticmethod
    def _binary(where, manifest: dict | None = None):
        where.mkdir(parents=True, exist_ok=True)
        binary = where / "llama-server"
        binary.write_text("#!/bin/sh\nexit 0\n")
        binary.chmod(0o755)
        if manifest is not None:
            import json

            (where / "BUILD.json").write_text(json.dumps(manifest))
        return binary

    def test_mainline_is_refused_a_head_that_borrows_its_targets_embeddings(
            self, monkeypatch, tmp_path):
        hub = self._hub(monkeypatch, tmp_path, notes={"maker/flash-GGUF": self.FORK_ONLY})
        monkeypatch.setitem(self.SHELVES, "maker/flash-GGUF", [
            one for one in self.SHELVES["maker/flash-GGUF"] if one[0] != "MTP/mtp-flash-Q8_0.gguf"])
        mainline = self._binary(tmp_path / "current",
                                {"commit": "abc1234", "repo": "ggml-org/llama.cpp"})

        chosen = hub.choose_head("hf:maker/flash-GGUF/UD-IQ4_XS/flash-UD-IQ4_XS-00001-of-00002.gguf",
                                 binary=mainline)
        assert chosen.path == ""
        assert chosen.spec_type == ""
        assert chosen.borrows is False
        assert chosen.why.startswith("withheld: this head borrows its target's embeddings")
        assert chosen.note == self.FORK_ONLY

        # a brew bottle or anything on PATH has no manifest at all, and is mainline too
        bottle = self._binary(tmp_path / "bottle")
        assert hub.choose_head("hf:maker/flash-GGUF", binary=bottle).path == ""

    def test_a_named_fork_build_is_given_the_shared_q8_head(self, monkeypatch, tmp_path):
        import poolhouse.serve.binary as binary_module

        hub = self._hub(monkeypatch, tmp_path, notes={"maker/flash-GGUF": self.FORK_ONLY})
        monkeypatch.setenv("POOLHOUSE_HOME", str(tmp_path / "poolhouse"))
        fork = self._binary(binary_module.managed_named() / "forkname")

        chosen = hub.choose_head("hf:maker/flash-GGUF", binary=fork)
        assert chosen.path == "hf:maker/flash-GGUF/MTP/mtp-flash-shared-Q8_0.gguf"
        assert chosen.spec_type == "draft-mtp"
        assert chosen.borrows is True
        assert chosen.why == "shipped beside the weights"
        assert chosen.note == self.FORK_ONLY   # still told, so `up` can print it

    def test_a_manifest_naming_a_fork_borrows_wherever_it_lives(self, monkeypatch, tmp_path):
        """`find_binary` resolves the `named/` link into `builds/<name>-<commit>/`, so the
        path handed over is not under `managed_named()`; the BUILD.json beside it says
        fork."""
        hub = self._hub(monkeypatch, tmp_path, notes={"maker/flash-GGUF": self.FORK_ONLY})
        fork = self._binary(tmp_path / "builds" / "forkname-abc1234",
                            {"commit": "abc1234", "repo": "someone/llama.cpp",
                             "name": "forkname"})

        chosen = hub.choose_head("hf:maker/flash-GGUF", binary=fork)
        assert chosen.borrows is True
        assert chosen.path.endswith("mtp-flash-shared-Q8_0.gguf")

    def test_mainline_avoids_a_shared_head_when_the_readme_does_not_warn(
            self, monkeypatch, tmp_path):
        """A head that borrows its target's embeddings is what mainline cannot load, so
        with no README to say so a mainline build still takes the head that carries its
        own, and a fork takes the recommended shared one."""
        hub = self._hub(monkeypatch, tmp_path)
        mainline = self._binary(tmp_path / "current")
        fork = self._binary(tmp_path / "fork", {"repo": "someone/llama.cpp"})

        assert hub.choose_head("hf:maker/flash-GGUF", binary=mainline).path == \
            "hf:maker/flash-GGUF/MTP/mtp-flash-Q8_0.gguf"
        assert hub.choose_head("hf:maker/flash-GGUF", binary=fork).path == \
            "hf:maker/flash-GGUF/MTP/mtp-flash-shared-Q8_0.gguf"
        # an explicit preference outranks either default
        assert hub.choose_head("hf:maker/flash-GGUF", binary=fork,
                               prefer=("shared-bf16",)).path.endswith("shared-BF16.gguf")

    def test_a_root_head_with_no_warning_is_chosen_on_mainline(self, monkeypatch, tmp_path):
        hub = self._hub(monkeypatch, tmp_path)
        mainline = self._binary(tmp_path / "current")

        chosen = hub.choose_head("hf:maker/gem-GGUF/gem-Q4_K_M.gguf", binary=mainline)
        assert chosen.path == "hf:maker/gem-GGUF/mtp-gem.gguf"
        assert chosen.spec_type == "draft-mtp"
        assert chosen.why == "shipped beside the weights"
        assert chosen.borrows is False
        assert chosen.note == ""

    def test_no_head_is_an_empty_path_and_says_so(self, monkeypatch, tmp_path):
        hub = self._hub(monkeypatch, tmp_path)
        mainline = self._binary(tmp_path / "current")

        chosen = hub.choose_head("hf:maker/bare-GGUF/bare-Q4_K_M.gguf", binary=mainline)
        assert chosen == hub.Chosen("", "", "no head shipped beside the weights", False)

        # a path from nowhere the Hub knows, with nothing beside it, is the same answer
        lone = tmp_path / "elsewhere" / "lone.gguf"
        lone.parent.mkdir()
        lone.write_bytes(b"GGUF")
        assert hub.choose_head(str(lone), binary=mainline).path == ""

    def test_a_bare_name_resolves_through_the_hub_cache(self, monkeypatch, tmp_path):
        """A filename copied out of `poolhouse-models files` names a file in the cache, whose
        directory names the repository -- so the listing, the README and the head are all
        found from nothing but the name."""
        hub = self._hub(monkeypatch, tmp_path, notes={"maker/flash-GGUF": self.FORK_ONLY})
        cache = tmp_path / "hub"
        snapshot = cache / "models--maker--flash-GGUF" / "snapshots" / "abc" / "UD-IQ4_XS"
        snapshot.mkdir(parents=True)
        (snapshot / "flash-UD-IQ4_XS-00001-of-00002.gguf").write_bytes(b"GGUF")
        monkeypatch.setattr(hub, "hub_cache", lambda: cache)
        mainline = self._binary(tmp_path / "current")
        fork = self._binary(tmp_path / "fork", {"repo": "someone/llama.cpp"})

        assert hub.repo_of("flash-UD-IQ4_XS.gguf") == "maker/flash-GGUF"
        assert hub.repo_of(str(snapshot / "flash-UD-IQ4_XS-00001-of-00002.gguf")) == \
            "maker/flash-GGUF"
        own = hub.choose_head("flash-UD-IQ4_XS.gguf", binary=mainline)
        assert own.path == "hf:maker/flash-GGUF/MTP/mtp-flash-Q8_0.gguf"
        given = hub.choose_head("flash-UD-IQ4_XS.gguf", binary=fork)
        assert given.path == "hf:maker/flash-GGUF/MTP/mtp-flash-shared-Q8_0.gguf"

    def test_a_listing_that_cannot_be_fetched_is_answered_from_the_disk(
            self, monkeypatch, tmp_path):
        """Offline, the head already downloaded beside the weights is still the head."""
        import poolhouse.hub as hub

        hub._DRAFT_NOTES.clear()

        def offline(*a, **k):
            raise OSError("no network")

        monkeypatch.setattr(hub, "files", offline)
        snapshot = tmp_path / "hub" / "models--maker--gem-GGUF" / "snapshots" / "abc"
        snapshot.mkdir(parents=True)
        weights = snapshot / "gem-Q4_K_M.gguf"
        weights.write_bytes(b"GGUF")
        (snapshot / "mtp-gem.gguf").write_bytes(b"head")
        mainline = self._binary(tmp_path / "current")

        chosen = hub.choose_head(str(weights), binary=mainline)
        assert chosen.path == str(snapshot / "mtp-gem.gguf")
        assert chosen.spec_type == "draft-mtp"
        assert chosen.why == "found beside the weights on disk"

    def test_the_listing_says_what_each_build_here_would_serve(
            self, monkeypatch, tmp_path, capsys):
        """`poolhouse-models files` names the head, its warning, and the chooser's answer for
        the default build and every named build -- which `--build` a head needs, before a
        load, is the whole point of asking."""
        import poolhouse.serve.binary as binary_module

        hub = self._hub(monkeypatch, tmp_path, notes={"maker/flash-GGUF": self.FORK_ONLY})
        monkeypatch.setattr(hub, "room", lambda: 0)
        monkeypatch.setattr(hub, "on_disk", lambda: {})
        current = self._binary(tmp_path / "current")
        monkeypatch.setenv("POOLHOUSE_HOME", str(tmp_path / "poolhouse"))
        self._binary(binary_module.managed_named() / "forkname")
        monkeypatch.setattr(binary_module, "find_binary", lambda *a, **k: current)

        assert hub.main(["files", "maker/flash-GGUF"]) == 0
        out = capsys.readouterr().out
        assert "draft head shipped with it: hf:maker/flash-GGUF/MTP/mtp-flash-shared-Q8_0.gguf" in out
        assert f"  {self.FORK_ONLY}" in out
        assert "this build (mainline): hf:maker/flash-GGUF/MTP/mtp-flash-Q8_0.gguf" in out
        assert "--build forkname (fork): hf:maker/flash-GGUF/MTP/mtp-flash-shared-Q8_0.gguf" in out


class TestHeadsOnThisMachine:
    """Which draft heads a model on this machine could be served with, cheapest first."""

    def _machine(self, tmp_path, monkeypatch, names):
        import poolhouse.hub as hub

        root = tmp_path / "models"
        (root / "MTP").mkdir(parents=True)
        for name, size in names.items():
            (root / name).write_bytes(b"x" * size)
        monkeypatch.setattr(hub, "default_roots", lambda _root: [root])
        return root

    def test_a_head_is_not_offered_as_a_model_to_serve(self, tmp_path, monkeypatch):
        import poolhouse.hub as hub

        self._machine(tmp_path, monkeypatch, {"thing-Q4_K_M.gguf": 900,
                                              "mtp-thing-Q8_0.gguf": 100,
                                              "mmproj-thing-F32.gguf": 50})
        assert sorted(hub.on_disk()) == ["thing-Q4_K_M.gguf"]
        assert len(hub.on_disk(alongside=True)) == 3

    def test_the_words_that_name_the_model_survive_quantisation_and_shards(self):
        from poolhouse.hub import base_words

        assert (base_words("mtp-Quince-9.9-Flash-shared-Q8_0.gguf")
                == base_words("Quince-9.9-Flash-UD-Q4_K_XL-00001-of-00004.gguf"))
        assert base_words("eagle3-quince-oss-20b-BF16.gguf") == ("quince", "oss", "20b")

    def test_a_head_for_another_model_is_not_offered(self, tmp_path, monkeypatch):
        from poolhouse.hub import heads_for

        root = self._machine(tmp_path, monkeypatch,
                             {"quince-2b-it-qat-UD-Q4_K_XL.gguf": 900})
        (root / "other" / "MTP").mkdir(parents=True)
        (root / "other" / "MTP" / "mtp-quince-9b-it-Q8_0.gguf").write_bytes(b"x" * 100)
        assert heads_for("quince-2b-it-qat-UD-Q4_K_XL.gguf", binary="") == []

    def test_the_cheapest_head_is_offered_first_with_its_size(self, tmp_path, monkeypatch):
        from poolhouse.hub import heads_for

        root = self._machine(tmp_path, monkeypatch,
                             {"quince-9b-UD-Q4_K_XL.gguf": 9000,
                              "mtp-quince-9b-BF16.gguf": 400,
                              "mtp-quince-9b-Q4_K_M.gguf": 100,
                              "mtp-quince-9b-Q8_0.gguf": 200})
        found = heads_for(root / "quince-9b-UD-Q4_K_XL.gguf", binary="")
        assert [h.name for h in found] == ["mtp-quince-9b-Q4_K_M.gguf",
                                           "mtp-quince-9b-Q8_0.gguf",
                                           "mtp-quince-9b-BF16.gguf"]
        assert [h.bytes for h in found] == [100, 200, 400]
        assert found[0].spec_type == "draft-mtp"
        assert "100B of memory" in found[0].said()

    def test_a_head_under_mtp_is_found_beside_the_weights(self, tmp_path, monkeypatch):
        from poolhouse.hub import heads_for

        root = self._machine(tmp_path, monkeypatch,
                             {"quince-9b-UD-Q4_K_XL.gguf": 9000,
                              "MTP/mtp-quince-9b-Q8_0.gguf": 200})
        found = heads_for(root / "quince-9b-UD-Q4_K_XL.gguf", binary="")
        assert [h.name for h in found] == ["mtp-quince-9b-Q8_0.gguf"]

    def test_a_borrowing_head_is_named_for_the_build_that_loads_it(self, tmp_path,
                                                                   monkeypatch):
        import poolhouse.hub as hub

        root = self._machine(tmp_path, monkeypatch,
                             {"quince-9b-UD-Q4_K_XL.gguf": 9000,
                              "mtp-quince-9b-shared-Q4_K_M.gguf": 100,
                              "mtp-quince-9b-Q8_0.gguf": 200})
        monkeypatch.setattr(hub, "forks", lambda *a, **k: (False, ["mended"]))
        found = hub.heads_for(root / "quince-9b-UD-Q4_K_XL.gguf")
        assert [(h.name, h.build) for h in found] == [
            ("mtp-quince-9b-Q8_0.gguf", ""), ("mtp-quince-9b-shared-Q4_K_M.gguf", "mended")]
        assert "needs --build mended" in found[1].said()

    def test_a_borrowing_head_is_left_out_when_no_build_here_loads_it(self, tmp_path,
                                                                     monkeypatch):
        import poolhouse.hub as hub

        root = self._machine(tmp_path, monkeypatch,
                             {"quince-9b-UD-Q4_K_XL.gguf": 9000,
                              "mtp-quince-9b-shared-Q4_K_M.gguf": 100,
                              "mtp-quince-9b-Q8_0.gguf": 200})
        monkeypatch.setattr(hub, "forks", lambda *a, **k: (False, []))
        assert [h.name for h in hub.heads_for(root / "quince-9b-UD-Q4_K_XL.gguf")] == [
            "mtp-quince-9b-Q8_0.gguf"]

    def test_a_fork_build_takes_the_borrowing_head_as_it_stands(self, tmp_path, monkeypatch):
        import poolhouse.hub as hub

        root = self._machine(tmp_path, monkeypatch,
                             {"quince-9b-UD-Q4_K_XL.gguf": 9000,
                              "mtp-quince-9b-shared-Q4_K_M.gguf": 100})
        monkeypatch.setattr(hub, "forks", lambda *a, **k: (True, []))
        found = hub.heads_for(root / "quince-9b-UD-Q4_K_XL.gguf")
        assert [(h.name, h.build) for h in found] == [("mtp-quince-9b-shared-Q4_K_M.gguf", "")]
