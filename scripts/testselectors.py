"""Validate macOS paths statically and other platforms with pytest's parser."""

import ast
import os
import sys
from pathlib import Path


def canonical(word: str, root: Path) -> str:
    """``word``, a test path or node id, spelled from ``root`` when it names something inside it; any other word as it was.

    The reuse store, the node build and the junit file name a test file by its path from the checkout, so the same file spelled with its
    absolute path, a leading ``./`` or a ``..`` matches none of them: its tests ran and the run was then judged a run of nothing.
    """
    path, colons, node = word.partition("::")
    if not path or word.startswith("-"):
        return word
    target = Path(path) if Path(path).is_absolute() else root / path
    try:
        inside = target.resolve().relative_to(root.resolve())
    except ValueError:
        return word
    return inside.as_posix() + colons + node if target.exists() else word


def relative(arguments: list[str], root: Path) -> list[str]:
    """``arguments`` with every test path inside ``root`` spelled from it (``canonical``); a word that is no path is left as it was."""
    return [canonical(word, root) for word in arguments]


def marks_every_test_real_model(target: Path) -> bool:
    """True when ``target`` is a test file whose module-level ``pytestmark`` carries ``real_model``: all of it is left out without ``--real-model``."""
    if not target.is_file() or target.suffix != ".py":
        return False
    try:
        body = ast.parse(target.read_text(encoding="utf-8")).body
    except (OSError, SyntaxError, UnicodeDecodeError):
        return False
    for node in body:
        marked = isinstance(node, ast.Assign) and any(getattr(t, "id", "") == "pytestmark" for t in node.targets)
        if marked and any(isinstance(n, ast.Attribute) and n.attr == "real_model" for n in ast.walk(node.value)):
            return True
    return False


def refuse_unrequested(target: Path, shown: str, arguments: list[str]) -> None:
    """Refuse a named file whose every test is marked real_model when --real-model is not given: the run would
    deselect all of it and report nothing, which hides a real-model test that was asked for."""
    if "--real-model" not in arguments and marks_every_test_real_model(target):
        raise ValueError(f"{shown} marks every test real_model, so a run without --real-model leaves all of it out "
                         f"and says nothing; ask for it: poolhouse test all {shown} --real-model")


def validate(arguments: list[str], root: Path) -> None:
    """Reject missing files before broker admission while preserving pytest selectors."""
    if sys.platform == "darwin" and os.environ.get("DEV_TEST_CONFINE") == "1":
        from testkit.kernel_isolation import check_selectors
        try:
            check_selectors([sys.executable, "-m", "pytest", *arguments])
        except RuntimeError as error:
            raise ValueError(str(error)) from None
        for selector in arguments:
            if selector.startswith("tests/"):
                target = root / selector.split("::", 1)[0]
                if not target.is_file():
                    raise ValueError(f"test path does not exist: {selector}")
                refuse_unrequested(target, selector.split("::", 1)[0], arguments)
        return
    import testoptions
    for selector in testoptions.positional(arguments):
        path = Path(selector.split('::', 1)[0])
        target = path if path.is_absolute() else root / path
        if not target.exists():
            raise ValueError(f"test path does not exist: {path}")
        if not (target.is_file() or target.is_dir()):
            raise ValueError(f"test path is not a file or directory: {path}")
        if not target.resolve().is_relative_to(root.resolve()):
            raise ValueError(f"test path is outside this checkout, whose root, store and node build the run would use for it: {path}")
        if target.is_file() and target.suffix != ".py":
            raise ValueError(f"test path is not a Python test file: {path} (a Rust test runs through the Python test that wraps it, "
                             "such as tests/test_governed_grants_native.py)")
        refuse_unrequested(target, str(path), arguments)


def native_files(arguments: list[str], root: Path) -> list[str] | None:
    """Containing files for native preflight, independent of whole-file pass reuse; None is conservative."""
    if sys.platform == 'darwin' and os.environ.get('DEV_TEST_CONFINE') == '1':
        return None  # This path deliberately avoids importing pytest's plugins before confinement admission.
    import pytest
    import testoptions

    try:
        selectors = testoptions.explicit_positional(arguments)
    except (pytest.UsageError, ValueError, OSError, RuntimeError, TypeError, AttributeError, SystemExit):
        return None
    if not selectors:
        return None
    files = []
    for selector in selectors:
        path = Path(selector.split('::', 1)[0])
        target = path if path.is_absolute() else root / path
        try:
            relative = target.resolve(strict=True).relative_to(root.resolve(strict=True))
        except (OSError, ValueError, RuntimeError):
            return None
        if (not target.is_file() or target.suffix != '.py' or target.is_symlink()
                or any(parent.is_symlink() for parent in target.parents)):
            return None
        files.append(relative.as_posix())
    return list(dict.fromkeys(files)) or None
