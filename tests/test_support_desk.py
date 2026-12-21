"""Support moderator role: a scoped `support` gate and the 2-pane desk endpoints (no network, no database)."""
import ast
import json
import os
import unittest
from unittest.mock import AsyncMock, MagicMock

from aiohttp.test_utils import make_mocked_request

import web_platform

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SUPPORT_HANDLERS = {"admin_panel_bundle", "admin_support_list", "admin_support_status", "admin_support_context", "admin_support_file",
                    "admin_support_attachment", "admin_support_reply", "admin_support_queue", "admin_support_desk"}


def platform(role, moderators="42"):
    plat = web_platform.WebPlatform.__new__(web_platform.WebPlatform)
    plat.db = MagicMock()
    plat.db.get_settings = AsyncMock(return_value={"support_moderators": moderators})
    plat.db.account_telegram_id = AsyncMock(return_value=None)
    plat.db.audit = AsyncMock()
    plat.db.set_setting = AsyncMock()
    plat.session = AsyncMock(return_value=(None if role is None else {"admin": 1, "mod": 42, "user": 7}[role], "tok"))
    plat.is_admin = AsyncMock(side_effect=lambda uid: uid == 1)
    plat.writes_ok = lambda request, token: True
    return plat


class GateTests(unittest.IsolatedAsyncioTestCase):
    async def gate(self, role, scope="admin", write=False):
        uid, denied = await platform(role).admin_gate(make_mocked_request("GET", "/api/admin/x"), write, scope=scope)
        return uid, denied.status if denied else None

    async def test_moderator_only_gets_the_support_scope(self):
        self.assertEqual(await self.gate("mod", "support"), (42, None))
        self.assertEqual(await self.gate("mod", "support", write=True), (42, None))
        for scope in ("admin",):   # finance, prices, broadcast, trends, moderators ... all use the default scope
            self.assertEqual(await self.gate("mod", scope), (None, 403))
            self.assertEqual(await self.gate("mod", scope, write=True), (None, 403))

    async def test_strangers_and_anonymous_see_nothing(self):
        for role in ("user", None):
            for scope in ("admin", "support"):
                self.assertEqual(await self.gate(role, scope), (None, 404))

    async def test_admin_passes_both_scopes(self):
        self.assertEqual(await self.gate("admin"), (1, None))
        self.assertEqual(await self.gate("admin", "support"), (1, None))

    async def test_moderator_can_be_matched_by_telegram_id(self):
        plat = platform("user", moderators="555")
        plat.db.account_telegram_id = AsyncMock(return_value=555)
        self.assertTrue(await plat.is_support_moderator(7))
        self.assertFalse(await platform("user", moderators="").is_support_moderator(7))

    async def test_moderator_cannot_hand_out_the_role(self):
        plat = platform("mod")
        req = make_mocked_request("POST", "/api/admin/support/moderators")
        req.json = AsyncMock(return_value={"add": "7"})
        self.assertEqual((await plat.admin_support_moderators(req)).status, 403)
        plat.db.set_setting.assert_not_awaited()


class ScopeAuditTests(unittest.TestCase):
    def test_only_the_support_handlers_use_the_support_scope(self):
        found = set()
        for name in ("web_admin.py", "web_platform.py"):
            with open(os.path.join(ROOT, name), encoding="utf-8") as fh:
                tree = ast.parse(fh.read())
            for fn in ast.walk(tree):
                if isinstance(fn, ast.AsyncFunctionDef):
                    for call in ast.walk(fn):
                        if isinstance(call, ast.Call) and getattr(call.func, "attr", "") == "admin_gate" and any(k.arg == "scope" for k in call.keywords):
                            found.add(fn.name)
        self.assertEqual(found, SUPPORT_HANDLERS)


class DeskEndpointTests(unittest.IsolatedAsyncioTestCase):
    async def test_queue_flags_unanswered_customers_and_counts_waiting(self):
        plat = platform("mod")
        plat.db.support_desk_queue = AsyncMock(return_value=[
            {"id": 1, "user_id": 5000000000000003, "kind": "chat", "channel": "chat", "status": "new", "text": "hi", "contact_hint": None, "last_author": "user", "last_text": "помогите", "age_s": 125},
            {"id": 2, "user_id": None, "kind": "chat", "channel": "chat", "status": "answered", "text": "q", "contact_hint": "a@b.c", "last_author": "admin", "last_text": "ok", "age_s": 900}])
        body = json.loads((await plat.admin_support_queue(make_mocked_request("GET", "/api/admin/support/queue"))).text)
        self.assertEqual(body["waiting"], 1)
        self.assertEqual((body["items"][0]["waiting_s"], body["items"][1]["waiting"], body["items"][1]["author"]), (125, False, "a@b.c"))

    async def test_desk_is_read_only_and_refund_is_for_super_admins_only(self):
        for role, can in (("mod", False), ("admin", True)):
            plat = platform(role)
            plat.db.get_support_request = AsyncMock(return_value={"id": 9, "user_id": 77, "kind": "job_error", "text": "не вышло", "status": "new", "job_id": "j1",
                                                                   "created_at": __import__("datetime").datetime(2026, 1, 1)})
            plat.db.support_thread = AsyncMock(return_value={"channel": "ticket", "contact": "", "messages": []})
            plat.db.balances = AsyncMock(return_value={"paid_credits": 10, "bonus_credits": 5})
            plat.db.user_recent_jobs = AsyncMock(return_value=[{"id": "j1", "model_slot": "x", "status": "failed", "error": "boom", "created_at": __import__("datetime").datetime(2026, 1, 1),
                                                                "charged_credits": None, "refunded": False}])
            req = make_mocked_request("GET", "/api/admin/support/9/desk", match_info={"rid": "9"})
            body = json.loads((await plat.admin_support_desk(req)).text)
            self.assertEqual((body["can_refund"], body["user"]["paid"], body["messages"][0]["text"]), (can, 10, "не вышло"))
            self.assertEqual(body["user"]["jobs"][0]["error"], "boom")


if __name__ == "__main__":
    unittest.main()
