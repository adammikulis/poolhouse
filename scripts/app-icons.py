#!/usr/bin/env python3
"""Draw the apps' icons from the one mark, src/poolhouse/fleet/web/poolhouse.svg.

The page's favicon, the rail, the desktop app (app/src-tauri/icons), the Android launcher icons
(app/src-tauri/gen/android) and the phone's own page are the same drawing; run this after changing it. Chromium
(Playwright) draws each size and Pillow writes the PNG, ICO and ICNS files. Usage: scripts/app-icons.py
"""
from __future__ import annotations

import io
import re
import shutil
from pathlib import Path

from PIL import Image, ImageDraw
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
MARK = ROOT / "src/poolhouse/fleet/web/poolhouse.svg"
ICONS = ROOT / "app/src-tauri/icons"
ANDROID = ROOT / "app/src-tauri/gen/android/app/src/main/res"
#: file name and edge in pixels, as Tauri's own icon set names them
PNGS = {"32x32.png": 32, "64x64.png": 64, "128x128.png": 128, "128x128" "@2x.png": 256, "icon.png": 512,
        "Square30x30Logo.png": 30, "Square44x44Logo.png": 44, "Square71x71Logo.png": 71, "Square89x89Logo.png": 89,
        "Square107x107Logo.png": 107, "Square142x142Logo.png": 142, "Square150x150Logo.png": 150,
        "Square284x284Logo.png": 284, "Square310x310Logo.png": 310, "StoreLogo.png": 50}
#: Android's screen densities and the pixels of one density-independent pixel at each
DENSITIES = {"mdpi": 1.0, "hdpi": 1.5, "xhdpi": 2.0, "xxhdpi": 3.0, "xxxhdpi": 4.0}


def drawn(page, svg: str, edge: int) -> Image.Image:
    sized = svg.replace("<svg ", f'<svg width="{edge}" height="{edge}" ', 1)
    page.set_viewport_size({"width": edge, "height": edge})
    page.set_content(f"<body style='margin:0;background:transparent'>{sized}</body>")
    return Image.open(io.BytesIO(page.locator("svg").screenshot(omit_background=True))).convert("RGBA")


def foreground(svg: str) -> str:
    """The mark without its tile, centred in the safe zone of Android's 108 dp adaptive icon."""
    bare, tiles = re.subn(r'\s*<rect width="64" height="64"[^>]*/>', "", svg, count=1)
    if tiles != 1:
        raise SystemExit(f"{MARK} no longer starts with its 64 by 64 tile")
    return bare.replace('viewBox="0 0 64 64"', 'viewBox="-22 -20 108 108"', 1)


def circled(image: Image.Image) -> Image.Image:
    mask = Image.new("L", (image.width * 4, image.height * 4), 0)
    ImageDraw.Draw(mask).ellipse((0, 0, mask.width - 1, mask.height - 1), fill=255)
    out = Image.new("RGBA", image.size, (0, 0, 0, 0))
    out.paste(image, mask=mask.resize(image.size, Image.Resampling.LANCZOS))
    return out


def main() -> None:
    svg = MARK.read_text(encoding="utf-8")
    square = svg.replace(' rx="14"', "", 1)
    with sync_playwright() as p:
        page = p.chromium.launch().new_page()
        for name, edge in PNGS.items():
            drawn(page, svg, edge).save(ICONS / name)
        large = drawn(page, svg, 1024)
        for density, scale in DENSITIES.items():
            folder = ANDROID / f"mipmap-{density}"
            drawn(page, svg, round(48 * scale)).save(folder / "ic_launcher.png")
            circled(drawn(page, square, round(48 * scale))).save(folder / "ic_launcher_round.png")
            drawn(page, foreground(svg), round(108 * scale)).save(folder / "ic_launcher_foreground.png")
    large.save(ICONS / "icon.ico", sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (256, 256)])
    large.save(ICONS / "icon.icns")
    shutil.copyfile(MARK, ICONS / "poolhouse.svg")
    shutil.copyfile(MARK, ROOT / "app/phone/poolhouse.svg")


if __name__ == "__main__":
    main()
