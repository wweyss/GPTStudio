import os
import re
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from mini_app import build_web_app  # noqa: E402

PAGES = ("landing.html", "app.html", "glossary.html", "index.html", os.path.join("docs", "index.html"))


def read(name):
    with open(os.path.join(ROOT, name), encoding="utf-8") as f:
        return f.read()


class SelfHostedFontsTests(unittest.IsolatedAsyncioTestCase):
    async def test_css_and_woff2_are_served_with_long_cache(self):
        from aiohttp.test_utils import TestClient, TestServer
        css_text = read(os.path.join("static", "fonts", "fonts.css"))
        files = sorted(set(re.findall(r"/static/fonts/([a-z0-9-]+\.woff2)", css_text)))
        self.assertTrue(files)
        async with TestClient(TestServer(build_web_app("1:test", None, root=ROOT))) as client:
            r = await client.get("/static/fonts/fonts.css")
            self.assertEqual((r.status, r.headers["Content-Type"].split(";")[0]), (200, "text/css"))
            self.assertIn("immutable", r.headers["Cache-Control"])
            for name in files:
                r = await client.get("/static/fonts/" + name)
                self.assertEqual((r.status, r.headers["Content-Type"]), (200, "font/woff2"), name)
                self.assertEqual((await r.read())[:4], b"wOF2", name)
            for bad in ("missing.woff2", "Roboto.woff2", "..%2Fmini_app.py", "fonts.css.map", "a.ttf"):
                self.assertEqual((await client.get("/static/fonts/" + bad)).status, 404, bad)

    def test_fonts_css_swaps_and_has_cyrillic(self):
        css_text = read(os.path.join("static", "fonts", "fonts.css"))
        faces = re.findall(r"@font-face\{[^}]*\}", css_text)
        self.assertTrue(faces)
        for face in faces:
            self.assertIn("font-display:swap", face)
        for family in ("Roboto", "Montserrat", "JetBrains Mono", "Andika"):
            self.assertTrue(any(family in f and "U+0400" in f for f in faces), family + " has no Cyrillic face")

    def test_pages_do_not_use_google_fonts(self):
        for name in PAGES:
            text = read(name)
            self.assertNotIn("fonts.googleapis.com", text, name)
            self.assertNotIn("fonts.gstatic.com", text, name)
        for name in ("landing.html", "app.html", "glossary.html"):
            self.assertIn('href="/static/fonts/fonts.css"', read(name), name)

    def test_no_render_blocking_third_party_scripts(self):
        for name in PAGES:
            for tag in re.findall(r"<script\b[^>]*\bsrc=[\"']https?://[^>]*>", read(name)):
                self.assertRegex(tag, r"\b(?:async|defer)\b", name + ": " + tag)

    def test_csp_does_not_allow_google_fonts(self):
        with open(os.path.join(ROOT, "mini_app.py"), encoding="utf-8") as f:
            self.assertNotIn("fonts.g", f.read())


if __name__ == "__main__":
    unittest.main()
