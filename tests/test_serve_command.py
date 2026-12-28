"""The argv `LlamaServerBackend.command` builds from a `ServerSpec`: split out from ``start()`` so it is checkable with no model on disk."""

from __future__ import annotations

import pytest

from poolhouse.serve import LlamaServerBackend, ServerFailed, ServerSpec
from poolhouse.testing.fakes import fake_binary
from tests.kit.procs import executable


@pytest.fixture
def binary(tmp_path):
    """A file standing in for llama-server, printing no help, so ``command()`` can
    resolve a path and the flag check has no opinion."""
    return fake_binary(tmp_path, help_text="")


@pytest.fixture
def gguf(tmp_path):
    path = tmp_path / "model.gguf"
    path.write_bytes(b"GGUF" + b"\x00" * 64)
    return path


class TestCommand:
    def test_uses_long_flags_only(self, binary, gguf):
        """Short forms are ambiguous across llama-server versions -- `-a` is `--alias`,
        so a stale short flag misconfigures silently instead of erroring."""
        argv = LlamaServerBackend(binary=binary).command(ServerSpec(context=4096, model=gguf, port=1234))
        assert "--host" in argv and "--port" in argv
        assert "-a" not in argv and "-p" not in argv
        assert argv[argv.index("--port") + 1] == "1234"

    def test_binds_loopback_not_all_interfaces(self, binary, gguf):
        """A local model server on 0.0.0.0 is an unauthenticated inference endpoint on
        every network the machine is attached to."""
        argv = LlamaServerBackend(binary=binary).command(ServerSpec(context=4096, model=gguf))
        assert argv[argv.index("--host") + 1] == "127.0.0.1"

    def test_hf_reference_is_refused_rather_than_downloaded_by_the_server(self, binary):
        """llama-server is handed paths only; the reference is fetched through `poolhouse.hub`."""
        with pytest.raises(ServerFailed, match="must be fetched before serving"):
            LlamaServerBackend(binary=binary).command(
                ServerSpec(context=4096, model="hf:owner/repo/weights-Q4_K_M.gguf"))

    def test_hf_reference_without_a_file_is_refused_too(self, binary):
        with pytest.raises(ServerFailed, match="must be fetched before serving"):
            LlamaServerBackend(binary=binary).command(ServerSpec(context=4096, model="hf:owner/repo"))

    def test_a_download_flag_in_the_extra_arguments_is_refused(self, binary, gguf):
        for flag in ("-hf", "--hf-repo", "-hfd", "--model-url", "--mmproj-url=http://x/y.gguf"):
            with pytest.raises(ServerFailed, match="is not a flag Poolhouse passes"):
                LlamaServerBackend(binary=binary).command(
                    ServerSpec(context=4096, model=gguf, extra_args=(flag, "owner/repo")))

    def test_malformed_hf_reference_is_rejected(self, binary):
        with pytest.raises(ServerFailed, match="malformed HF reference"):
            LlamaServerBackend(binary=binary).command(ServerSpec(context=4096, model="hf:justowner"))

    def test_embedding_mode_drops_the_chat_template(self, binary, gguf):
        """An embedding server has no chat turn to template."""
        argv = LlamaServerBackend(binary=binary).command(
            ServerSpec(context=4096, model=gguf, embedding=True)
        )
        assert "--embeddings" in argv
        assert "--jinja" not in argv

    def test_extra_args_land_last_so_they_can_override(self, binary, gguf):
        argv = LlamaServerBackend(binary=binary).command(
            ServerSpec(context=4096, model=gguf, extra_args=("--cache-reuse", "256"))
        )
        assert argv[-2:] == ["--cache-reuse", "256"]


class TestDrafting:
    """A small model guesses ahead and the large one checks the guesses in one pass.

    The flags are not the main model's: `-hfd` takes owner/repo[:quant] as one argument,
    where the model itself takes `--hf-repo` and `--hf-file` separately. Getting that wrong
    is a server that starts without a draft and is simply slower, which nothing reports.
    """

    def backend(self, tmp_path):
        return LlamaServerBackend(binary=executable(tmp_path / "llama-server"))

    def test_a_local_draft_is_passed_as_a_path(self, tmp_path):
        argv = self.backend(tmp_path).command(
            ServerSpec(context=4096, model=tmp_path / "big.gguf", draft=tmp_path / "small.gguf"))
        assert "-md" in argv and argv[argv.index("-md") + 1].endswith("small.gguf")

    def test_a_draft_named_by_reference_is_refused_until_it_is_fetched(self, tmp_path):
        """Neither a repository (`-hfd`) nor a file reference reaches llama-server: both are fetched
        through `poolhouse.hub` first (`LlamaServerBackend.resolved_draft`) and served by path."""
        for draft in ("hf:unsloth/gemma-4-E2B-it-qat-GGUF", "hf:unsloth/gemma-4-E2B-it-qat-GGUF/small.gguf"):
            with pytest.raises(ServerFailed, match="must be fetched before serving"):
                self.backend(tmp_path).command(ServerSpec(context=4096, 
                    model=tmp_path / "big.gguf", draft=draft))
        argv = self.backend(tmp_path).command(ServerSpec(context=4096, 
            model=tmp_path / "big.gguf", draft=tmp_path / "small.gguf"))
        assert "-hfd" not in argv and "-md" in argv

    def test_no_draft_asks_for_none(self, tmp_path):
        argv = self.backend(tmp_path).command(ServerSpec(context=4096, model=tmp_path / "big.gguf"))
        assert "-md" not in argv and "-hfd" not in argv

    def test_a_malformed_reference_says_so_rather_than_serving_without_it(self, tmp_path):
        with pytest.raises(ServerFailed, match="malformed HF reference"):
            self.backend(tmp_path).command(ServerSpec(context=4096, model="m.gguf", draft="hf:onlyowner"))


def test_a_projector_reference_is_refused_and_a_path_stays_a_path(binary):
    """`--mmproj` takes a file on disk: a reference is fetched through `poolhouse.hub` first,
    never turned into a URL for llama-server to download from `main`."""
    backend = LlamaServerBackend(binary=binary)

    with pytest.raises(ServerFailed, match=r"projector.*must be fetched before serving"):
        backend.command(ServerSpec(context=4096, model="/m/w.gguf", port=1,
                                   mmproj="hf:maker/thing-GGUF/mmproj-F32.gguf"))

    argv = backend.command(ServerSpec(context=4096, model="/m/w.gguf", port=1, mmproj="/m/mmproj-F32.gguf"))
    assert "--mmproj-url" not in argv
    assert argv[argv.index("--mmproj") + 1] == "/m/mmproj-F32.gguf"

    assert "--mmproj" not in backend.command(ServerSpec(context=4096, model="/m/w.gguf", port=1))


def test_the_speculative_knobs_reach_the_command_line_and_stay_off_until_asked(binary):
    """`--spec-type` defaults to `none` on the server. An n-gram kind needs no second model,
    proposing tokens already seen in the prompt -- which is what suits work that copies from
    its context, and costs no weights and no memory where a draft head costs both."""
    backend = LlamaServerBackend(binary=binary)

    bare = backend.command(ServerSpec(context=4096, model="/m/w.gguf", port=1))
    for flag in ("--spec-type", "--spec-draft-n-max", "--spec-ngram-mod-n-min",
                 "--spec-draft-ngl"):
        assert flag not in bare, f"{flag} should not appear unless asked for"

    argv = backend.command(ServerSpec(context=4096, 
        model="/m/w.gguf", port=1, spec_type="ngram-mod", spec_draft_max=5,
        spec_draft_min=1, spec_ngram_min=32, spec_ngram_max=64, spec_draft_ngl=99))
    pairs = dict(zip(argv, argv[1:], strict=False))
    assert pairs["--spec-type"] == "ngram-mod"
    assert pairs["--spec-draft-n-max"] == "5" and pairs["--spec-draft-n-min"] == "1"
    assert pairs["--spec-ngram-mod-n-min"] == "32" and pairs["--spec-ngram-mod-n-max"] == "64"
    # a draft left on the CPU is slower than the model it guesses for, which is a loss
    assert pairs["--spec-draft-ngl"] == "99"

    # zero is a choice and must survive, where None means "leave the server's default"
    assert "--spec-draft-n-min" in backend.command(
        ServerSpec(context=4096, model="/m/w.gguf", port=1, spec_draft_min=0))


def test_the_lookup_cache_reaches_the_command_line(binary):
    """Only the ngram-cache kind keeps a table on disk. The other n-gram kinds look up the
    prompt they already hold and store nothing, which is why none of this is set by default."""
    backend = LlamaServerBackend(binary=binary)
    bare = backend.command(ServerSpec(context=4096, model="/m/w.gguf", port=1, spec_type="ngram-simple"))
    assert "--lookup-cache-dynamic" not in bare and "--lookup-cache-static" not in bare

    argv = backend.command(ServerSpec(context=4096, model="/m/w.gguf", port=1, spec_type="ngram-cache",
                                      lookup_static="/c/seed.bin",
                                      lookup_dynamic="/c/learnt.bin"))
    pairs = dict(zip(argv, argv[1:], strict=False))
    assert pairs["--lookup-cache-static"] == "/c/seed.bin"
    assert pairs["--lookup-cache-dynamic"] == "/c/learnt.bin"


def test_tensors_can_be_kept_off_the_gpu_by_pattern(binary):
    """Qwen3.8-Flash-Next's N-gram Embedding is 51B of lookup table whose addresses are known
    in advance, meant to sit in host memory and be prefetched rather than hold GPU. Naming
    its tensors is how that is arranged -- and it is a different thing from n-gram
    *speculation*, which is a decoding trick and touches no weights at all."""
    backend = LlamaServerBackend(binary=binary)
    bare = backend.command(ServerSpec(context=4096, model="/m/w.gguf", port=1))
    assert "--override-tensor" not in bare and "--cpu-moe" not in bare

    argv = backend.command(ServerSpec(context=4096, model="/m/w.gguf", port=1,
                                      override_tensor=("ngram.*=CPU", "blk.0.*=CPU"),
                                      n_cpu_moe=12))
    assert argv.count("--override-tensor") == 2
    assert argv[argv.index("--override-tensor") + 1] == "ngram.*=CPU"
    assert argv[argv.index("--n-cpu-moe") + 1] == "12"

    assert "--cpu-moe" in backend.command(
        ServerSpec(context=4096, model="/m/w.gguf", port=1, cpu_moe=True))


def test_the_serving_knobs_that_shorten_a_run(binary):
    """A benchmark sends the same system prompt and tool schemas ahead of every question, so
    the prefix is reprocessed twenty or thirty times a run without --cache-reuse. Reusing it
    is free: the tokens are identical, so the cache is valid.

    `--kv-unified-per-slot` says the per-slot context directly. The alternative is a total
    divided by the slot count, done at the call site, which was got wrong here once: a model
    served at 8k per slot against everything else at 32k, and the only thing that said so
    was the table printing the context on every line."""
    backend = LlamaServerBackend(binary=binary)
    bare = backend.command(ServerSpec(context=4096, model="/m/w.gguf", port=1))
    for flag in ("--cache-reuse", "--no-warmup", "--kv-unified-per-slot"):
        assert flag not in bare, f"{flag} must be asked for, not assumed"

    argv = backend.command(ServerSpec(model="/m/w.gguf", port=1, cache_reuse=256,
                                      warmup=False, context_per_slot=32768))
    pairs = dict(zip(argv, argv[1:], strict=False))
    assert pairs["--cache-reuse"] == "256"
    assert pairs["--kv-unified-per-slot"] == "32768"
    assert "--no-warmup" in argv

    # warmup on is the server's own default and passes no flag either way
    assert "--no-warmup" not in backend.command(
        ServerSpec(context=4096, model="/m/w.gguf", port=1, warmup=True))
    # zero is a choice: reuse nothing, which is not the same as leaving it unset
    assert "--cache-reuse" in backend.command(
        ServerSpec(context=4096, model="/m/w.gguf", port=1, cache_reuse=0))


def test_one_slot_says_so_rather_than_leaving_it_to_the_server(binary):
    """llama-server's own --parallel default is -1, auto, which picked 4 on a 128 GB Mac."""
    argv = LlamaServerBackend(binary=binary).command(
        ServerSpec(model="model.gguf", port=8080, context=32768))
    assert "-np" in argv and argv[argv.index("-np") + 1] == "1"

    four = LlamaServerBackend(binary=binary).command(
        ServerSpec(model="model.gguf", port=8080, context=32768, parallel=4))
    assert four[four.index("-np") + 1] == "4"
