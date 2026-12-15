"""The symbol check of a native archive tolerates only what the Xcode `nm` cannot read of the Rust standard library.

The `nm` of Xcode 16.4 has an LLVM older than the Rust compiler of the CI runner and refuses each object that compiler wrote, standard library
members included ('Unknown attribute kind'), with a non-zero status. The standard library holds none of Poolhouse's symbols; an error about a
member of its own crates, or any other error, still fails the check. A program that prints what `nm` printed stands in for it here.
"""

from __future__ import annotations

import native_cargo
import pytest

ARCHIVE = "libchannel_probe.a"
PRODUCTION = "0000000000000000 T _ph_authority_channel_connect\n"


def refusal(member):
    return f"nm: error: /build/debug/{ARCHIVE}({member}): Unknown attribute kind (102) (Producer: 'LLVM23.1.5-rust-1.100.1-stable')\n"


def stand_in_nm(tmp_path, monkeypatch, errors, status):
    program = tmp_path / "nm"
    program.write_text(f"#!/bin/sh\nprintf '%s' '{PRODUCTION}'\nprintf '%s' '{errors}' >&2\nexit {status}\n")
    program.chmod(0o755)
    monkeypatch.setattr(native_cargo, "NM", str(program))


def check(tmp_path):
    return native_cargo.production_symbols(tmp_path / ARCHIVE, {}, tmp_path / "symbols")


def test_a_readable_archive_gives_its_symbols(tmp_path, monkeypatch):
    stand_in_nm(tmp_path, monkeypatch, "", 0)

    assert b"_ph_authority_channel_connect" in check(tmp_path)


def test_objects_of_the_standard_library_that_this_nm_cannot_read_are_tolerated(tmp_path, monkeypatch):
    stand_in_nm(tmp_path, monkeypatch, refusal("std-3bb7.std.fc2d-cgu.0.rcgu.o") + refusal("panic_unwind-e983.panic_unwind.cf73-cgu.0.rcgu.o"), 1)

    assert b"_ph_authority_channel_connect" in check(tmp_path)


def test_a_member_with_no_symbols_is_said_and_is_no_error(tmp_path, monkeypatch):
    stand_in_nm(tmp_path, monkeypatch, f"/build/debug/{ARCHIVE}:compiler_builtins-7d3c.compiler_builtins.f792-cgu.247.rcgu.o: no symbols\n"
                + refusal("std-3bb7.std.fc2d-cgu.0.rcgu.o"), 1)

    assert b"_ph_authority_channel_connect" in check(tmp_path)


@pytest.mark.parametrize("member", ["poolhouse_authority-1a2b.poolhouse_authority.3c4d-cgu.0.rcgu.o", "channel_probe-5e6f.channel_probe.7a8b-cgu.0.rcgu.o"])
def test_an_object_of_poolhouse_s_own_crates_that_cannot_be_read_fails_the_check(tmp_path, monkeypatch, member):
    stand_in_nm(tmp_path, monkeypatch, refusal("std-3bb7.std.fc2d-cgu.0.rcgu.o") + refusal(member), 1)

    with pytest.raises(AssertionError, match="Unknown attribute kind"):
        check(tmp_path)


def test_any_other_error_fails_the_check(tmp_path, monkeypatch):
    stand_in_nm(tmp_path, monkeypatch, f"nm: error: {ARCHIVE}: truncated archive\n", 1)

    with pytest.raises(AssertionError, match="truncated"):
        check(tmp_path)


def test_a_failure_with_nothing_said_fails_the_check(tmp_path, monkeypatch):
    stand_in_nm(tmp_path, monkeypatch, "", 1)

    with pytest.raises(AssertionError):
        check(tmp_path)
