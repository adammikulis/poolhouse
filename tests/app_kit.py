"""The native app test executable for a plain pytest run: ``scripts/test`` builds it ahead and names it in ``DEV_TEST_APP_TESTS``; without
that, the first test that needs it builds it, once (``testapp.ensure`` keeps it by source key), so nothing has to be set beforehand."""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import testapp  # noqa: E402


def app_tests_path(root: Path = ROOT) -> Path:
    """The executable ``DEV_TEST_APP_TESTS`` names, else the one built now."""
    return Path(os.environ[testapp.ENV]) if os.environ.get(testapp.ENV) else testapp.ensure(root)


@pytest.fixture(scope="session")
def app_tests_binary() -> Path:
    """``app_tests_path()``, built outside the timeout of a test that carries ``@pytest.mark.timeout(N, func_only=True)``."""
    if sys.platform != "darwin":
        pytest.skip("native desktop tests run on macOS")
    return app_tests_path()
