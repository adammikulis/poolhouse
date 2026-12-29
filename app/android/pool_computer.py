"""The computer of the phone check's ``join`` step: a real Poolhouse node in temporary state of its own (its own keystore file, never
the account's home, pool or daemon), which founds a pool and shows the join code its Pool screen shows.

The node is started as the tests start a computer's (``tests/computers_kit.py``), on this computer's loopback on a port of its own; it
sends no beacon. An emulator reaches it at 10.0.2.2, an address on its own network, as a phone on the computer's Wi-Fi reaches the
computer: Android asks the same permission for it. The picture for the emulator's camera is drawn in
headless Chromium by the web app's own components (``qr-code.html``, ``pool-actions.html``).
"""

from __future__ import annotations

import contextlib
import sys
from collections.abc import Iterator
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
COMPONENTS = ROOT / "src" / "poolhouse" / "fleet" / "web" / "components"
EMULATOR_SEES = "10.0.2.2"
"""This computer as an emulator's own network has it."""
NAME = "check"
"""The pool's name."""
CODE_S = 600
"""Seconds a join code stays open."""
#: The camera picture: an emulator's upright phone sees only its left 720 columns, so the code sits left of the middle.
PICTURE = (1280, 960)
SIDE, CENTRE = 460, 500


def draw(address: str, code: str, picture: Path) -> None:
    """``picture``: the QR code the computer's Pool screen draws for ``address`` and ``code``, as a camera is shown it."""
    from playwright.sync_api import sync_playwright

    parts = "".join((COMPONENTS / name).read_text(encoding="utf-8") for name in ("qr-code.html", "pool-actions.html"))
    with sync_playwright() as playwright, contextlib.closing(playwright.chromium.launch()) as browser:
        page = browser.new_page(viewport={"width": PICTURE[0], "height": PICTURE[1]})
        page.set_content("<body style='margin:0;background:#fff'><script>window.fleetModel={el(){}}</script>" + parts)
        page.evaluate("""([address, code, side, centre, height]) => {
            const M = window.fleetModel, drawn = M.qrCode(M.joinLink(address, {code}), "Join code");
            drawn.style.cssText = `position:absolute;width:${side}px;height:${side}px;left:${centre - side / 2}px;top:${(height - side) / 2}px`;
            document.body.append(drawn);
        }""", [address, code, SIDE, CENTRE, PICTURE[1]])
        page.screenshot(path=str(picture))


class PoolComputer:
    def __init__(self, computer: object, picture: Path):
        self.computer, self.picture = computer, picture

    def invite(self) -> str:
        """Opens a join window, draws its code for the camera and returns the address the code carries."""
        import poolhouse as ph

        made = ph.pool.add_device(CODE_S)
        address = f"{EMULATOR_SEES}:{self.computer.port}"
        draw(address, str(made["code"]), self.picture)
        return address

    def members(self) -> list[dict]:
        """The other devices the computer's node lists as members, each with how the computer reaches it."""
        return [m for m in self.computer.status()["members"] if m["status"] == "active" and not m["self"]]

    def own_name(self) -> str:
        return next(m["name"] for m in self.computer.status()["members"] if m["self"])


@contextlib.contextmanager
def pooled(out: Path) -> Iterator[PoolComputer]:
    """A computer that has founded a pool, while the block runs; its node is stopped and its state removed afterwards."""
    sys.path[:0] = [str(ROOT / "tests"), str(ROOT / "scripts"), str(ROOT / "src")]
    import computers_kit
    import pytest
    import testnode

    import poolhouse as ph

    binary = testnode.ensure(ROOT)
    out.mkdir(parents=True, exist_ok=True)
    patch = pytest.MonkeyPatch()
    try:
        with computers_kit.computers(Path(binary), patch, "127.0.0.1") as (computer,):
            computer.use()
            ph.pool.found(NAME)
            made = PoolComputer(computer, out / "pool-code.png")  # the sample computer writes join-code.png
            made.invite()  # the camera is given the picture's path when the emulator starts, so there is one before it does
            yield made
    finally:
        patch.undo()
