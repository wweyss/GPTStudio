"""Admin view of refusals for lack of coins: admin only, with the model's name, the request and the shortfall (no network, no database)."""
import datetime as dt
import json
import unittest
from unittest.mock import AsyncMock, MagicMock

from aiohttp.test_utils import make_mocked_request

import models_catalog as mc
import web_platform

NOW = dt.datetime(2027, 1, 2, 12, 0, tzinfo=dt.timezone.utc)
ROW = {"id": 1, "user_id": 5_000_000_000_000_007, "action": "generate", "model_slot": "flux", "need": 12, "have": 3,
       "prompt": "озвучь текст", "attempts": 2, "created_at": NOW, "last_at": NOW, "paid_after": False}
SUMMARY = {"model_slot": "flux", "action": "generate", "users": 1, "attempts": 2, "median_short": 9, "paid_users": 0}


def platform(role):
    plat = web_platform.WebPlatform.__new__(web_platform.WebPlatform)
    plat.db = MagicMock()
    plat.db.list_funds_refusals = AsyncMock(return_value=[ROW])
    plat.db.funds_refusal_summary = AsyncMock(return_value=[SUMMARY])
    plat.db.get_settings = AsyncMock(return_value={"support_moderators": "42"})
    plat.db.account_telegram_id = AsyncMock(return_value=None)
    plat.session = AsyncMock(return_value=(None if role is None else {"admin": 1, "mod": 42, "user": 7}[role], "tok"))
    plat.is_admin = AsyncMock(side_effect=lambda uid: uid == 1)
    plat.writes_ok = lambda request, token: True
    return plat


class FundsRefusalsAdminTests(unittest.IsolatedAsyncioTestCase):
    async def get(self, role):
        return await platform(role).admin_funds_refusals(make_mocked_request("GET", "/api/admin/funds-refusals"))

    async def test_admin_sees_the_model_name_request_and_shortfall(self):
        resp = await self.get("admin")
        self.assertEqual(resp.status, 200)
        body = json.loads(resp.text)
        (item,) = body["items"]
        self.assertEqual((item["model"], item["prompt"], item["short"], item["attempts"], item["paid_after"]),
                         (mc.ALL["flux"].title, "озвучь текст", 9, 2, False))
        self.assertEqual(item["author"], "#WEB-7")
        self.assertEqual(body["summary"][0]["model"], mc.ALL["flux"].title)
        self.assertEqual((body["summary"][0]["users"], body["summary"][0]["median_short"]), (1, 9))

    async def test_an_unknown_model_keeps_its_slot_name(self):
        plat = platform("admin")
        plat.db.list_funds_refusals = AsyncMock(return_value=[{**ROW, "model_slot": "gone_model"}])
        body = json.loads((await plat.admin_funds_refusals(make_mocked_request("GET", "/api/admin/funds-refusals"))).text)
        self.assertEqual(body["items"][0]["model"], "gone_model")

    async def test_moderators_strangers_and_guests_get_nothing(self):
        self.assertEqual((await self.get("mod")).status, 403)   # user requests are not for the support scope
        self.assertEqual((await self.get("user")).status, 404)
        self.assertEqual((await self.get(None)).status, 404)

    async def test_the_route_is_registered(self):
        with open(web_platform.__file__, encoding="utf-8") as f:
            self.assertTrue('add("GET", "/api/admin/funds-refusals", self.admin_funds_refusals)' in f.read())


if __name__ == "__main__":
    unittest.main()
