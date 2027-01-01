"""Raster favicons for search engines (Yandex wants /favicon.ico and a 120px PNG, Google a multiple of 48px).

The glass-cube mark is light on transparent, so the rasters sit on the dark brand tile (#0b0d10, rounded) to stay readable
on white search results. Run: python scripts/make_favicons.py   (needs playwright + chromium, Pillow). Output: static/icons/.
"""
import io
import sys
from pathlib import Path

from PIL import Image
from playwright.sync_api import sync_playwright

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parents[1]
SVG = (ROOT / "brand/gptstudio-logo.svg").read_text(encoding="utf-8")
OUT = ROOT / "static/icons"
HTML = """<!doctype html><meta charset=utf-8><style>html,body{margin:0;background:transparent}
.t{width:512px;height:512px;border-radius:22%;background:#0b0d10;display:grid;place-items:center}
.t svg{width:78%;height:78%}</style><div class=t>__SVG__</div>"""


def main():
    OUT.mkdir(exist_ok=True)
    with sync_playwright() as p:
        b = p.chromium.launch()
        page = b.new_page(viewport={"width": 512, "height": 512}, device_scale_factor=1)
        page.set_content(HTML.replace("__SVG__", SVG))
        master = Image.open(io.BytesIO(page.locator(".t").screenshot(omit_background=True))).convert("RGBA")
        b.close()
    for name, size in (("favicon-48.png", 48), ("favicon-120.png", 120), ("apple-touch-icon.png", 180)):
        img = master.resize((size, size), Image.LANCZOS)
        if name == "apple-touch-icon.png":   # iOS rounds the corners itself: a full-bleed tile
            flat = Image.new("RGBA", (size, size), (11, 13, 16, 255))
            flat.alpha_composite(master.resize((int(size * .78), int(size * .78)), Image.LANCZOS), (int(size * .11), int(size * .11)))
            img = flat.convert("RGB")
        img.save(OUT / name, optimize=True)
    master.save(OUT / "favicon.ico", sizes=[(16, 16), (32, 32), (48, 48)])
    print("ok", sorted(x.name for x in OUT.iterdir()))


if __name__ == "__main__":
    main()
