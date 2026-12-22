"""What a model file is made of, and what of it a machine must hold: ``fit --tensors``, admission and a measured record.

Every file is a real GGUF header written into ``tmp_path`` (``tests/kit/gguf.py``). No model is served and no GPU is touched.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from poolhouse.serve import measuring, tensors as tensors_mod
from poolhouse.serve.fit import Fit, records
from tests.kit.fit import GIB, MIB, run_fit
from tests.kit.gguf import Q4_K, TENSORS, lookup_model, with_tensors
from tests.kit.loadlogs import WEIGHTS_LOG

pytest_plugins = ["tests.kit.fit_fixtures"]
pytestmark = pytest.mark.usefixtures("shipped")


class TestWhatTheFileIsMadeOf:
    """`fit --tensors`: the GGUF header's own tensor table, over a file written here.

    No model on this machine is read. The fixture is a real GGUF -- `write_gguf`'s header
    with a real tensor table appended -- holding one of each shape that matters, including
    a gathered lookup table of the kind that is 26% of Flash-Next.
    """

    def model(self, tmp_path: Path, name: str = "marrowgate-A3B-UD-Q4_K_XL.gguf") -> Path:
        return with_tensors(tmp_path / name,
                            {"general.architecture": "qwen4exp",
                             "qwen4exp.block_count": 4,
                             "qwen4exp.ple.ngram_size": 3},
                            TENSORS)

    def test_every_tensor_is_sized_the_way_ggml_sizes_it(self, tmp_path):
        """Elements over the block size, times the bytes a block takes -- ggml_nbytes'
        own arithmetic. IQ4_NL is 32 values in 18 bytes, Q8_0 is 32 in 34, Q4_K is 256 in
        144. Mutation: use a bytes-per-element float, and a K-quant is off by a scale
        block that the header never mentions.
        """
        found = {one.name: one for one in tensors_mod.tensors_of(self.model(tmp_path))}
        assert found["per_layer_token_embd.weight"].bytes == 160 * 4096 // 32 * 18
        assert found["blk.0.ffn_down_exps.weight"].bytes == 256 * 128 * 4 // 32 * 34
        assert found["blk.0.attn_q.weight"].bytes == 256 * 256 // 256 * 144
        assert found["token_embd.weight"].bytes == 256 * 512 * 2
        assert found["output_norm.weight"].bytes == 256 * 4
        assert found["per_layer_token_embd.weight"].type == "iq4_nl"
        assert found["per_layer_token_embd.weight"].shape == (160, 4096)

    def test_they_come_back_largest_first(self, tmp_path):
        """The listing exists to answer "what is the 15.7G of", and that question is
        answered by the top of the list. Mutation: header order, which is alphabetical-ish
        and says nothing."""
        found = tensors_mod.tensors_of(self.model(tmp_path))
        assert found[0].name == "per_layer_token_embd.weight"
        assert [one.bytes for one in found] == sorted(
            (one.bytes for one in found), reverse=True)

    def test_a_gathered_table_is_told_apart_from_an_expert_and_from_attention(self,
                                                                             tmp_path):
        """The one grouping that predicts residency: a table is paged a row at a time and
        an expert is not. Mutation: group by name prefix, and `per_layer_token_embd` is
        just another embedding."""
        roles = {one.name: one.role for one in tensors_mod.tensors_of(self.model(tmp_path))}
        assert roles["per_layer_token_embd.weight"] == "table"
        assert roles["blk.0.ffn_down_exps.weight"] == "experts"
        assert roles["blk.0.attn_q.weight"] == "attention"
        assert roles["token_embd.weight"] == "embedding"
        assert roles["output_norm.weight"] == "other"

    def test_the_totals_per_type_add_up_to_the_file(self, tmp_path):
        found = tensors_mod.tensors_of(self.model(tmp_path))
        by_type = dict((name, size) for name, _n, size in tensors_mod.totals_by_type(found))
        assert by_type["iq4_nl"] == 160 * 4096 // 32 * 18
        assert sum(by_type.values()) == sum(one.bytes for one in found)

    def test_the_table_bytes_are_what_a_record_carries(self, tmp_path):
        """`Fit.table_bytes` is an upper bound on how far a resident figure can still
        climb. Mutation: count the ordinary token embedding too, and the bound is wrong in
        the direction that matters."""
        assert tensors_mod.table_bytes(self.model(tmp_path)) == 160 * 4096 // 32 * 18

    def test_the_memory_estimate_leaves_the_gathered_table_on_the_ssd(self, tmp_path):
        """What must fit under the wired limit is the file less its n-gram table, which is
        mmapped and paged a row at a time. Mutation: pass the whole file size as the
        weights, and `poolhouse-serve memory --for` asks for the 26.8G table to be wired.
        """
        from poolhouse.serve import estimate as est_mod
        from poolhouse.serve.weights import resident_of
        path = self.model(tmp_path)
        table = 160 * 4096 // 32 * 18
        with path.open("ab") as f:  # the tensor data the header declares, so the file is as big as it says
            f.write(bytes(table + 4096))
        assert tensors_mod.table_bytes(path) == table
        assert resident_of(path) == path.stat().st_size - table > 0
        weights = est_mod.estimate(path, context=4096).weights_bytes
        assert weights == path.stat().st_size - table

    def test_a_model_with_no_table_is_estimated_at_its_file_size(self, tmp_path):
        from poolhouse.serve.weights import resident_of
        plain = with_tensors(tmp_path / "plain-8B-Q4_K_M.gguf",
                             {"general.architecture": "llama", "llama.block_count": 4},
                             [("blk.0.attn_q.weight", Q4_K, (256, 256))])
        assert resident_of(plain) == plain.stat().st_size

    def test_a_file_that_is_not_a_gguf_costs_a_record_nothing(self, tmp_path):
        """A record is worth writing without this number. Mutation: raise, and `--measure`
        dies on a model whose header this cannot read."""
        broken = tmp_path / "notagguf.gguf"
        broken.write_bytes(b"nope")
        assert tensors_mod.table_bytes(broken) == 0
        with pytest.raises(ValueError, match="not a GGUF file"):
            tensors_mod.tensors_of(broken)

    def test_every_shard_of_a_sharded_model_is_summed(self, tmp_path):
        """Flash-Next is four files and the question is about all four. Mutation: read the
        first shard, and three quarters of the answer is missing."""
        first = with_tensors(tmp_path / "cragmoor-400B-Q4_K_M-00001-of-00002.gguf",
                             {"general.architecture": "llama"},
                             [("blk.0.attn_q.weight", Q4_K, (256, 256))])
        with_tensors(tmp_path / "cragmoor-400B-Q4_K_M-00002-of-00002.gguf",
                     {"general.architecture": "llama"},
                     [("blk.1.attn_q.weight", Q4_K, (256, 256))])
        assert len(tensors_mod.tensors_of(first)) == 2

    def test_the_listing_names_the_table_the_types_and_the_roles(self, tmp_path):
        text = tensors_mod.render_tensors(self.model(tmp_path))
        assert "per_layer_token_embd.weight" in text
        assert "<- gathered table" in text
        assert "iq4_nl" in text and "q8_0" in text
        assert "experts" in text and "attention" in text
        assert "(160, 4,096)" in text


class TestAdmissionHoldsWhatTheServerHolds:
    """Every check that asks "does it fit" counts the file less its gathered table.

    The model is a real GGUF header with a table that is most of the file, so a file that
    is bigger than the room can still be one the machine holds. Nothing is served.
    """

    ROOM = 2 * GIB
    ROWS = 40_000_000  # 3.35 GiB of IQ4_NL table, against a 2 GiB room

    @pytest.fixture(autouse=True)
    def _a_build_that_reads_llama(self, monkeypatch):
        import poolhouse.setup as setup_module

        monkeypatch.setattr(setup_module, "_arches", lambda binary: {"llama"})

    def asked(self, tmp_path: Path, name: str = "marrowgate-A3B-UD-IQ2_XS.gguf") -> tuple[Path, int]:
        return lookup_model(tmp_path, name, table_rows=self.ROWS, other=64 * MIB)

    def preflight(self, tmp_path: Path, path: Path, fits: list[Fit]):
        from conftest import LLAMA_SERVER_HELP, fake_binary

        from poolhouse.serve.backend import ServerSpec
        from poolhouse.serve.preflight import Preflight

        binary = fake_binary(tmp_path, help_text=LLAMA_SERVER_HELP)
        return Preflight(ServerSpec(model=path, context=4096), binary=binary,
                         limit_bytes=self.ROOM, fits=lambda: fits)

    def test_a_file_bigger_than_the_room_is_admitted_when_its_table_is_what_overflows(self, tmp_path):
        """Mutation: count the whole file as weights, and `up` refuses a model whose
        26.8G table is paged from the SSD and never wired."""
        path, table = self.asked(tmp_path)
        assert path.stat().st_size > self.ROOM > path.stat().st_size - table
        report = self.preflight(tmp_path, path, [])
        fit = next(c for c in report.checks if c.name == "fit")
        assert fit.ok, fit.detail
        assert report.weights_bytes == path.stat().st_size - table
        assert "lookup table paged from disk" in next(c for c in report.checks
                                                     if c.name == "shards").detail

    def test_a_measurement_of_another_quantisation_is_not_charged_at_its_size(self, tmp_path):
        """The IQ4_XS record loaded 90G and the IQ2_XS file is 44G less a table: the cache
        costs come across and the weights are read off the file asked about. Mutation:
        transfer the record unscaled, and the smaller file is charged the larger one's 90G.
        """
        from poolhouse.units import human_bytes

        path, table = self.asked(tmp_path)
        donor = Fit(model="marrowgate-A3B-UD-IQ4_XS-00001-of-00003.gguf", weights=90 * GIB,
                    per_token=26_112, per_seq=64 * MIB, compute=512 * MIB, cache_type="q8_0")
        report = self.preflight(tmp_path, path, [donor])
        found = next(c for c in report.checks if c.name == "fit (measured)")
        held = path.stat().st_size - table + 512 * MIB
        assert found.ok, found.detail
        assert f"loaded {human_bytes(held)}" in found.detail

    def test_the_cache_costs_come_across_and_the_weights_are_the_files_asked_about(self, tmp_path):
        from poolhouse.fleet.plan import fit_for

        path, table = self.asked(tmp_path)
        donor = Fit(model="marrowgate-A3B-UD-IQ4_XS-00001-of-00003.gguf", weights=90 * GIB,
                    weights_gpu=80 * GIB, weights_resident=81 * GIB, per_token=26_112,
                    per_seq=64 * MIB, compute=512 * MIB, cache_type="q8_0")
        got = fit_for(str(path), [donor], cache_type="q8_0")
        assert got is not None
        assert (got.per_token, got.per_seq, got.compute) == (26_112, 64 * MIB, 512 * MIB)
        assert got.weights == path.stat().st_size and got.table_bytes == table
        assert got.loaded() == path.stat().st_size - table + 512 * MIB

    def test_a_smaller_quantisation_is_not_trusted_for_a_larger_file(self, tmp_path):
        """The direction that admits what does not fit. Mutation: transfer unscaled, and a
        3 GiB file is charged the 1 GiB the smaller one loaded."""
        import os

        from poolhouse.fleet.plan import fit_for

        big = with_tensors(tmp_path / "marrowgate-A3B-UD-Q8_0.gguf",
                           {"general.architecture": "llama"},
                           [("blk.0.attn_q.weight", Q4_K, (256, 256))])
        os.truncate(big, 3 * GIB)
        donor = Fit(model="marrowgate-A3B-UD-IQ2_XS.gguf", weights=GIB, weights_resident=GIB,
                    per_token=1024, compute=0, cache_type="q8_0")
        assert fit_for(str(big), [donor], cache_type="q8_0").loaded() == 3 * GIB

    def test_a_record_for_the_same_file_is_taken_as_measured(self, tmp_path):
        from poolhouse.fleet.plan import fit_for

        path, _ = self.asked(tmp_path)
        own = Fit(model=path.name, weights=path.stat().st_size, weights_resident=GIB,
                  compute=0, cache_type="q8_0")
        assert fit_for(str(path), [own], cache_type="q8_0") is own

    def test_a_quantisation_that_is_not_on_this_machine_is_planned_from_the_record_as_it_is(self):
        """A planner places a model on a machine that is not this one, and nothing here can
        size that file to correct the record by."""
        from poolhouse.fleet.plan import fit_for

        donor = Fit(model="marrowgate-A3B-UD-IQ4_XS-00001-of-00003.gguf", weights=90 * GIB,
                    per_token=26_112, cache_type="q8_0")
        assert fit_for("marrowgate-A3B-UD-Q2_K_L.gguf", [donor], cache_type="q8_0") is donor

    def test_a_record_with_no_resident_figure_leaves_the_table_out_of_the_files(self):
        """A table is an upper bound on drift, not a load cost. Mutation: fall back to the
        file size, and a record measured before `weights_resident` charges the table."""
        from dataclasses import replace

        fit = Fit(model="m", weights=10 * GIB, draft=GIB, table_bytes=4 * GIB, compute=GIB)
        assert fit.loaded() == 8 * GIB
        assert replace(fit, weights_gpu=6 * GIB).loaded() == 7 * GIB
        assert replace(fit, weights_gpu=6 * GIB, weights_resident=5 * GIB).loaded() == 6 * GIB

    def test_the_lease_is_for_what_is_held(self, tmp_path):
        """The broker's memory lease, and so the wait for room. Mutation: size it by the
        file, and a model whose table is paged waits on memory it never takes."""
        from poolhouse.serve import admission
        from poolhouse.serve.backend import ServerSpec

        path, table = self.asked(tmp_path)
        need = admission.estimate_bytes(ServerSpec(model=path, context=4096))
        assert path.stat().st_size - table <= need < table

    def test_a_fleet_estimate_is_for_what_is_held(self, tmp_path):
        from conftest import LLAMA_SERVER_HELP, fake_binary

        from poolhouse.fleet.sizing import estimate

        path, table = self.asked(tmp_path)
        binary = fake_binary(tmp_path, help_text=LLAMA_SERVER_HELP)
        assert estimate(str(path), context=4096, draft="", binary=str(binary)) < table

    def test_a_candidate_is_rated_by_what_it_holds(self, tmp_path):
        """Mutation: rate the file, and a 13G model that holds 1G is red on a 12G machine."""
        from poolhouse.hub.probe import MachineMemory
        from poolhouse.serve.suggest import Candidate, suggest_model

        path, _ = lookup_model(tmp_path, "marrowgate-A3B-UD-IQ2_XS.gguf",
                               table_rows=143_165_576, other=GIB)
        machine = MachineMemory(16 * GIB, 11 * GIB, True, 12 * GIB, (), "Darwin")
        assert path.stat().st_size > 12 * GIB
        [row] = suggest_model([Candidate(path.name, path.stat().st_size, 0, "IQ2_XS", "llama",
                                         8192, "", path)], machine)
        assert row.verdict == "green"


class TestTheTensorsFlag:
    def test_it_reads_the_header_and_prints_what_the_file_is_made_of(self, tmp_path,
                                                                     capsys):
        """No server, no lease, no GPU: `--tensors` is a header read and nothing else.

        Mutation: route it through a measurement, and the one command that answers "what
        is the missing 15.7G" needs the model served to answer it.
        """
        model = with_tensors(tmp_path / "marrowgate-A3B-UD-Q4_K_XL.gguf",
                             {"general.architecture": "qwen4exp"},
                             TENSORS)
        assert run_fit(str(model), "--tensors") == 0
        out = capsys.readouterr().out
        assert "per_layer_token_embd.weight" in out
        assert "gathered lookup table" in out

    def test_it_needs_a_model(self, capsys):
        assert run_fit("--tensors") == 2
        assert "needs a model" in capsys.readouterr().err

    def test_a_file_it_cannot_read_is_refused_by_name(self, tmp_path, capsys):
        broken = tmp_path / "notagguf.gguf"
        broken.write_bytes(b"nope")
        assert run_fit(str(broken), "--tensors") == 2
        assert "cannot read" in capsys.readouterr().err


class TestMeasuringRecordsWhereItWent:
    def test_a_measurement_records_the_split_and_the_table(self, room, tmp_path, monkeypatch, capsys, shipped):
        """The whole path with the serving faked: the log's buffer lines become the
        record's `weights_gpu`, and the file's own header becomes its `table_bytes`.

        Mutation: record the file size as the GPU figure, and the intercept is back to
        being the number that was never right.
        """
        model = with_tensors(tmp_path / "thornfield-8B-Q4_K_M.gguf",
                             {"general.architecture": "llama"},
                             TENSORS)
        room(24)
        monkeypatch.setattr(measuring, "_load_log", lambda spec, **_: WEIGHTS_LOG)

        assert run_fit(str(model), "--measure", "--context", "32768") == 0
        [row] = records()
        assert row.weights_gpu == 4096 * MIB
        assert row.weights_cpu == 1024 * MIB
        assert row.table_bytes == 160 * 4096 // 32 * 18
        assert "2 of 32 layers past --n-gpu-layers" in row.cpu_tensors
        assert "mapped on the CPU" in capsys.readouterr().out

    def test_a_resident_peak_from_a_real_run_can_be_recorded_with_it(self,
                                                                     room, tmp_path, monkeypatch, capsys, shipped):
        """`--resident-peak` is the only number here that a load cannot produce, because a
        gathered table only becomes resident as it is walked.

        Mutation: ignore the flag, and the measured fact is silently dropped.
        """
        model = with_tensors(tmp_path / "thornfield-8B-Q4_K_M.gguf",
                             {"general.architecture": "llama"},
                             TENSORS)
        room(24)
        monkeypatch.setattr(measuring, "_load_log", lambda spec, **_: WEIGHTS_LOG)

        held = 32768 * (1024 * MIB // 32768)
        assert run_fit(str(model), "--measure", "--context", "32768",
                         "--resident-peak", str(6 * GIB + 304 * MIB + held),
                         "--resident-after", "100") == 0
        [row] = records()
        assert row.weights_resident == 6 * GIB
        assert row.resident_after == 100
        assert row.loaded() == 6 * GIB + 304 * MIB
        assert "resident after 100 questions" in capsys.readouterr().out
