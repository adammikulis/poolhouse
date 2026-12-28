"""What a model card asks for, read out of prose -- and out of the file itself."""
import json
import struct

import pytest

from poolhouse.hub import advice
from poolhouse.testing.fakehub import fake_hub
from tests.kit.hub import _fresh_draft_notes  # noqa: F401  (a fixture: autouse)


def gguf(size: int = 64) -> bytes:
    return b"GGUF" + struct.pack("<IQQ", 3, 0, 0) + b"\0" * size


def test_advice_reads_the_settings_a_card_names():
    said = """
    ## Best Practices
    ### 1. Sampling Parameters
    Use the following standardized sampling configuration across all use cases:
    * `temperature=1.0`
    * `top_p=0.95`
    * `top_k=64`
    """
    assert advice(said) == {"temperature": 1.0, "top_p": 0.95, "top_k": 64.0}


def test_advice_reads_the_several_ways_a_card_writes_them():
    assert advice('"temperature": 0.7') == {"temperature": 0.7}
    assert advice("temp: 0.6, top-k: 20") == {"temperature": 0.6, "top_k": 20.0}
    assert advice("repetition_penalty = 1.05") == {"repeat_penalty": 1.05}
    # a card that only shows a command line still reads
    assert advice("llama-server --temp 0.6 --top-k 20") == {"temperature": 0.6, "top_k": 20.0}


def test_the_first_mention_wins_inside_the_recommending_section():
    """A card names its recommendation, then shows variations of it."""
    assert advice("temperature=1.0 ... later, try temperature=0.3") == {"temperature": 1.0}


def test_the_recommending_section_is_read_before_the_rest():
    """Otherwise a card that opens by warning against a setting reads as recommending it.

    "First mention wins" is only safe once you know which part is doing the recommending.
    """
    said = """
    # Notes
    Do not use `temperature=0.0` with this model; it degenerates.

    ## Recommended sampling
    * `temperature=0.8`
    * `top_p=0.9`

    ## Troubleshooting
    If output repeats, try `temperature=1.4`.
    """
    assert advice(said) == {"temperature": 0.8, "top_p": 0.9}


def test_a_card_with_no_marked_section_falls_back_to_the_whole_document():
    assert advice("Just use temperature=0.7 and you'll be fine.") == {"temperature": 0.7}


def test_a_card_that_says_nothing_says_nothing():
    """Empty is a real answer: nobody chose, so the caller's default stands. Inventing a
    number here would be putting words in a publisher's mouth."""
    assert advice("") == {}
    assert advice("This model is good at reasoning.") == {}
    assert advice("gpt-oss supports configurable reasoning effort: low, medium, high.") == {}


def test_shards_are_totalled_into_builds(monkeypatch):
    """A large model is published in shards, one directory per quantisation. Forty lines of
    individual files answers no question anybody has -- what decides whether a model can be
    served is the total of a build, and adding those up by hand is the step this removes."""
    import poolhouse.hub as hub

    shelves = [
        ("BF16/thing-BF16-00001-of-00002.gguf", 60_000_000_000),
        ("BF16/thing-BF16-00002-of-00002.gguf", 40_000_000_000),
        ("UD-Q4_K_XL/thing-UD-Q4_K_XL-00001-of-00002.gguf", 15_000_000_000),
        ("UD-Q4_K_XL/thing-UD-Q4_K_XL-00002-of-00002.gguf", 10_000_000_000),
        ("thing-Q8_0.gguf", 30_000_000_000),
        ("mmproj-F32.gguf", 900_000_000),      # a companion, not a build
        ("MTP/mtp-thing.gguf", 1_000_000_000),
    ]
    monkeypatch.setattr(hub, "files", lambda repo, **kw: shelves)

    got = hub.builds("maker/thing-GGUF")
    assert got == [("BF16", 100_000_000_000, 2),
                   ("thing-Q8_0.gguf", 30_000_000_000, 1),
                   ("UD-Q4_K_XL", 25_000_000_000, 2)]
    assert not any(name.startswith(("mmproj", "MTP")) for name, _s, _n in got)


def test_a_subdirectory_does_not_make_something_a_companion():
    """Calling every sharded weight "alongside" buries the model under its own projector."""
    from poolhouse.hub import aside

    assert aside("UD-Q4_K_XL/thing-00001-of-00004.gguf") == 0
    assert aside("thing-Q4_K_M.gguf") == 0
    assert aside("mmproj-F32.gguf") == 1
    assert aside("MTP/mtp-thing.gguf") == 1
    assert aside("mtp-thing.gguf") == 1
    assert aside("imatrix_unsloth.gguf") == 1


def test_room_is_what_can_be_served_not_what_is_installed(monkeypatch):
    """On unified memory this is the wired limit, not the whole of RAM: a model and its KV
    cache have to fit under what Metal will wire, and `free` does not report that."""
    import poolhouse.hub as hub

    monkeypatch.setattr("poolhouse.hub.memory.sysctl_number", lambda name: 112640)
    assert hub.room() == 112640 * 1024 * 1024

    for why in (OSError, AttributeError, TypeError):   # no such value, Linux, Windows
        def refused(name, why=why):
            raise why(name)

        monkeypatch.setattr("poolhouse.hub.memory.sysctl_number", refused)
        assert hub.room() == 0, "a machine that will not say is not a machine with no memory"


def test_an_unset_wired_limit_falls_through_to_the_default_share(monkeypatch):
    """macOS reports `iogpu.wired_limit_mb` as 0 until somebody sets one, which describes
    a machine with 160G of memory, not a machine with none."""
    import poolhouse.hub as hub

    said = {"iogpu.wired_limit_mb": 0, "hw.memsize": 160 * 2**30}   # a size no Mac ships with, so the real one cannot pass for it
    monkeypatch.setattr("poolhouse.hub.memory.sysctl_number", said.__getitem__)
    assert hub.room() == int(160 * 2**30 * 0.75)


def test_reading_the_machines_memory_starts_no_process(monkeypatch):
    """Admission reads it before it starts anything, and a Mac answers from the kernel itself."""
    import subprocess
    import sys

    import poolhouse.hub as hub

    def popen(*a, **k):
        raise AssertionError("a process was started")

    monkeypatch.setattr(subprocess, "Popen", popen)
    assert (hub.machine_room() > 0) == (sys.platform == "darwin")


def test_a_listing_says_what_is_already_downloaded(monkeypatch, capsys):
    """Nothing said what was local, so 87G that was already on the disk was nearly fetched
    again. `fleet.models` had known all along; the listing just never asked."""
    import poolhouse.hub as hub

    shelves = [("UD-IQ4_XS/thing-UD-IQ4_XS-00001-of-00002.gguf", 40_000_000_000),
               ("UD-IQ4_XS/thing-UD-IQ4_XS-00002-of-00002.gguf", 46_000_000_000),
               ("BF16/thing-BF16-00001-of-00001.gguf", 300_000_000_000)]
    monkeypatch.setattr(hub, "files", lambda repo, **kw: shelves)
    monkeypatch.setattr(hub, "room", lambda: 110 * 2**30)
    monkeypatch.setattr(hub, "on_disk", lambda: {
        "thing-UD-IQ4_XS-00001-of-00002.gguf": 40_000_000_000,
        "thing-UD-IQ4_XS-00002-of-00002.gguf": 46_000_000_000})

    assert hub.main(["files", "maker/thing-GGUF"]) == 0
    said = capsys.readouterr().out
    assert "ON THIS MACHINE" in said
    # the build that is not here, and could not be served anyway, says both
    assert "TOO BIG" in said
    assert said.index("ON THIS MACHINE") > said.index("TOO BIG"), "largest first"


def test_a_lookup_table_read_from_disk_is_not_counted_against_the_room(tmp_path, monkeypatch, capsys):
    """A build whose gathered table stays on the SSD was listed "TOO BIG" while the planner served it. The header here is a real GGUF
    tensor table written by the test; a build that is not downloaded has no header to read, so it only may fit."""
    import poolhouse.hub as hub
    from tests.kit.gguf import IQ4_NL, with_tensors

    here = with_tensors(tmp_path / "thing-Q4-00001-of-00001.gguf", {"general.architecture": "qwen4exp"},
                        [("per_layer_token_embd.weight", IQ4_NL, (160, 4096))])
    table = 160 * 4096 // 32 * 18
    monkeypatch.setattr(hub, "files", lambda repo, **kw: [("Q4/thing-Q4-00001-of-00001.gguf", 1_000_000),
                                                          ("Q5/thing-Q5-00001-of-00001.gguf", 1_100_000),
                                                          ("BF16/thing-BF16-00001-of-00001.gguf", 5_000_000)])
    monkeypatch.setattr(hub, "room", lambda: 800_000)
    monkeypatch.setattr(hub, "on_disk", lambda: {here.name: 1_000_000})
    monkeypatch.setattr(hub, "weight_paths", lambda *a, **k: [here])
    assert 1_000_000 - table < 800_000 * 0.95 < 1_000_000

    assert hub.main(["files", "maker/thing-GGUF"]) == 0
    rows = {line.split()[1]: line for line in capsys.readouterr().out.splitlines() if line.split()[1:2] in (["Q4"], ["Q5"], ["BF16"])}
    assert "ON THIS MACHINE  fits (" in rows["Q4"] and "lookup table read from disk" in rows["Q4"]
    assert "may fit" in rows["Q5"] and "TOO BIG" not in rows["Q5"]
    assert "TOO BIG" in rows["BF16"]


def test_a_partly_downloaded_build_says_so(monkeypatch, capsys):
    """An interrupted fetch is not the same as having it, and looks identical on disk."""
    import poolhouse.hub as hub

    monkeypatch.setattr(hub, "files", lambda repo, **kw: [
        ("UD-IQ4_XS/thing-UD-IQ4_XS-00001-of-00003.gguf", 1),
        ("UD-IQ4_XS/thing-UD-IQ4_XS-00002-of-00003.gguf", 1),
        ("UD-IQ4_XS/thing-UD-IQ4_XS-00003-of-00003.gguf", 1)])
    monkeypatch.setattr(hub, "room", lambda: 110 * 2**30)
    monkeypatch.setattr(hub, "on_disk", lambda: {"thing-UD-IQ4_XS-00001-of-00003.gguf": 1})

    hub.main(["files", "maker/thing-GGUF"])
    said = capsys.readouterr().out
    assert "1/3 downloaded" in said and "ON THIS MACHINE" not in said


def files_rows(capsys) -> dict[str, str]:
    """`poolhouse models files maker/thing-GGUF`, one line per build."""
    import poolhouse.hub as hub

    capsys.readouterr()
    assert hub.main(["files", "maker/thing-GGUF"]) == 0
    return {line.split()[1]: line for line in capsys.readouterr().out.splitlines()
            if line.split()[1:2] and line.split()[1].startswith("thing-")}


def test_a_file_the_repository_has_since_replaced_says_so_until_it_is_fetched_again(tmp_path, monkeypatch, capsys):
    """A repository republished a build under the same name and the listing said the old bytes were on this machine. The files
    are pulled from a local Hub, which then serves another size for one build and other bytes of the same size for one shard."""
    import poolhouse.hub as hub
    from poolhouse.hub import hfstore

    repo = "maker/thing-GGUF"
    held = {"thing-Q3.gguf": gguf(300), "thing-Q4.gguf": gguf(400),
            "thing-Q5/thing-Q5-00001-of-00002.gguf": gguf(500), "thing-Q5/thing-Q5-00002-of-00002.gguf": gguf(600)}
    monkeypatch.setenv("HF_HUB_CACHE", str(tmp_path / "cache"))
    monkeypatch.setattr(hub, "room", lambda: 110 * 2**30)
    with fake_hub({repo: dict(held)}) as server:
        server.point(monkeypatch)
        for name in held:
            hub.fetch(f"hf:{repo}/{name}")
        assert all("ON THIS MACHINE" in row and "DIFFERS" not in row for row in files_rows(capsys).values())

        newer = next(n for n in range(1, 99) if server.commit(repo, n) > server.commit(repo, 0))
        server.repos[repo]["thing-Q4.gguf"] = gguf(450)
        server.repos[repo]["thing-Q5/thing-Q5-00002-of-00002.gguf"] = gguf(599) + b"\1"
        server.moved[repo] = newer
        rows = files_rows(capsys)
        assert "DIFFERS" not in rows["thing-Q3.gguf"]
        assert (f"ON THIS MACHINE, DIFFERS from the repository (thing-Q4.gguf: {len(gguf(400)):,} bytes here, "
                f"{len(gguf(450)):,} served)") in rows["thing-Q4.gguf"]
        other = "thing-Q5-00002-of-00002.gguf: same size, other content"
        if hfstore.held_digest(hub.located("thing-Q5-00002-of-00002.gguf")):
            assert f"DIFFERS from the repository (1 of 2 files; {other})" in rows["thing-Q5"]
        else:  # a cache with no links (Windows without symlinks) names no content: only sizes are compared
            assert "DIFFERS" not in rows["thing-Q5"]

        hub.fetch(f"hf:{repo}/thing-Q4.gguf")
        assert hub.located("thing-Q4.gguf").read_bytes() == gguf(450), "a bare name gets the bytes refs/main names"
        assert hub.on_disk()["thing-Q4.gguf"] == len(gguf(450))
        assert "DIFFERS" not in files_rows(capsys)["thing-Q4.gguf"]


def test_a_newer_snapshot_missing_a_shard_does_not_displace_the_complete_build(tmp_path, monkeypatch):
    import poolhouse.hub as hub
    from poolhouse.hub import hfstore

    monkeypatch.setenv("HF_HUB_CACHE", str(tmp_path))
    root = tmp_path / "models--maker--thing-GGUF"
    old, new = "a" * 40, "b" * 40
    names = [f"thing-0000{i}-of-00002.gguf" for i in (1, 2)]
    for commit, present in ((old, names), (new, names[:1])):
        for name in present:
            (root / "snapshots" / commit).mkdir(parents=True, exist_ok=True)
            (root / "snapshots" / commit / name).write_bytes(commit.encode())
    hfstore.point_ref("maker/thing-GGUF", "main", new)
    assert hub.located(names[0]).parent.name == old
    (root / "snapshots" / new / names[1]).write_bytes(new.encode())
    assert hub.located(names[0]).parent.name == new


def test_on_disk_resolves_symlinks_because_a_cache_is_made_of_them(tmp_path, monkeypatch):
    """A Hub cache is symlinks into blobs/, so `ls -l` reports 79 bytes for a 46G
    shard. Reading that as "not downloaded" is the same mistake wearing a different hat."""
    import poolhouse.hub as hub

    blob = tmp_path / "blobs" / "abc123"
    blob.parent.mkdir()
    blob.write_bytes(b"x" * 5000)
    snapshot = tmp_path / "snapshots" / "abc"
    snapshot.mkdir(parents=True)
    link = snapshot / "thing-Q4.gguf"
    link.symlink_to(blob)
    (snapshot / "thing-Q4.draft.gguf").write_bytes(b"y" * 100)
    (snapshot / "README.md").write_text("words")
    assert link.lstat().st_size < 200, "the link itself is tiny, which is the trap"

    monkeypatch.setattr(hub, "default_roots", lambda root: [tmp_path, tmp_path / "absent"])
    assert hub.on_disk() == {"thing-Q4.gguf": 5000}


def _gguf(tmp_path, joins):
    """A minimal GGUF carrying only metadata, for reading it back."""
    import struct

    out = bytearray(b"GGUF" + struct.pack("<I", 3) + struct.pack("<Q", 0)
                    + struct.pack("<Q", len(joins)))
    for key, value in joins.items():
        out += struct.pack("<Q", len(key)) + key.encode()
        out += struct.pack("<I", 6) + struct.pack("<f", value)     # 6 == float32
    where = tmp_path / "model.gguf"
    where.write_bytes(bytes(out))
    return where


def test_sampling_is_read_from_the_model_file_itself(tmp_path):
    """`general.sampling.*` is written into the GGUF, so it cannot drift from the weights
    and needs no prose parsed out of a README. Qwen3.8 carries it; many models do not."""
    from poolhouse.hub import in_gguf

    where = _gguf(tmp_path, {"general.sampling.temp": 1.0,
                             "general.sampling.top_k": 20.0,
                             "general.sampling.top_p": 0.95,
                             "general.unrelated": 7.0})
    got = in_gguf(where)
    assert set(got) == {"temperature", "top_k", "top_p"}
    assert got["temperature"] == 1.0 and got["top_k"] == 20.0
    # stored as float32, so it reads back as 0.949999988 -- compare as a number, not a string
    assert got["top_p"] == pytest.approx(0.95)


def test_a_file_with_nothing_to_say_says_nothing(tmp_path):
    from poolhouse.hub import in_gguf

    assert in_gguf(_gguf(tmp_path, {"general.file_type": 30.0})) == {}
    assert in_gguf(tmp_path / "does-not-exist.gguf") == {}
    not_a_gguf = tmp_path / "x.gguf"
    not_a_gguf.write_bytes(b"this is not a gguf at all")
    assert in_gguf(not_a_gguf) == {}


class TestFetch:
    """Downloading an `hf:` reference into poolhouse's store without serving it -- what a
    preflight calls so a download never happens inside a benchmark's timed window."""

    def test_every_shard_of_the_named_build_is_downloaded(self, monkeypatch):
        import poolhouse.hub as hub

        held = {"maker/thing-GGUF": {"thing-00001-of-00002.gguf": gguf(40),
                                     "thing-00002-of-00002.gguf": gguf(30),
                                     "mmproj-F32.gguf": gguf(9)}}
        with fake_hub({r: dict(f) for r, f in held.items()}) as server:
            server.point(monkeypatch)
            got = hub.fetch("hf:maker/thing-GGUF/thing-00001-of-00002.gguf")
        assert sorted(server.downloads) == [
            "maker/thing-GGUF/mmproj-F32.gguf",   # the projector of the same commit comes with the build
            "maker/thing-GGUF/thing-00001-of-00002.gguf",
            "maker/thing-GGUF/thing-00002-of-00002.gguf"]
        assert got.name == "thing-00001-of-00002.gguf" and got.is_file()
        assert got.with_name("thing-00002-of-00002.gguf").is_file()
        assert got.with_name("mmproj-F32.gguf").is_file()

    def test_an_unsharded_reference_downloads_just_the_one_file(self, monkeypatch):
        import poolhouse.hub as hub

        # sizes no other test of this file serves: the Hub cache keeps a blob by its digest, so a file
        # another test already brought down to this worker's cache would not be downloaded again
        with fake_hub({"maker/thing-GGUF": {"thing-Q4_K_M.gguf": gguf(41),
                                            "thing-Q8_0.gguf": gguf(51)}}) as server:
            server.point(monkeypatch)
            got = hub.fetch("hf:maker/thing-GGUF/thing-Q4_K_M.gguf")
        assert list(server.downloads) == ["maker/thing-GGUF/thing-Q4_K_M.gguf"]
        assert got.name == "thing-Q4_K_M.gguf" and got.read_bytes() == gguf(41)

    def test_a_file_the_repo_does_not_hold_names_what_it_does(self, monkeypatch):
        import poolhouse.hub as hub

        with fake_hub({"maker/thing-GGUF": {"thing-UD-Q4_K_XL.gguf": gguf(4),
                                            "mmproj-F16.gguf": gguf(1)}}) as server:
            server.point(monkeypatch)
            with pytest.raises(ValueError) as caught:
                hub.fetch("hf:maker/thing-GGUF/thing-Q4_K_M.gguf")
        assert server.downloads == {}
        assert str(caught.value) == ("maker/thing-GGUF has no thing-Q4_K_M.gguf; "
                                     "it holds thing-UD-Q4_K_XL.gguf")

    def test_a_reference_with_no_file_is_rejected(self):
        import poolhouse.hub as hub

        with pytest.raises(ValueError, match=r"hf:owner/repo/file\.gguf"):
            hub.fetch("hf:maker/thing-GGUF")


class TestLocated:
    """The one way a name becomes a model file: the bench, the serve preflight, the fleet
    and `poolhouse chat` all ask this, so it has to answer for a name copied out of
    `poolhouse models files`, a path, an `hf:` reference and a half-typed name alike."""

    def test_a_path_is_returned_expanded_and_an_hf_reference_is_not_a_local_file(self, tmp_path):
        import poolhouse.hub as hub

        here = tmp_path / "thing-Q4_K_M.gguf"
        here.write_bytes(b"x")
        assert hub.located(str(here)) == here
        assert hub.located("hf:maker/thing-GGUF/thing.gguf") is None
        assert hub.located("") is None

    def test_every_model_root_is_searched_not_only_the_hub_cache(self, tmp_path):
        import poolhouse.hub as hub

        beside = tmp_path / "models"
        beside.mkdir()
        (beside / "quince-2b-Q4_K_M.gguf").write_bytes(b"x")
        assert hub.located("quince-2b-Q4_K_M.gguf", roots=[tmp_path / "hub", beside]) \
            == beside / "quince-2b-Q4_K_M.gguf"

    def test_a_half_typed_name_matches_only_when_loose_is_asked_for(self, tmp_path):
        import poolhouse.hub as hub

        (tmp_path / "quince-2b-UD-Q4_K_XL.gguf").write_bytes(b"x")
        assert hub.located("quince", roots=[tmp_path]) is None
        assert hub.located("quince", roots=[tmp_path], loose=True) \
            == tmp_path / "quince-2b-UD-Q4_K_XL.gguf"

    def test_a_draft_head_answers_only_a_name_that_asks_for_one(self, tmp_path):
        import poolhouse.hub as hub

        (tmp_path / "quince-2b.draft.gguf").write_bytes(b"x")
        assert hub.located("quince", roots=[tmp_path], loose=True) is None
        assert hub.located("quince-2b.draft.gguf", roots=[tmp_path]) \
            == tmp_path / "quince-2b.draft.gguf"

    def test_a_file_under_min_size_is_passed_over(self, tmp_path):
        import poolhouse.hub as hub

        (tmp_path / "quince-2b.gguf").write_bytes(b"x" * 16)
        assert hub.located("quince-2b.gguf", roots=[tmp_path]) is not None
        assert hub.located("quince-2b.gguf", roots=[tmp_path], min_size=1 << 20) is None

    def test_an_exact_filename_is_found_as_the_link_whose_size_reads_through(self, tmp_path):
        import poolhouse.hub as hub

        cache = tmp_path / "hub"
        blob = cache / "models--maker--thing-GGUF" / "blobs" / "deadbeef"
        blob.parent.mkdir(parents=True)
        blob.write_bytes(b"x" * 4_000_000)
        snapshot = cache / "models--maker--thing-GGUF" / "snapshots" / "abc123"
        snapshot.mkdir(parents=True)
        (snapshot / "thing-Q4_K_M.gguf").symlink_to(blob)

        found = hub.located("thing-Q4_K_M.gguf", roots=[cache])
        # the link, by name -- what llama.cpp needs to find a sharded model's other
        # shards -- with the blob's size readable through it
        assert found == snapshot / "thing-Q4_K_M.gguf" and found.is_symlink()
        assert found.stat().st_size == blob.stat().st_size

    def test_a_shard_less_stem_finds_the_first_shard(self, tmp_path):
        import poolhouse.hub as hub

        cache = tmp_path / "hub"
        snapshot = (cache / "models--maker--big-GGUF" / "snapshots" / "abc123"
                   / "UD-Q4_K_XL")
        snapshot.mkdir(parents=True)
        for shard in ("thing-00001-of-00002.gguf", "thing-00002-of-00002.gguf"):
            (snapshot / shard).write_bytes(b"x")

        found = hub.located("thing.gguf", roots=[cache])
        assert found is not None and found.name == "thing-00001-of-00002.gguf"

    def test_a_name_that_matches_nothing_is_none_not_an_error(self, tmp_path):
        import poolhouse.hub as hub

        assert hub.located("nowhere.gguf", roots=[tmp_path]) is None
        assert hub.located("nowhere.gguf", roots=[tmp_path / "does-not-exist"]) is None


class TestPrettyName:
    def test_the_quantisation_moves_into_brackets_and_the_rest_goes(self):
        from poolhouse.hub import pretty_name

        assert pretty_name("hf:maker/thing-GGUF/UD-IQ4_XS/thing-Flash-UD-IQ4_XS-00001-of-00003.gguf") \
            == "thing-Flash (IQ4_XS)"
        assert pretty_name("gemma-4-E4B-it-qat-UD-Q4_K_XL.gguf") == "gemma-4-E4B-it-qat (Q4_K_XL)"
        assert pretty_name("gpt-oss-120b-mxfp4-00001-of-00003.gguf") == "gpt-oss-120b (mxfp4)"
        assert pretty_name("mtp-thing-Flash-shared-Q8_0.gguf") == "mtp-thing-Flash-shared (Q8_0)"
        assert pretty_name("thing-27B-UD-Q4_K_M.gguf") == "thing-27B (Q4_K_M)"
        assert pretty_name("plain-name.gguf") == "plain-name"
        assert pretty_name("") == ""

    def test_the_pages_carry_the_same_rule(self):
        """One rule, written twice: the pages cannot import Python, so the regex is copied
        and held to the Python one by the same answers under node when it is present."""
        import json
        import shutil
        import subprocess

        from poolhouse.fleet.page import COMPONENTS_DIR
        from poolhouse.graph.page import template
        from poolhouse.hub import pretty_name

        fit_model = (COMPONENTS_DIR / "fit-model.html").read_text(encoding="utf-8")
        for text in (fit_model, template()):
            assert "(?:UD-)?((?:IQ|Q)\\d(?:_[A-Z0-9]+)+|mxfp4|BF16|F16|F32)" in text
        node = shutil.which("node")
        if not node:
            pytest.skip("no node to run the page's copy")
        names = ["a/b/thing-Flash-UD-IQ4_XS-00001-of-00003.gguf", "gemma-4-E4B-it-qat-UD-Q4_K_XL.gguf",
                 "gpt-oss-120b-mxfp4-00001-of-00003.gguf", "mtp-thing-shared-Q8_0.gguf", "plain.gguf"]
        text = fit_model
        start = text.index("function prettyName")
        end = text.index("\n  }\n", start) + 4
        script = text[start:end] + "\nconsole.log(JSON.stringify(" + json.dumps(names) + ".map(prettyName)))"
        said = subprocess.run([node, "-e", script], capture_output=True, text=True, check=True).stdout
        assert json.loads(said) == [pretty_name(n) for n in names]


class TestShardsBeside:
    def test_every_shard_of_the_build_and_nothing_else(self, tmp_path):
        from poolhouse.hub import shards_beside

        for n in (1, 2, 3):
            (tmp_path / f"thing-Q4_K_M-0000{n}-of-00003.gguf").write_bytes(b"x" * n)
        (tmp_path / "other-Q4_K_M-00001-of-00002.gguf").write_bytes(b"y")
        (tmp_path / "thing-Q4_K_M.gguf").write_bytes(b"z")
        got = shards_beside(tmp_path / "thing-Q4_K_M-00001-of-00003.gguf")
        assert [p.name for p in got] == [f"thing-Q4_K_M-0000{n}-of-00003.gguf" for n in (1, 2, 3)]
        assert shards_beside(tmp_path / "thing-Q4_K_M.gguf") == [tmp_path / "thing-Q4_K_M.gguf"]


def test_an_iq_build_is_marked_as_the_slow_choice_on_a_mac_only():
    from poolhouse.hub import iq_on_metal

    assert iq_on_metal("thing-UD-IQ4_XS", platform="darwin")
    assert iq_on_metal("thing-IQ2_M.gguf", platform="darwin")
    assert not iq_on_metal("thing-UD-Q4_K_XL", platform="darwin")
    assert not iq_on_metal("thing-UD-IQ4_XS", platform="linux")
    assert not iq_on_metal("thing-UD-IQ4_XS", platform="win32")


def test_find_ranks_the_known_publishers_first_and_lists_each_repository_s_builds(monkeypatch, capsys):
    from poolhouse.serve import models_cli

    small, large = gguf(100), gguf(4000)
    repos = {"maker/thing-GGUF": {"thing-Q4_K_M.gguf": large}, "unsloth/thing-GGUF": {"thing-Q4_K_M.gguf": small, "thing-BF16.gguf": large}}
    with fake_hub(repos) as server:
        server.point(monkeypatch)
        assert models_cli.run(["find", "thing"]) == 0
        said = capsys.readouterr().out
        assert said.index("unsloth/thing-GGUF") < said.index("maker/thing-GGUF")
        assert "thing-BF16.gguf" in said and "poolhouse models files unsloth/thing-GGUF" in said
        assert models_cli.run(["find", "thing", "--prefer", "", "--max-size", str(2000 / 1e9), "--json"]) == 0
        got = json.loads(capsys.readouterr().out)
    assert [(one["id"], [build["build"] for build in one["builds"]]) for one in got] == [("unsloth/thing-GGUF", ["thing-Q4_K_M.gguf"])]
