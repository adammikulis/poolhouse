"""A model reference names MLX weights when it starts with the `mlx:` prefix or is a directory holding a `config.json`; the cache-type rules ask
this without importing the backend that serves them."""

from __future__ import annotations

from pathlib import Path

import pytest

from poolhouse.serve.mlxref import PREFIX, is_mlx


def test_the_prefix_is_mlx_colon():
    assert PREFIX == "mlx:"


def test_a_mlx_reference_is_mlx_with_no_file_anywhere():
    assert is_mlx("mlx:owner/repo") is True


def test_a_reference_that_only_contains_the_prefix_later_is_not_mlx():
    assert is_mlx("owner/mlx:repo") is False


def test_a_directory_holding_a_config_json_is_mlx_as_a_string(tmp_path):
    folder = tmp_path / "weights"
    folder.mkdir()
    (folder / "config.json").write_text("{}", encoding="utf-8")
    assert is_mlx(str(folder)) is True


def test_a_directory_holding_a_config_json_is_mlx_as_a_path(tmp_path):
    folder = tmp_path / "weights"
    folder.mkdir()
    (folder / "config.json").write_text("{}", encoding="utf-8")
    assert is_mlx(folder) is True


def test_a_directory_without_a_config_json_is_not_mlx(tmp_path):
    folder = tmp_path / "plain"
    folder.mkdir()
    (folder / "notes.txt").write_text("no config here", encoding="utf-8")
    assert is_mlx(folder) is False


def test_a_file_named_config_json_is_not_a_directory_and_so_is_not_mlx(tmp_path):
    plain = tmp_path / "config.json"
    plain.write_text("{}", encoding="utf-8")
    assert is_mlx(plain) is False


def test_a_name_that_does_not_exist_is_not_mlx(tmp_path):
    assert is_mlx(tmp_path / "nowhere") is False


def test_a_directory_reached_as_a_tilde_name_is_mlx(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    (tmp_path / "weights").mkdir()
    (tmp_path / "weights" / "config.json").write_text("{}", encoding="utf-8")
    assert is_mlx("~/weights") is True
    assert is_mlx(Path("~/weights")) is True
