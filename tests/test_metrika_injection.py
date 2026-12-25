"""Optional Yandex Metrika: the counter id is injected only when YANDEX_METRIKA_ID is a plain number, with a matching CSP; off by default."""
import os
import pathlib
import tempfile
import unittest
from unittest import mock

from aiohttp.test_utils import TestClient, TestServer

import mini_app
import web_auth as wa
import web_platform
from test_sprint6 import ENV, ROOT, FakeDB, HttpsJar, AsyncMock_submit


class MetrikaInjectionTests(unittest.IsolatedAsyncioTestCase):
    async def fetch(self, metrika, path):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        with mock.patch.dict(os.environ, {"YANDEX_METRIKA_ID": metrika}):
            platform = web_platform.WebPlatform(FakeDB(), wa.WebConfig(dict(ENV, GENERATION_STORAGE_PATH=tmp.name)))
            client = TestClient(TestServer(mini_app.build_web_app("1:T", AsyncMock_submit, root=str(ROOT), platform=platform)), cookie_jar=HttpsJar(unsafe=True))
            await client.start_server()
        self.addAsyncCleanup(client.close)
        res = await client.get(path)
        return res.status, await res.text(), res.headers.get("Content-Security-Policy", "")

    async def test_counter_meta_and_csp_only_with_a_numeric_id(self):
        for path in ("/", "/studio"):
            status, html, csp = await self.fetch("12345678", path)
            self.assertEqual(status, 200)
            self.assertEqual(html.count('<meta name="gs-ym" content="12345678">'), 1, path)
            self.assertIn("https://mc.yandex.ru", csp)
            for bad in ("", "abc", '1234"><script>', "12"):
                status, html, csp = await self.fetch(bad, path)
                self.assertNotIn("gs-ym", html, bad)
                self.assertNotIn("mc.yandex.ru", csp, bad)

    async def test_script_is_served_and_gated_by_consent(self):
        status, body, _ = await self.fetch("", "/gs-metrika.js")
        self.assertEqual(status, 200)
        self.assertIn("gs_cookie_ok", body)
        self.assertIn("reachGoal", body)
        for name in ("landing.html", "app.html"):
            html = (ROOT / name).read_text(encoding="utf-8") if hasattr(ROOT, "read_text") else pathlib.Path(ROOT, name).read_text(encoding="utf-8")
            self.assertIn("/gs-metrika.js", html)
            self.assertIn("GSMetrika.start()", html)


if __name__ == "__main__":
    unittest.main()
