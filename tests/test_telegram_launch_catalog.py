import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from aiohttp.test_utils import TestClient, TestServer

import main
import mini_app


class TelegramLaunchTests(unittest.IsolatedAsyncioTestCase):
    async def test_root_distinguishes_telegram_frame_from_landing(self):
        platform = SimpleNamespace(config=SimpleNamespace(enabled=True), install=Mock())
        with tempfile.TemporaryDirectory() as root, patch("studio_drafts.install"):
            Path(root, "index.html").write_text("mini")
            Path(root, "landing.html").write_text("landing")
            app = mini_app.build_web_app("test", AsyncMock(), root=root, platform=platform)
            async with TestClient(TestServer(app)) as client:
                frame = await client.get("/", headers={"Sec-Fetch-Dest": "iframe"})
                self.assertEqual(await frame.text(), "mini")
                self.assertEqual(frame.headers["Content-Security-Policy"],
                                 "frame-ancestors https://web.telegram.org")
                normal = await client.get("/")
                self.assertEqual(await normal.text(), "landing")
                self.assertIn("frame-ancestors 'none'", normal.headers["Content-Security-Policy"])
                for response in (normal, frame):
                    self.assertIn("Sec-Fetch-Dest", response.headers["Vary"])
                self.assertEqual(await (await client.get("/?tok=test")).text(), "mini")

    async def run_catalog(self, message, card):
        async def handler(event, data):
            return await main.catalog(event)

        with patch.object(main, "register", AsyncMock()), patch.object(main, "navigate", AsyncMock()), \
                patch.object(main, "catalog_card", card), patch.object(main, "catalog_buttons", return_value=None):
            await main.profile_middleware(handler, message, {})

    async def test_delivery_timeout_does_not_send_second_message(self):
        message = SimpleNamespace(text=main.CATALOG, from_user=SimpleNamespace(id=1),
                                  answer=AsyncMock(side_effect=asyncio.TimeoutError))
        with self.assertRaises(asyncio.TimeoutError):
            await self.run_catalog(message, AsyncMock(return_value="card"))
        message.answer.assert_awaited_once_with("card", reply_markup=None)

    async def test_preparation_timeout_still_explained(self):
        message = SimpleNamespace(text=main.CATALOG, from_user=SimpleNamespace(id=1), answer=AsyncMock())
        await self.run_catalog(message, AsyncMock(side_effect=asyncio.TimeoutError))
        message.answer.assert_awaited_once()
        self.assertIn("долго отвечает", message.answer.await_args.args[0])
