"""Tests for the poolhouse.serve.mlxref module, which decides whether a model reference names MLX weights.

These tests describe code that is right; they are exempt from fail-first. Each one is seen to pass on the module as it is.
"""

import pytest
from pathlib import Path

from poolhouse.serve.mlxref import PREFIX, is_mlx


def test_prefix_is_mlx_colon(tmp_path):
    """PREFIX must be the exact string 'mlx:'."""
    assert PREFIX == "mlx:"


def test_reference_with_prefix_at_start_is_mlx(tmp_path):
    """A reference starting with 'mlx:' is MLX, regardless of filesystem state."""
    assert is_mlx("mlx:owner/repo") is True


def test_reference_containing_prefix_not_at_start_is_not_mlx(tmp_path):
    """A reference containing 'mlx:' but not at the start is not MLX."""
    assert is_mlx("owner/mlx:repo") is False


def test_directory_with_config_json_is_mlx_as_string(tmp_path):
    """A directory containing config.json is MLX when passed as a string."""
    weights = tmp_path / "weights"
    weights.mkdir()
    (weights / "config.json").write_text("{}")
    assert is_mlx(str(weights)) is True


def test_directory_with_config_json_is_mlx_as_path(tmp_path):
    """A directory containing config.json is MLX when passed as a Path."""
    weights = tmp_path / "weights"
    weights.mkdir()
    (weights / "config.json").write_text("{}")
    assert is_mlx(weights) is True


def test_directory_without_config_json_is_not_mlx(tmp_path):
    """A directory without config.json is not MLX."""
    weights = tmp_path / "weights"
    weights.mkdir()
    assert is_mlx(str(weights)) is False


def test_file_named_config_json_is_not_mlx(tmp_path):
    """A file named config.json (not a directory) is not MLX."""
    config = tmp_path / "config.json"
    config.write_text("{}")
    assert is_mlx(config) is False


def test_nonexistent_path_is_not_mlx(tmp_path):
    """A path that does not exist is not MLX."""
    assert is_mlx(tmp_path / "does_not_exist") is False


def test_tilde_expansion_with_home_env(tmp_path, monkeypatch):
    """A path starting with ~/ is expanded using HOME (and USERPROFILE on Windows) and checked for config.json."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    weights = tmp_path / "models"
    weights.mkdir()
    (weights / "config.json").write_text("{}")
    assert is_mlx("~/models") is True


def test_tilde_expansion_missing_directory_is_not_mlx(tmp_path, monkeypatch):
    """A path starting with ~/ that expands to a nonexistent directory is not MLX."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    assert is_mlx("~/nowhere") is False
