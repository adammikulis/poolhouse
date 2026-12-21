#!/usr/bin/env python3
"""Draw the app's icons (app/src-tauri/icons) from the one mark, src/poolhouse/fleet/web/poolhouse.svg.

The page's favicon, the rail and every app icon are the same drawing; run this after changing it. Chromium (Playwright) draws
each size and Pillow writes the PNG, ICO and ICNS files. Usage: scripts/app-icons.py
"""
from __future__ import annotations

import io
import shutil
from pathlib import Path

from PIL import Image
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
MARK = ROOT / "src/poolhouse/fleet/web/poolhouse.svg"
ICONS = ROOT / "app/src-tauri/icons"
#: file name and edge in pixels, as Tauri's own icon set names them
PNGS = {"32x32.png": 32, "64x64.png": 64, "128x128.png": 128, "128x128" "@2x.png": 256, "icon.png": 512,
        "Square30x30Logo.png": 30, "Square44x44Logo.png": 44, "Square71x71Logo.png": 71, "Square89x89Logo.png": 89,
        "Square107x107Logo.png": 107, "Square142x142Logo.png": 142, "Square150x150Logo.png": 150,
        "Square284x284Logo.png": 284, "Square310x310Logo.png": 310, "StoreLogo.png": 50}


def drawn(page, svg: str, edge: int) -> Image.Image:
    sized = svg.replace("<svg ", f'<svg width="{edge}" height="{edge}" ', 1)
    page.set_viewport_size({"width": edge, "height": edge})
    page.set_content(f"<body style='margin:0;background:transparent'>{sized}</body>")
    return Image.open(io.BytesIO(page.locator("svg").screenshot(omit_background=True))).convert("RGBA")


def main() -> None:
    svg = MARK.read_text(encoding="utf-8")
    with sync_playwright() as p:
        page = p.chromium.launch().new_page()
        for name, edge in PNGS.items():
            drawn(page, svg, edge).save(ICONS / name)
        large = drawn(page, svg, 1024)
    large.save(ICONS / "icon.ico", sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (256, 256)])
    large.save(ICONS / "icon.icns")
    shutil.copyfile(MARK, ICONS / "poolhouse.svg")


if __name__ == "__main__":
    main()
