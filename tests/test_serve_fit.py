"""How many people fit on one machine, from what llama.cpp said it allocated.

Everything here is a fake load log written into ``tmp_path``. No model is served, no GPU is touched, nothing under
``~/.poolhouse`` or ``~/.cache`` is read or written -- the file the records live in is pointed at ``tmp_path`` by the
``shipped`` fixture of ``tests/kit/fit_fixtures.py``.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from poolhouse.serve import fit as fit_mod, loadlog, measuring
from poolhouse.serve.fit import Fit, parse_room, records, render
from poolhouse.serve.loadlog import Measured, parse_load_log
from tests.kit.fit import GIB, MIB, keep, run_fit
from tests.kit.gguf import write_gguf
from tests.kit.loadlogs import DENSE_LOG, ISWA_LOG, WEIGHTS_LOG

pytest_plugins = ["tests.kit.fit_fixtures"]
pytestmark = pytest.mark.usefixtures("shipped")


class TestWhoFits:
    """The arithmetic, over numbers chosen so it can be done in one's head."""

    def one(self, **over) -> Fit:
        base = dict(model="thornfield-8B-Q4_K_M.gguf", weights=5 * GIB, draft=0,
                    room=24 * GIB, per_token=32768, per_seq=0, compute=GIB)
        return Fit(**{**base, **over})

    def test_free_is_the_room_less_the_weights_the_draft_and_the_compute(self):
        assert self.one().free() == 18 * GIB
        assert self.one(draft=2 * GIB).free() == 16 * GIB

    def test_a_model_that_does_not_fit_at_all_has_no_room_for_anyone(self):
        """Never a negative free(), and never a negative user count out of it."""
        cramped = self.one(room=2 * GIB)
        assert cramped.free() == 0
        assert cramped.users(4096) == 0
        assert cramped.longest(1) == 0

    def test_users_is_the_free_room_divided_by_what_one_user_costs(self):
        """32 KiB a token at 32768 tokens is 1 GiB each, so 18 GiB holds eighteen of them.

        Mutation: divide by per_token alone, ignoring the fixed per-sequence cost.
        """
        fit = self.one()
        assert fit.cost(32768) == GIB
        assert fit.users(32768) == 18
        assert fit.users(65536) == 9
        assert fit.users(4096) == 144

    def test_a_fixed_per_sequence_cost_is_charged_once_per_user_not_once_per_token(self):
        """A user at 32768 tokens costs 1 GiB of cache plus 2 GiB of window and state, so
        six fit where eighteen did. Mutation: multiply per_seq by the context."""
        fit = self.one(per_seq=2 * GIB)
        assert fit.cost(32768) == 3 * GIB
        assert fit.users(32768) == 6

    def test_longest_is_the_same_question_solved_for_the_context(self):
        """One user gets all 18 GiB: 18 GiB / 32 KiB is 589,824 tokens. Two get half each.

        Mutation: forget to subtract the per-sequence cost before dividing.
        """
        fit = self.one()
        assert fit.longest(1) == 18 * GIB // 32768 == 589824
        assert fit.longest(2) == 294912
        assert fit.users(fit.longest(2)) == 2

        withstate = self.one(per_seq=2 * GIB)
        assert withstate.longest(1) == (18 * GIB - 2 * GIB) // 32768

    def test_a_model_whose_cache_costs_nothing_per_token_has_no_longest_context(self):
        """per_token 0 is an unmeasured model, not a machine of infinite context."""
        assert self.one(per_token=0).longest(1) == 0

    def test_at_room_asks_the_same_measurement_about_a_different_machine(self):
        """A 24 GB card asked about from a 96 GB laptop. Mutation: re-measure, or ignore it."""
        bigger = self.one(room=96 * GIB)
        assert bigger.at_room(24 * GIB).users(32768) == self.one().users(32768)
        assert bigger.at_room(24 * GIB).room == 24 * GIB


class TestTheSourceOfTruth:
    def write(self, path: Path, rows: list[dict]) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(rows), encoding="utf-8")
        return path

    def test_a_local_measurement_replaces_the_shipped_one_with_the_same_key(self, tmp_path,
                                                                           shipped):
        """A machine that measured a model again means the newer number, not both.

        Mutation: concatenate the two files, and a listing shows one model twice with two
        different answers and no way to choose.
        """
        shipped = shipped
        self.write(shipped, [
            Fit(model="thornfield-8B-Q4_K_M.gguf", per_token=32768, room=GIB).as_dict(),
            Fit(model="marrowgate-A3B-UD-Q4_K_XL.gguf", per_token=12288).as_dict()])
        self.write(fit_mod.local_file(), [
            Fit(model="thornfield-8B-Q4_K_M.gguf", per_token=99, room=GIB).as_dict()])

        got = {row.model: row for row in records()}
        assert set(got) == {"thornfield-8B-Q4_K_M.gguf", "marrowgate-A3B-UD-Q4_K_XL.gguf"}
        assert got["thornfield-8B-Q4_K_M.gguf"].per_token == 99

    def test_the_same_model_at_two_cache_types_is_two_records(self, shipped):
        """The key is the model, the cache type and the speculation kind: q8_0 halves the
        per-token cost, and that is a different fact about the same weights."""
        self.write(shipped, [
            Fit(model="thornfield-8B-Q4_K_M.gguf", cache_type="f16", per_token=32768).as_dict(),
            Fit(model="thornfield-8B-Q4_K_M.gguf", cache_type="q8_0", per_token=17408).as_dict()])
        assert len(records()) == 2

    def test_records_can_be_asked_about_another_machines_room(self, shipped):
        self.write(shipped, [
            Fit(model="thornfield-8B-Q4_K_M.gguf", room=96 * GIB, per_token=32768).as_dict()])
        assert records(room=24 * GIB)[0].room == 24 * GIB

    def test_a_file_that_is_missing_or_broken_contributes_nothing(self, tmp_path,
                                                                  shipped):
        """There is no such thing as a half-measured model. Mutation: raise, and every
        command that reads the records dies on one bad byte."""
        shipped.write_text("{not json", encoding="utf-8")
        assert records() == []
        shipped.write_text('[{"no": "model"}, 7, "x"]', encoding="utf-8")
        assert records() == []

    def test_a_record_written_by_a_newer_version_still_loads(self, shipped):
        """An unknown key is ignored rather than raising, so a file written by a version
        that knows more does not make this one unusable."""
        row = Fit(model="thornfield-8B-Q4_K_M.gguf", per_token=8).as_dict()
        self.write(shipped, [{**row, "something_new": [1, 2, 3]}])
        assert records()[0].per_token == 8

    def test_adding_replaces_the_record_it_supersedes_and_says_where_it_went(
            self, shipped):
        first = Fit(model="thornfield-8B-Q4_K_M.gguf", per_token=1, measured_at="2026-09-01")
        second = Fit(model="thornfield-8B-Q4_K_M.gguf", per_token=2, measured_at="2026-09-02")
        assert fit_mod.add(first) == shipped
        fit_mod.add(second)
        assert [(r.per_token, r.measured_at) for r in records()] == [(2, "2026-09-02")]

    def test_the_shipped_file_is_a_list_this_can_read(self):
        """The real one, not a fixture: `src/poolhouse/data/fit.json` has to parse or the
        command that reads it is broken for everybody."""
        real = Path(fit_mod.__file__).resolve().parent.parent / "data" / "fit.json"
        assert isinstance(json.loads(real.read_text(encoding="utf-8")), list)


class TestMeasuring:
    def test_measuring_asks_for_the_verbosity_that_prints_the_lines(self):
        """`-lv 4` is not decoration: at the server's default of 3 the library's own INFO
        lines are filtered out and there is nothing to read. Mutation: drop the flag, and
        every measurement comes back empty."""
        from poolhouse.serve.backend import ServerSpec

        seen: list[ServerSpec] = []

        def fake(spec, **_):
            seen.append(spec)
            return DENSE_LOG

        got = measuring.measure(ServerSpec(model="thornfield-8B-Q4_K_M.gguf", context=32768),
                              serve=fake)
        assert seen[0].extra_args[-2:] == ("-lv", "4")
        assert got.per_token == 32768

    def test_a_spec_that_already_asked_for_a_verbosity_is_left_alone(self):
        from poolhouse.serve.backend import ServerSpec

        seen: list[ServerSpec] = []

        def fake(spec, **_):
            seen.append(spec)
            return DENSE_LOG

        measuring.measure(ServerSpec(model="m.gguf", extra_args=("-lv", "5")), serve=fake)
        assert seen[0].extra_args == ("-lv", "5")

    def test_a_measurement_becomes_a_record_carrying_what_it_was_measured_with(self):
        got = parse_load_log(ISWA_LOG)
        record = Fit.of(got, model="quillhaven-E2B-it-qat-UD-Q4_K_XL.gguf",
                        weights=3 * GIB, room=24 * GIB, context=32768, parallel=2,
                        when="2026-09-02T00:00:00Z")
        assert record.per_token == 8192
        assert record.per_seq == 24 * MIB
        assert record.cache_type == "f16"
        assert record.swa_cells == 1536
        assert record.key == ("quillhaven-E2B-it-qat-UD-Q4_K_XL.gguf", "f16", "", "")


class TestSayingIt:
    def rows(self) -> list[Fit]:
        return [Fit(model="thornfield-8B-Q4_K_M.gguf", weights=5 * GIB, room=24 * GIB,
                    compute=GIB, per_token=32768, per_seq=0, kv_layers=32,
                    cache_type="f16", measured_at="2026-09-02T00:00:00Z")]

    def test_the_listing_names_the_model_the_two_numbers_and_who_fits(self):
        text = render(self.rows(), [32768])
        assert "thornfield-8B (Q4_K_M)" in text
        assert "per token" in text and "per sequence" in text
        assert "32,768" in text and " 18 " in f" {text} "

    def test_markdown_is_a_table(self):
        text = render(self.rows(), [32768], None, True)
        assert text.startswith("### thornfield-8B (Q4_K_M)")
        assert "| per user context | users that fit | each costs |" in text

    def test_a_different_room_changes_the_answer_and_not_the_measurement(self):
        text = render(self.rows(), [32768], 12 * GIB)
        assert "of 12.0G room, 6.0G is left" in text
        assert "one user, longest context: 196,608 tokens" in text

    def test_nothing_measured_says_how_to_measure_something(self):
        assert "--measure" in render([])


class TestReadingARoom:
    @pytest.mark.parametrize(("text", "expected"), [
        ("24G", 24 * GIB), ("24g", 24 * GIB), ("24GiB", 24 * GIB), ("24GB", 24 * GIB),
        ("24576M", 24 * GIB), ("0.5G", GIB // 2), ("25769803776", 24 * GIB),
    ])
    def test_a_room_is_read_the_way_a_person_writes_one(self, text, expected):
        assert parse_room(text) == expected

    @pytest.mark.parametrize("text", ["", "lots", "24 gigs", "-4G", "G"])
    def test_anything_else_is_refused_rather_than_guessed_at(self, text):
        """A room misread by a factor of 1024 answers the question confidently and
        wrongly. Mutation: fall back to 0, and every model fits nobody."""
        with pytest.raises(ValueError):
            parse_room(text)


class TestTheCommand:
    def test_it_measures_writes_and_then_reports(self, room, tmp_path, monkeypatch, capsys, shipped):
        """The whole path with one seam: the serving. Everything else -- resolving the
        model, sizing the weights off disk, parsing, recording, rendering -- runs for real.

        Mutation: record the estimate instead of the parsed log, and the per-token number
        stops matching what the log said.
        """
        model = tmp_path / "thornfield-8B-Q4_K_M.gguf"
        model.write_bytes(b"\0" * (4 * MIB))
        room(24)
        monkeypatch.setattr(measuring, "_load_log", lambda spec, **_: DENSE_LOG)

        assert run_fit(str(model), "--measure", "--context", "32768") == 0
        out, err = capsys.readouterr()
        assert "thornfield-8B (Q4_K_M)" in out
        assert str(shipped) in err

        [row] = records()
        assert row.per_token == 32768
        assert row.weights == 4 * MIB
        assert row.room == 24 * GIB
        assert row.context == 32768

    def test_measuring_serves_one_slot_and_parallel_asks_for_more(self, room, tmp_path, monkeypatch, shipped):
        """One slot unless asked otherwise, and `--parallel N` reaches the spec.
        Mutation: clamp the slots, and a measurement over several sequences cannot be had.
        """
        model = tmp_path / "quillhaven-E2B-it-qat-UD-Q4_K_XL.gguf"
        model.write_bytes(b"\0" * MIB)
        room(24)
        seen: list[int] = []

        def fake(spec, **_):
            seen.append(spec.parallel)
            return ISWA_LOG

        monkeypatch.setattr(measuring, "_load_log", fake)
        assert run_fit(str(model), "--measure", "--context", "4096") == 0
        assert seen == [1]
        assert run_fit(str(model), "--measure", "--context", "4096", "--parallel", "4") == 0
        assert seen == [1, 4]
        assert records()[0].per_seq == 24 * MIB

    def test_a_room_given_on_the_command_line_overrides_this_machines(self, room, capsys, shipped):
        """A 24 GB card asked about from somewhere that is not one. Mutation: ignore
        --room, and every number describes the wrong machine."""
        keep(shipped, Fit(model="thornfield-8B-Q4_K_M.gguf", weights=5 * GIB, compute=GIB,
                per_token=32768, room=96 * GIB))
        room(96)

        assert run_fit("--room", "24G", "--per-user", "32768") == 0
        assert "18" in capsys.readouterr().out

    def test_a_room_that_cannot_be_read_is_refused_before_anything_is_printed(self, room, capsys):
        room(96)
        assert run_fit("--room", "lots") == 2
        assert "lots" in capsys.readouterr().err

    def test_asking_about_a_model_nobody_measured_says_so_and_exits_nonzero(self, room, capsys):
        room(96)
        assert run_fit("nevermeasured-3B.gguf") == 1
        assert "--measure" in capsys.readouterr().err

    def test_write_puts_the_markdown_where_it_was_asked_to(self, room, tmp_path, capsys, shipped):
        keep(shipped, Fit(model="thornfield-8B-Q4_K_M.gguf", weights=5 * GIB, compute=GIB,
                per_token=32768, room=96 * GIB))
        room(96)
        where = tmp_path / "fit.md"

        assert run_fit("--room", "24G", "--write", str(where)) == 0
        written = where.read_text(encoding="utf-8")
        assert written.startswith("# What fits")
        assert "## This machine" in written
        assert "## A machine with 24.0G" in written
        capsys.readouterr()

    def test_parallel_says_the_longest_context_that_many_users_could_share(self, room, capsys, shipped):
        keep(shipped, Fit(model="thornfield-8B-Q4_K_M.gguf", weights=5 * GIB, compute=GIB,
                per_token=32768, room=24 * GIB))
        room(24)

        assert run_fit("--parallel", "4") == 0
        assert "4 users fit at 147,456 tokens each" in capsys.readouterr().out

    def test_measure_without_a_model_is_refused(self, room, capsys):
        room(96)
        assert run_fit("--measure") == 2
        assert "needs a model" in capsys.readouterr().err


class TestTheThreeSizesOfAModel:
    """On disk, in GPU memory, and actually resident -- and which one the arithmetic uses."""

    def one(self, **over) -> Fit:
        base = dict(model="marrowgate-A3B-UD-Q4_K_XL.gguf", weights=100 * GIB,
                    draft=3 * GIB, room=110 * GIB, per_token=32768, per_seq=0,
                    compute=GIB, weights_gpu=85 * GIB, weights_cpu=18 * GIB)
        return Fit(**{**base, **over})

    def test_the_file_size_is_the_two_on_disk_numbers_and_not_the_intercept(self):
        assert self.one().weights_file == 103 * GIB

    def test_the_intercept_is_what_is_resident_on_the_gpu(self):
        """The 18G that stayed mapped is paged, not wired, so it is not competing with the
        KV cache for `iogpu.wired_limit_mb`.

        Mutation: keep the old `weights + draft + compute`, and a model that fits is
        reported as not fitting by eighteen gigabytes.
        """
        assert self.one().loaded() == 85 * GIB + GIB
        assert self.one().free() == 110 * GIB - 86 * GIB

    def test_a_measured_resident_total_beats_the_load_log(self):
        """A gathered table only becomes resident as it is walked, so the load log's figure
        is a floor and a real run's peak is the fact. Mutation: prefer the log, and the
        one number that had to be measured is thrown away."""
        assert self.one(weights_resident=90 * GIB).loaded() == 90 * GIB + GIB

    def test_a_record_measured_before_any_of_this_falls_back_to_the_file_size(self):
        """Every record in the shipped file predates these lines. Mutation: use 0 as the
        weights, and every old record claims to cost nothing but its compute buffers."""
        old = self.one(weights_gpu=0, weights_cpu=0)
        assert old.loaded() == 100 * GIB + 3 * GIB + GIB

    def test_the_new_numbers_survive_a_round_trip_through_the_file(self):
        row = self.one(cpu_tensors="the output layer", table_bytes=26 * GIB,
                       weights_resident=90 * GIB, resident_after=100)
        assert Fit.from_dict(row.as_dict()) == row

    def test_a_resident_peak_has_the_runs_own_caches_taken_back_off(self):
        """A peak RSS holds the compute buffers and one cache per slot as well as the
        weights, and charging those twice would put the intercept above the room.

        Mutation: store the raw peak, and a two-slot 32k measurement overstates the model
        by exactly two caches.
        """
        measured = Measured(per_token=32768, per_seq=8 * MIB, compute=GIB,
                            segments=(loadlog.Segment(buffers=(("MTL0", 80 * GIB),)),))
        held = 2 * (32768 * 32768 + 8 * MIB)
        record = Fit.of(measured, model="marrowgate-A3B-UD-Q4_K_XL.gguf", context=32768,
                        parallel=2, resident_peak=90 * GIB + GIB + held)
        assert record.weights_resident == 90 * GIB

    def test_a_resident_peak_is_never_below_what_the_log_said_was_on_the_gpu(self):
        """A device buffer cannot be paged out, so a peak that arithmetics its way below
        one was measured wrong. Mutation: trust the subtraction, and a short run reports a
        model as smaller than its own resident weights."""
        measured = Measured(per_token=32768, compute=GIB,
                            segments=(loadlog.Segment(buffers=(("MTL0", 80 * GIB),)),))
        record = Fit.of(measured, model="m.gguf", context=32768, parallel=2,
                        resident_peak=4 * GIB)
        assert record.weights_resident == 80 * GIB

    def test_no_peak_at_all_records_nothing_rather_than_zero(self):
        measured = parse_load_log(WEIGHTS_LOG)
        record = Fit.of(measured, model="thornfield-8B-Q4_K_M.gguf", context=32768)
        assert record.weights_resident == 0
        assert record.weights_gpu == 4096 * MIB
        assert record.cpu_tensors.startswith("2 of 32 layers past --n-gpu-layers")


class TestSayingWhereItWent:
    def one(self, **over) -> Fit:
        base = dict(model="marrowgate-A3B-UD-Q4_K_XL.gguf", weights=100 * GIB,
                    draft=3 * GIB, room=110 * GIB, per_token=32768, compute=GIB,
                    weights_gpu=85 * GIB, weights_cpu=18 * GIB,
                    cpu_tensors="the output layer, which was not offloaded")
        return Fit(**{**base, **over})

    def test_the_listing_says_all_three_sizes_and_which_tensors(self):
        """The line Adam asked the question with: 103G on disk, 85G in GPU memory, 18G
        mapped. Mutation: print the file size alone, which is the number that started the
        confusion."""
        text = render([self.one()], [32768])
        assert ("103.0G on disk: 85.0G in GPU memory, 18.0G mapped on the CPU "
                "(the output layer, which was not offloaded)") in text

    def test_a_load_that_did_not_say_which_points_at_the_command_that_can(self):
        """Mutation: leave the parenthesis empty, and the reader has nowhere to go."""
        assert "`fit MODEL --tensors` says what of" in render([self.one(cpu_tensors="")],
                                                              [32768])

    def test_a_gathered_table_and_a_measured_resident_figure_are_said_plainly(self):
        """The whole Flash-Next story in one line: what it weighs, what is paged, what it
        actually held, and after how long. Mutation: drop the run length, and a resident
        figure that only means anything beside one is quoted as though it were fixed."""
        text = render([self.one(table_bytes=26 * GIB, weights_resident=90 * GIB,
                                resident_after=100)], [32768])
        assert "of which a 26.0G lookup table is paged on demand, a row at a time" in text
        assert "resident after 100 questions 90.0G (measured)" in text

    def test_a_record_that_measured_none_of_this_says_none_of_it(self):
        """An old record must not print "0B in GPU memory", which reads as a fact.

        Mutation: print the line unconditionally.
        """
        text = render([self.one(weights_gpu=0, weights_cpu=0)], [32768])
        assert "in GPU memory" not in text

    def test_the_markdown_carries_the_same_line(self):
        assert "- 103.0G on disk: 85.0G in GPU memory" in render([self.one()], [32768],
                                                                 None, True)


class TestTheEstimateWithoutAMeasurement:
    """`preflight._kv_estimate_bytes` over the three metadata shapes that used to be
    counted as full attention, each off by a different multiple."""

    def estimate(self, meta: dict, context: int) -> int:
        from poolhouse.serve.preflight import _kv_estimate_bytes

        return _kv_estimate_bytes(meta, context, "", "")

    def test_a_recurrent_interval_charges_only_the_layers_that_hold_a_cache(self):
        """`full_attention_interval = 4` means one layer in four -- (il+1) % 4 == 0, the
        way `models/qwen4exp.cpp` reads it. Twelve of forty-eight, not forty-eight.

        Mutation: count every layer, and the estimate is four times what loads.
        """
        meta = {"general.architecture": "qwen4exp", "qwen4exp.block_count": 48,
                "qwen4exp.attention.head_count_kv": 2, "qwen4exp.attention.key_length": 128}
        full = self.estimate(meta, 1000)
        sparse = self.estimate({**meta, "qwen4exp.full_attention_interval": 4}, 1000)
        assert full == 48 * 2 * 128 * 1000 * 4
        assert sparse == 12 * 2 * 128 * 1000 * 4
        assert sparse * 4 == full

    def test_an_explicit_recurrent_layer_array_wins_over_the_interval(self):
        """llama.cpp reads `attention.recurrent_layers` first and only falls back to the
        interval. Mutation: read the interval first, and a model that named its layers
        exactly is estimated as though it had not."""
        meta = {"general.architecture": "qwen4exp", "qwen4exp.block_count": 4,
                "qwen4exp.attention.head_count_kv": 2, "qwen4exp.attention.key_length": 8,
                "qwen4exp.full_attention_interval": 4,
                "qwen4exp.attention.recurrent_layers": [True, True, True, False]}
        assert self.estimate(meta, 100) == 1 * 2 * 8 * 100 * 4

    def test_a_sliding_window_pattern_charges_the_window_and_not_the_context(self):
        """gemma4: a bool per layer, a 512-token window, its own key_length_swa, and
        `shared_kv_layers` layers at the end that hold nothing at all.

        Mutation: give a sliding layer the full context, and a 128k estimate is an order
        of magnitude over what loads.
        """
        meta = {"general.architecture": "gemma4", "gemma4.block_count": 6,
                "gemma4.attention.head_count_kv": 2, "gemma4.attention.key_length": 256,
                "gemma4.attention.key_length_swa": 128,
                "gemma4.attention.sliding_window": 512,
                "gemma4.attention.sliding_window_pattern":
                    [True, True, False, True, True, False]}
        # four sliding layers at the 512-token window with 128-wide keys, two full ones at
        # the context with 256-wide keys
        assert self.estimate(meta, 8192) == (
            4 * 2 * 128 * 512 * 4 + 2 * 2 * 256 * 8192 * 4)

    def test_shared_kv_layers_hold_nothing_of_their_own(self):
        """gemma4's last `shared_kv_layers` read the cache the layers before them wrote --
        `hparams.n_layer_kv_from_start = n_layer - shared`. Mutation: charge them."""
        meta = {"general.architecture": "gemma4", "gemma4.block_count": 6,
                "gemma4.attention.head_count_kv": 2, "gemma4.attention.key_length": 8}
        assert self.estimate({**meta, "gemma4.attention.shared_kv_layers": 2}, 100) == \
            4 * 2 * 8 * 100 * 4

    def test_a_window_with_no_pattern_alternates_the_way_llama_cpp_does(self, tmp_path):
        """gpt-oss names a 128-token window and no pattern; llama.cpp defaults the period
        to 2, so the even layers slide. Written as a real GGUF and read back through the
        header reader, because that is the path a preflight takes.

        Mutation: treat a missing pattern as no sliding at all.
        """
        from poolhouse.serve.preflight import read_gguf_header

        path = write_gguf(tmp_path / "amberlin-20B-Q4_K_M.gguf", {
            "general.architecture": "gpt-oss", "gpt-oss.block_count": 4,
            "gpt-oss.attention.head_count_kv": 8, "gpt-oss.attention.key_length": 64,
            "gpt-oss.attention.sliding_window": 128})
        meta = read_gguf_header(path)
        # layers 0 and 2 slide (128 tokens), layers 1 and 3 see the whole 4096
        assert self.estimate(meta, 4096) == (
            2 * 8 * 64 * 128 * 4 + 2 * 8 * 64 * 4096 * 4)

    def test_a_plain_model_is_still_the_flat_multiplication_it_always_was(self):
        """No pattern, no interval, no shared layers: nothing changes. Mutation: any of the
        new branches firing on a model that named none of these keys."""
        meta = {"general.architecture": "llama", "llama.block_count": 32,
                "llama.attention.head_count_kv": 8, "llama.attention.key_length": 128}
        assert self.estimate(meta, 4096) == 32 * 8 * 128 * 4096 * 4

    def test_a_value_length_that_differs_from_the_key_length_is_charged_separately(self):
        """A model whose V is narrower than its K. Mutation: use the key length for both."""
        meta = {"general.architecture": "x", "x.block_count": 2,
                "x.attention.head_count_kv": 1, "x.attention.key_length": 16,
                "x.attention.value_length": 8}
        assert self.estimate(meta, 100) == 2 * 1 * 100 * (16 * 2 + 8 * 2)
