"""2D trend templates: data, static serving and the server side of the watermark-free export."""
import json
import os
import unittest
from decimal import Decimal
from unittest import mock

import mini_app
import models_catalog as mc
from test_sprint6 import ORIGIN, FakeDB, PlatformCase, ROOT


class TemplateTests(unittest.TestCase):
    def test_every_listed_template_is_complete_and_servable(self):
        with open(os.path.join(ROOT, "static", "trends", "index.json"), encoding="utf-8") as handle:
            entries = json.load(handle)["templates"]
        self.assertIn("wanko-mero", mini_app.trend_templates())
        for entry in entries:
            folder = os.path.join(ROOT, "static", "trends", entry["dir"])
            self.assertTrue(mini_app.TREND_FOLDER.fullmatch(entry["dir"]))
            with open(os.path.join(folder, "template.json"), encoding="utf-8") as handle:
                tpl = json.load(handle)
            self.assertEqual(tpl["id"], entry["id"])
            self.assertEqual((tpl["canvas"]["w"], tpl["canvas"]["h"]), (1080, 1920))
            for preset in tpl["presets"]:
                self.assertTrue(mini_app.TREND_FILE.fullmatch(preset["file"]))
                self.assertTrue(os.path.isfile(os.path.join(folder, preset["file"])))
            for layer in tpl["layers"]:
                times = [k["t"] for k in layer["keys"]]
                self.assertEqual(times, sorted(times))
                self.assertLess(times[-1], tpl["canvas"]["duration"])

    def test_export_price_setting(self):
        for raw, coins in (("", 15), ("20", 20), ("0", 0), ("-1", 15), ("9999", 15), ("x", 15)):
            with mock.patch.dict(os.environ, {"TREND_EXPORT_CREDITS": raw}):
                self.assertEqual(mini_app.trend_export_credits(), coins)


class QualityPriceTests(unittest.IsolatedAsyncioTestCase):
    async def test_quality_edit_is_priced_like_nano_banana_pro(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            q = await mc.quote(mc.ALL["edit_quality"], {}, Decimal(85), {})
        self.assertEqual(q.credits, 231)
        self.assertTrue(mc.ALL["edit_quality"].paid_only)


class PassDB(FakeDB):
    deposit, funds, bought = False, True, 0
    passes = frozenset()

    async def has_net_deposit(self, uid):
        return self.deposit

    async def has_trend_pass(self, uid, label):
        return label in self.passes

    async def buy_trend_pass(self, uid, price, label):
        if not self.funds:
            return "funds"
        self.bought += price
        self.passes = self.passes | {label}
        return "charged"


class ExportEndpointTests(PlatformCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.db = self.platform.db = PassDB()

    async def buy(self, template="wanko-mero", csrf=True):
        headers = {**ORIGIN, **({"X-CSRF-Token": await self.csrf()} if csrf else {})}
        return await self.client.post("/api/web/trend-export", json={"template": template}, headers=headers)

    async def test_guest_csrf_and_unknown_template_are_refused(self):
        response = await self.client.post("/api/web/trend-export", json={"template": "wanko-mero"}, headers=ORIGIN)
        self.assertEqual(response.status, 401)
        await self.login()
        self.assertEqual((await self.buy(csrf=False)).status, 403)
        self.assertEqual((await self.buy("../etc")).status, 404)
        self.assertEqual(self.db.bought, 0)

    async def test_deposit_then_funds_then_one_charge(self):
        await self.login()
        response = await self.buy()
        self.assertEqual((response.status, (await response.json())["code"]), (402, "deposit_required"))
        self.db.deposit, self.db.funds = True, False
        response = await self.buy()
        self.assertEqual((response.status, (await response.json())["code"]), (402, "funds"))
        self.db.funds = True
        self.assertEqual((await (await self.buy()).json())["charged"], 15)
        self.assertEqual((await (await self.buy()).json())["charged"], 0)
        self.assertEqual(self.db.bought, 15)
        state = await (await self.client.get("/api/web/trend-export?template=wanko-mero")).json()
        self.assertTrue(state["unlocked"])

    async def test_price_zero_sells_nothing(self):
        await self.login()
        self.db.deposit = True
        with mock.patch.dict(os.environ, {"TREND_EXPORT_CREDITS": "0"}):
            self.assertEqual((await self.buy()).status, 409)
        self.assertEqual(self.db.bought, 0)

    async def test_files_are_served_from_the_template_folder_only(self):
        for path, status in (("/static/trends/index.json", 200), ("/static/trends/wanko-cats/template.json", 200),
                             ("/static/trends/wanko-cats/cat1.png", 200), ("/gs-trend.js", 200),
                             ("/static/trends/wanko-cats/track.mp3", 404), ("/static/trends/wanko-cats/README.md", 404)):
            self.assertEqual((await self.client.get(path)).status, status, path)


if __name__ == "__main__":
    unittest.main()
