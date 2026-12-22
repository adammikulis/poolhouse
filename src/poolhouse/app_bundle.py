"""What Poolhouse's macOS bundles have in common: where they live, the Info.plist macOS reads and the icon.

`node_app` (the node) and `runtime_identity` (every Python process of the runtime) each make a Poolhouse.app with its own bundle id
and executable; both are named Poolhouse, so a prompt or the firewall list says Poolhouse whichever of them it is about.
"""

from __future__ import annotations

import plistlib
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

from poolhouse.files import write_json
from poolhouse.home import home

NAME = "Poolhouse"
USAGE = "Poolhouse finds and joins your other devices on this network."
BONJOUR = ["_poolhouse._tcp"]
MINIMUM_SYSTEM = "13.0"
ICON_SVG = Path(__file__).parent / "fleet" / "web" / "poolhouse.svg"
ICON_SIZES = (16, 32, 128, 256, 512)
TOOL_TIMEOUT = 60.0
SOURCE_RECORD = "source.json"


class AppError(OSError):
    """A bundle could not be built or signed."""


def apps_directory() -> Path:
    """Where the bundles live: outside every checkout."""
    return home() / "apps"


@dataclass(frozen=True)
class Bundle:
    """One of the Poolhouse.app bundles: the fixed id macOS keeps its answers against, and the name of the executable inside."""

    id: str
    executable: str

    def executable_in(self, bundle: Path) -> Path:
        return bundle / "Contents" / "MacOS" / self.executable

    def info_plist(self, version: str = "0", *, icon: bool = True) -> dict:
        """The Info.plist: the fixed id, no dock icon, and the keys macOS reads to show the Local Network prompt."""
        plist = {
            "CFBundleIdentifier": self.id, "CFBundleName": NAME, "CFBundleDisplayName": NAME, "CFBundleExecutable": self.executable,
            "CFBundlePackageType": "APPL", "CFBundleVersion": version, "CFBundleShortVersionString": version,
            "LSUIElement": True, "LSMinimumSystemVersion": MINIMUM_SYSTEM, "NSLocalNetworkUsageDescription": USAGE,
            "NSBonjourServices": list(BONJOUR),
        }
        if icon:
            plist["CFBundleIconFile"] = NAME
        return plist

    def requirement(self, certificate_sha1: str) -> str:
        """The designated requirement: this id, signed by this certificate. It names no cdhash, so a rebuilt executable still satisfies it."""
        return f'designated => identifier "{self.id}" and certificate leaf = H"{certificate_sha1.lower()}"'

    def describe(self, bundle: Path, version: str, svg: Path | None, source: dict) -> None:
        """Write what every bundle holds beside its executable: the icon, the Info.plist and the record of what it was made from."""
        resources = bundle / "Contents" / "Resources"
        resources.mkdir(parents=True, exist_ok=True)
        has_icon = svg is not None and svg.is_file() and icns(svg, resources / f"{NAME}.icns")
        (bundle / "Contents" / "Info.plist").write_bytes(plistlib.dumps(self.info_plist(version, icon=has_icon)))
        write_json(resources / SOURCE_RECORD, source)


def tool(argv: list[str]) -> None:
    """Run a system tool, raising `AppError` with the end of what it said when it fails."""
    done = subprocess.run(argv, capture_output=True, text=True, timeout=TOOL_TIMEOUT, check=False)
    if done.returncode:
        raise AppError(f"{argv[0]} failed: {(done.stderr or done.stdout).strip()[-400:]}")


def icns(svg: Path, into: Path) -> bool:
    """Write Poolhouse.icns from the SVG with macOS's own renderer; False when it cannot (the bundle then has no icon)."""
    with tempfile.TemporaryDirectory(prefix="poolhouse-icon") as scratch:
        work = Path(scratch)
        try:
            tool(["qlmanage", "-t", "-s", "1024", "-o", str(work), str(svg)])
            iconset = work / "Poolhouse.iconset"
            iconset.mkdir()
            for size in ICON_SIZES:
                for scale in (1, 2):
                    tool(["sips", "-z", str(size * scale), str(size * scale), str(work / f"{svg.name}.png"), "--out",
                          str(iconset / f"icon_{size}x{size}{'@2x' if scale == 2 else ''}.png")])
            tool(["iconutil", "-c", "icns", str(iconset), "-o", str(into)])
        except (AppError, OSError, subprocess.SubprocessError):
            return False
    return True
