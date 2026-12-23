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
    plat.db.user_email = AsyncMock(return_value=None)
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


def jreq(method, path, body=None, **match):
    req = make_mocked_request(method, path, match_info=match)
    req.json = AsyncMock(return_value=body if body is not None else {})
    return req


class DeskExtrasTests(unittest.IsolatedAsyncioTestCase):
    async def test_queue_all_flag_author_id_and_unread(self):
        plat = platform("mod")
        plat.db.support_desk_queue = AsyncMock(return_value=[
            {"id": 1, "user_id": 77, "kind": "chat", "channel": "chat", "status": "done", "text": "hi", "contact_hint": None, "last_author": "user", "last_text": "x", "age_s": 5, "unread": 3}])
        body = json.loads((await plat.admin_support_queue(make_mocked_request("GET", "/api/admin/support/queue?all=1"))).text)
        plat.db.support_desk_queue.assert_awaited_once_with(closed=False, include_all=True)
        self.assertEqual((body["items"][0]["author_id"], body["items"][0]["unread"]), (77, 3))

    async def desk(self, role, **ticket):
        plat = platform(role)
        base = {"id": 9, "user_id": 77, "kind": "chat", "text": "q", "status": "new", "job_id": None, "ai_draft": "Черновик", "ai_replied": False,
                "created_at": __import__("datetime").datetime(2026, 1, 1)}
        plat.db.get_support_request = AsyncMock(return_value={**base, **ticket})
        plat.db.support_thread = AsyncMock(return_value={"channel": "chat", "contact": "", "messages": [
            {"id": 5, "author": "user", "text": "скрин", "at": "2026-01-01T00:00:00", "source": "web", "has_attachment": True}]})
        plat.db.balances = AsyncMock(return_value={"paid_credits": 1, "bonus_credits": 2})
        plat.db.account_telegram_id = AsyncMock(return_value=555)
        plat.db.user_email = AsyncMock(return_value="a@b.c")
        long_error = "E" * 400
        plat.db.user_recent_jobs = AsyncMock(return_value=[
            {"id": "j1", "model_slot": "x", "status": "failed", "error": long_error, "created_at": __import__("datetime").datetime(2026, 1, 1), "charged_credits": None, "refunded": False, "reserved": 30},
            {"id": "j2", "model_slot": "x", "status": "running", "error": None, "created_at": __import__("datetime").datetime(2026, 1, 1), "charged_credits": None, "refunded": False, "reserved": 20}])
        return json.loads((await plat.admin_support_desk(make_mocked_request("GET", "/api/admin/support/9/desk", match_info={"rid": "9"}))).text), long_error

    async def test_desk_context_attachment_full_error_and_ai_draft(self):
        body, long_error = await self.desk("admin")
        self.assertEqual((body["user"]["telegram_id"], body["user"]["email"]), (555, "a@b.c"))
        self.assertTrue(body["messages"][0]["has_attachment"])
        self.assertEqual(body["user"]["jobs"][0]["error"], long_error)
        self.assertEqual([j["refundable"] for j in body["user"]["jobs"]], [False, True])  # a failed job is already settled
        self.assertEqual((body["can_credit"], body["ai_draft"]), (True, "Черновик"))

    async def test_moderator_sees_no_credit_or_job_refund_controls(self):
        body, _ = await self.desk("mod")
        self.assertFalse(body["can_credit"])
        self.assertFalse(any(j["refundable"] for j in body["user"]["jobs"]))

    async def test_ai_draft_hidden_once_replied_or_closed(self):
        for extra in ({"ai_replied": True}, {"status": "done"}):
            body, _ = await self.desk("admin", **extra)
            self.assertEqual(body["ai_draft"], "")


class QuickCreditTests(unittest.IsolatedAsyncioTestCase):
    GOOD = {"amount": 100, "reason": "компенсация сбоя", "idempotency_key": "abcd1234-efgh"}

    def plat(self, role="admin", owner=77, outcome="credited"):
        plat = platform(role)
        plat.db.get_support_request = AsyncMock(return_value={"id": 9, "user_id": owner, "status": "new"})
        plat.db.admin_credit_once = AsyncMock(return_value=outcome)
        plat.db.balances = AsyncMock(return_value={"paid_credits": 100, "bonus_credits": 0})
        return plat

    async def call(self, plat, body):
        return await plat.admin_support_credit(jreq("POST", "/api/admin/support/9/credit", body, rid="9"))

    async def test_moderator_is_forbidden_and_nothing_is_written(self):
        plat = self.plat("mod")
        self.assertEqual((await self.call(plat, self.GOOD)).status, 403)
        plat.db.admin_credit_once.assert_not_awaited()

    async def test_strangers_get_404_and_bad_csrf_403(self):
        self.assertEqual((await self.call(self.plat("user"), self.GOOD)).status, 404)
        plat = self.plat()
        plat.writes_ok = lambda request, token: False
        self.assertEqual((await self.call(plat, self.GOOD)).status, 403)
        plat.db.admin_credit_once.assert_not_awaited()

    async def test_amount_must_be_a_capped_integer(self):
        for bad in ("100", 100.5, True, 0, -5, 5001, None, [1]):
            plat = self.plat()
            self.assertEqual((await self.call(plat, {**self.GOOD, "amount": bad})).status, 400, bad)
            plat.db.admin_credit_once.assert_not_awaited()
        plat = self.plat()
        self.assertEqual((await self.call(plat, {**self.GOOD, "amount": 5000})).status, 200)

    async def test_reason_and_idempotency_key_are_required(self):
        for patch in ({"reason": "  "}, {"reason": "x" * 201}, {"idempotency_key": None}, {"idempotency_key": "short"}, {"idempotency_key": "bad key!bad key!"}):
            plat = self.plat()
            self.assertEqual((await self.call(plat, {**self.GOOD, **patch})).status, 400, patch)
            plat.db.admin_credit_once.assert_not_awaited()

    async def test_guest_ticket_is_rejected(self):
        plat = self.plat(owner=None)
        self.assertEqual((await self.call(plat, self.GOOD)).status, 400)
        plat.db.admin_credit_once.assert_not_awaited()

    async def test_credit_and_duplicate_replay(self):
        body = json.loads((await self.call(self.plat(), self.GOOD)).text)
        self.assertEqual((body["ok"], body["credited"], body["duplicate"], body["paid"]), (True, 100, False, 100))
        plat = self.plat(outcome="duplicate")
        body = json.loads((await self.call(plat, self.GOOD)).text)
        self.assertEqual((body["duplicate"], body["credited"]), (True, 0))
        plat.db.admin_credit_once.assert_awaited_once_with(1, 77, 100, "abcd1234-efgh", "компенсация сбоя", 9)

    async def test_missing_wallet_is_404(self):
        self.assertEqual((await self.call(self.plat(outcome="missing"), self.GOOD)).status, 404)


class JobRefundTests(unittest.IsolatedAsyncioTestCase):
    JID = "11111111-1111-1111-1111-111111111111"

    def plat(self, role="admin", job_owner=77, status="queued"):
        plat = platform(role)
        plat.jobs = None
        plat.db.get_support_request = AsyncMock(return_value={"id": 9, "user_id": 77, "status": "new"})
        plat.db.support_job = AsyncMock(return_value={"id": self.JID, "user_id": job_owner, "status": status, "refunded": False, "charged_credits": None,
                                                       "reserved_paid": 25, "reserved_bonus": 5})
        plat.db.resolve_reconciliation = AsyncMock(return_value="refunded")
        plat.db.set_support_status = AsyncMock()
        plat.deliver_support_reply = AsyncMock(return_value=True)
        return plat

    async def call(self, plat, jid=None):
        return await plat.admin_support_job_refund(jreq("POST", "/x", {}, rid="9", jid=jid or self.JID))

    async def test_moderator_forbidden(self):
        plat = self.plat("mod")
        self.assertEqual((await self.call(plat)).status, 403)
        plat.db.resolve_reconciliation.assert_not_awaited()

    async def test_refunds_the_owners_unsettled_job_once_without_closing(self):
        plat = self.plat()
        body = json.loads((await self.call(plat)).text)
        self.assertEqual((body["ok"], body["refunded"]), (True, 30))
        plat.db.resolve_reconciliation.assert_awaited_once()
        plat.db.set_support_status.assert_not_awaited()

    async def test_other_customers_job_bad_id_and_settled_job_are_rejected(self):
        for plat, jid, code in ((self.plat(job_owner=5), None, 404), (self.plat(), "not-a-uuid", 404), (self.plat(status="succeeded"), None, 409)):
            self.assertEqual((await self.call(plat, jid)).status, code)
            plat.db.resolve_reconciliation.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
