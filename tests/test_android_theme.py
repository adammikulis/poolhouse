"""The phone's page is the desktop's page: the same shell, components and styles, rendered into the app when it is built."""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "app" / "android"), str(ROOT / "src"), str(ROOT / "scripts")]

import build  # noqa: E402

from poolhouse.fleet import page  # noqa: E402


def test_the_phone_carries_the_desktop_shell_with_its_own_part_first(tmp_path):
    out = tmp_path / "dist"
    build.phone_page(out)
    html = (out / "index.html").read_text(encoding="utf-8")
    assert "<fleet-nav>" in html and "<chat-view>" in html and "<pool-view>" in html
    assert html.index('location.hostname !== "tauri.localhost"') < html.index('customElements.define("fleet-model"')
    assert "phone-device" not in page.render()
    for name in re.findall(r'(?:href|src)="(/ui/[^"]+)"', html):
        assert (out / name.lstrip("/")).is_file(), f"{name} is loaded and not carried"
