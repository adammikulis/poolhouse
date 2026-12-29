"""Fails a release build whose app carries no Tailscale library, one that does not load, or no licence notices for it.

    python packaging/bundle_check.py dist/bundle

Every daemon this system's build made is asked to load the library it carries (`poolhouse.pool_tailscale.check_library`): the
program beside the bundle, the one inside the macOS app and the one inside the Linux AppImage. The Windows installer's is asked
after installing it (packaging/windows_proof.py).
"""

from __future__ import annotations

import argparse
import subprocess
import sys
import tempfile
from pathlib import Path

NOTICES = "tailscale-notices.txt"


def carries_tailnet(program: Path, notices: Path) -> None:
    """SystemExit unless ``notices`` name the linked Go code and ``program``, a bundle's daemon, loads the library it carries."""
    for needed in (notices, program):
        if not needed.is_file():
            raise SystemExit(f"{needed} is missing")
    if "tailscale.com" not in notices.read_text(encoding="utf-8", errors="replace"):
        raise SystemExit(f"{notices} does not name the Tailscale code the library links")
    done = subprocess.run([str(program), "-m", "poolhouse.pool_tailscale"], capture_output=True, text=True, timeout=600, check=False)
    if done.returncode:
        raise SystemExit(f"{program} exited {done.returncode}: {done.stdout}{done.stderr}")
    print(f"{program}: {done.stdout.strip()}", flush=True)


def _only(folder: Path, pattern: str) -> Path:
    found = sorted(folder.glob(pattern))
    if len(found) != 1:
        raise SystemExit(f"{folder / pattern} is missing or not one: {[p.name for p in found]}")
    return found[0]


def check(bundle: Path, work: Path) -> None:
    """Ask every daemon under ``bundle``; an AppImage is unpacked in ``work``."""
    suffix = ".exe" if sys.platform == "win32" else ""
    carries_tailnet(bundle / f"poolhouse-headless{suffix}", bundle / NOTICES)
    if sys.platform == "darwin":
        inside = _only(bundle, "*.app") / "Contents"
        carries_tailnet(inside / "MacOS" / "poolhouse-headless", inside / "Resources" / NOTICES)
    elif sys.platform.startswith("linux"):
        image = _only(bundle, "*.AppImage")
        done = subprocess.run([str(image), "--appimage-extract"], cwd=work, capture_output=True, timeout=600, check=False)
        if done.returncode:
            raise SystemExit(f"{image} did not unpack: {done.stderr}")
        root = work / "squashfs-root" / "usr"
        carries_tailnet(root / "bin" / "poolhouse-headless", _only(root, f"lib/*/{NOTICES}"))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("bundle", type=Path)
    bundle = ap.parse_args(argv).bundle.resolve()
    with tempfile.TemporaryDirectory(prefix="poolhouse-bundle-check-") as work:
        check(bundle, Path(work))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
