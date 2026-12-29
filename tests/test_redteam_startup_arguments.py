"""Binary information arguments remain literal argv values."""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from poolhouse.serve import backend


@pytest.mark.parametrize("devices, option", [(False, "--help"), (True, "--list-devices")])
def test_binary_information_uses_one_literal_path_and_fixed_flag(monkeypatch, devices, option):
    path = Path("C:/tools/binary name; $(payload).exe")
    run = Mock(return_value=SimpleNamespace(returncode=0, stdout="information", stderr=""))
    monkeypatch.setattr(backend.subprocess, "run", run)
    monkeypatch.setattr(backend, "child_env", lambda path: {})
    assert backend._binary_info(path, devices=devices, timeout=2).strip() == "information"
    assert run.call_args.args[0] == [str(path), option]
    assert run.call_args.kwargs["timeout"] == 2
    assert not run.call_args.kwargs.get("shell")
