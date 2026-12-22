"""Support CRM triage, provider-discount promos, Kie price parsing and real reasoning capabilities (no network, no paid calls)."""
import json
import unittest
from decimal import Decimal

import ai_provider
import models_catalog as mc
import provider_prices as pp
import reasoning_caps
from web_admin import AdminMixin

OK = '{"category":"howto","needs_human":false,"suggested_reply":"Open the Video section."}'


class TriageParsingTests(unittest.TestCase):
    def parse(self, raw, text="how do I start a video?", job=False):
        return AdminMixin.parse_triage(raw, text, has_job=job)

    def test_valid_json_with_code_fence(self):
        got = self.parse("```json\n" + OK + "\n```")
        self.assertEqual((got["category"], got["needs_human"]), ("howto", False))

    def test_garbage_and_unknown_values_are_rejected(self):
        self.assertIsNone(self.parse("not json"))
        self.assertIsNone(self.parse('{"category":"other","needs_human":false,"suggested_reply":"x"}'))
        self.assertIsNone(self.parse('{"category":"howto","needs_human":"no","suggested_reply":"x"}'))

    def test_money_stuck_job_and_billing_always_need_a_human(self):
        self.assertTrue(self.parse(OK, "верните деньги")["needs_human"])
        self.assertTrue(self.parse(OK, "plain question", job=True)["needs_human"])
        self.assertTrue(self.parse('{"category":"billing","needs_human":false,"suggested_reply":"ok"}')["needs_human"])

    def test_spam_has_no_reply(self):
        self.assertEqual(self.parse('{"category":"spam","needs_human":false,"suggested_reply":"buy"}')["suggested_reply"], "")


class KiePricingTests(unittest.TestCase):
    PAGE = ('<script id="__NEXT_DATA__" type="application/json">' + json.dumps(
        {"props": {"pageProps": {"models": [{"modelName": "Veo 3.1", "credits": 60}, {"name": "Nano Banana 3", "creditCost": "8"},
                                            {"name": "No price"}]}}}) + "</script>")

    def test_next_data_is_parsed_at_half_a_cent_per_credit(self):
        got = pp.parse_kie_pricing(self.PAGE)
        self.assertEqual(Decimal(got["veo 3.1"]), Decimal("0.30"))
        self.assertEqual(Decimal(got["nano banana 3"]), Decimal("0.040"))
        self.assertNotIn("no price", got)

    def test_broken_json_gives_nothing(self):
        self.assertEqual(pp.parse_kie_pricing('<script id="__NEXT_DATA__">{oops</script>'), {})

    def test_row_matches_by_title(self):
        spec = mc.ALL["banana3"]
        self.assertEqual(pp.kie_row(spec, {"nano banana 3": "0.04"})[1], Decimal("0.04"))
        self.assertEqual(pp.kie_row(spec, {"something else": "1"}), (None, None))

    def test_kie_task_usd_and_observed_rate(self):
        self.assertEqual(pp.kie_task_usd({"creditsConsumed": 12}), Decimal("0.060"))
        pp.record_kie_usd("m/x", Decimal("0.06"))
        self.assertEqual(pp._memory["observed"]["m/x"], "0.06")
        pp._memory["observed"].pop("m/x")


class PromoTests(unittest.TestCase):
    def tearDown(self):
        pp.set_promo_state({})

    def test_discount_detected_at_15_percent_and_reset_when_it_ends(self):
        stored = {"base_api_usd": "0.10", "discount_pct": 0, "promo_active": False}
        self.assertEqual(pp.detect_promo(Decimal("0.05"), stored), (Decimal("0.10"), 50, False))
        self.assertEqual(pp.detect_promo(Decimal("0.085"), stored)[1], 15)
        base, pct, _ = pp.detect_promo(Decimal("0.09"), stored)
        self.assertEqual((base, pct), (Decimal("0.09"), 0))          # a 10% drift is not a promo: the base follows it
        self.assertEqual(pp.detect_promo(Decimal("0.10"), {"base_api_usd": "0.10", "discount_pct": 50, "promo_active": True})[1], 0)
        self.assertEqual(pp.detect_promo(Decimal("0.2"), stored)[0], Decimal("0.2"))   # and up as well
        self.assertIsNone(pp.detect_promo(Decimal("0"), stored))

    def test_hidden_promo_keeps_the_standard_price_published_one_charges_the_cut(self):
        key = "banana3"
        pp.set_promo_state({key: {"base_api_usd": "0.10", "live_api_usd": "0.05", "discount_pct": 50, "promo_active": False}})
        self.assertEqual(pp.charge_factor(key), Decimal(2))
        self.assertEqual(pp.base_factor(key), Decimal(1))
        pp.set_promo_state({key: {"base_api_usd": "0.10", "live_api_usd": "0.05", "discount_pct": 50, "promo_active": True}})
        self.assertEqual((pp.charge_factor(key), pp.base_factor(key)), (Decimal(1), Decimal(2)))
        self.assertEqual(pp.charge_factor("flux"), Decimal(1))


class SourceTests(unittest.TestCase):
    def test_primary_provider(self):
        self.assertEqual(pp.primary_provider(mc.TEXT_BY_KEY["sonnet55"]), "openrouter")
        self.assertEqual(pp.primary_provider(mc.ALL["flux31"]), "fal")

    def test_live_match_flags_fallback_without_a_row(self):
        got = pp.live_match(mc.ALL["flux31"], {"fal": {}})
        self.assertFalse(got["matched"])
        got = pp.live_match(mc.ALL["flux31"], {"fal": {mc.ALL["flux31"].model: {"unit_price": "0.04", "unit": "image"}}})
        self.assertEqual((got["matched"], got["usd"]), (True, Decimal("0.04")))


class ReasoningTests(unittest.TestCase):
    def setUp(self):
        self._saved = dict(reasoning_caps._CAPS)
        reasoning_caps._CAPS.clear()

    def tearDown(self):
        reasoning_caps._CAPS.clear()
        reasoning_caps._CAPS.update(self._saved)

    def test_support_comes_from_supported_parameters(self):
        payload = {"data": [{"id": "a/b", "supported_parameters": ["reasoning", "tools"]}, {"id": "c/d", "supported_parameters": ["tools"]}]}
        self.assertEqual(reasoning_caps.parse_support(payload), {"a/b": True, "c/d": False})

    def test_model_without_reasoning_omits_the_parameter(self):
        spec = mc.TEXT_BY_KEY["sonnet55"]
        reasoning_caps.observe_support({spec.model: False})
        self.assertEqual(reasoning_caps.mode(spec), "none")
        self.assertFalse(mc.thinking_on(spec, "high"))

    def test_off_rejected_model_is_sent_no_reasoning_field_when_off(self):
        spec = mc.TEXT_BY_KEY["sonnet55"]
        reasoning_caps.observe_support({spec.model: True})
        reasoning_caps.learn_off_rejected(spec.model)
        self.assertEqual(reasoning_caps.caps(spec), (True, False))
        self.assertFalse(mc.thinking_on(spec, False))   # Off stays off: no thinking tokens in the reserve ceiling
        body = ai_provider.request_body(_cfg(), spec.model, "fast", [], "hi",
                                        reasoning_mode="toggleable", reasoning=False, reasoning_off=False, max_tokens=4000)
        self.assertNotIn("reasoning", body)   # never effort "none" (rejected) and never a silent medium

    def test_hybrid_model_keeps_off(self):
        spec = mc.TEXT_BY_KEY["sonnet55"]
        self.assertEqual(reasoning_caps.caps(spec), (True, True))
        body = ai_provider.request_body(_cfg(), spec.model, "fast", [], "hi", reasoning_mode="toggleable", reasoning=False, max_tokens=500)
        self.assertEqual(body["reasoning"], {"effort": "low", "exclude": True})

    def test_storefront_exposes_the_flags(self):
        import asyncio
        items = {i["key"]: i for i in asyncio.run(mc.storefront())}
        self.assertIn("reasoning_off", items["sonnet55"])
        self.assertEqual(items["primary"]["reasoning"], "none")


def _cfg():
    from types import SimpleNamespace
    return SimpleNamespace(api_key="k", providers=())


if __name__ == "__main__":
    unittest.main()


# ---------------------------------------------------------------- HTTP: admin CRM actions on an in-memory ticket store
import os
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest import mock

from test_admin_trends_refs import AdminTrendCase

ADMIN = {"ADMIN_IDS": "777"}


class SupportCrmCase(AdminTrendCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        db, now = self.db, datetime.now(timezone.utc)
        db.tickets = {1: {"id": 1, "user_id": self.uid, "kind": "job_review", "text": "stuck", "status": "new", "created_at": now, "job_id": None,
                          "task_id": None, "message_id": None, "model_slot": None, "cost_credits": None, "admin_reply": None, "ai_category": None,
                          "ai_needs_human": None, "ai_draft": None, "ai_replied": False},
                      2: {"id": 2, "user_id": self.uid, "kind": "model_request", "text": "x", "status": "done", "created_at": now, "job_id": None,
                          "task_id": None, "message_id": None, "model_slot": None, "cost_credits": None, "admin_reply": None, "ai_category": None,
                          "ai_needs_human": None, "ai_draft": None, "ai_replied": False}}
        db.sent, db.notes, db.settings = [], [], {}
        db.attachments = {}
        db.tg[self.uid] = 777

        async def get_support_request(i):
            return dict(db.tickets[int(i)]) if int(i) in db.tickets else None

        async def add_support_reply(rid, author, text, status, admin_id=None):
            t = db.tickets.get(int(rid))
            if not t:
                return False
            if author == "ai" and (t["ai_replied"] or t["status"] != "new"):
                return False
            t.update(status=status, admin_reply=text, ai_replied=t["ai_replied"] or author == "ai")
            db.sent.append((author, text, status))
            return t["user_id"]

        async def delete_support_request(i, *, removed_attachments=None):
            t = db.tickets.get(int(i))
            if not t:
                return "missing"
            if t["status"] not in ("done", "rejected") and t["ai_category"] != "spam":
                return "forbidden"
            if removed_attachments is not None:
                removed_attachments.extend(a['attachment_key'] for a in db.attachments.get(int(i), []))
            del db.tickets[int(i)]
            return "deleted"

        async def get_settings(*keys):
            return {k: v for k, v in db.settings.items() if k in keys}

        async def set_setting(k, v):
            db.settings[k] = str(v)

        async def add_notification(uid, kind, title, body="", link="", ref=None):
            db.notes.append((uid, kind, body))
            return True

        async def save_ai_triage(rid, category, needs_human, draft):
            db.tickets[int(rid)].update(ai_category=category, ai_needs_human=needs_human, ai_draft=draft)

        async def support_attachments(i):
            return db.attachments.get(int(i), [])

        async def user_support_threads(owner):
            return []

        async def audit(*a, **k):
            return None
        for fn in (get_support_request, add_support_reply, delete_support_request, get_settings, set_setting, add_notification, save_ai_triage, support_attachments, user_support_threads, audit):
            setattr(db, fn.__name__, fn)

    async def call(self, method, path, **kw):
        return await self.client.request(method, path, headers=await self.hdr_csrf(), **kw)


class AdminCrmTests(SupportCrmCase):
    async def test_non_admin_sees_404_for_every_crm_route(self):
        with mock.patch.dict(os.environ, ADMIN):
            self.db.tg[self.uid] = 5
            for method, path in (("GET", "/api/admin/support/1/context"), ("GET", "/api/admin/support/1/attachment/7"), ("POST", "/api/admin/support/1/reply"), ("POST", "/api/admin/support/1/refund"),
                                 ("POST", "/api/admin/support/1/recheck"), ("DELETE", "/api/admin/support/1")):
                self.assertEqual((await self.call(method, path, json={"text": "hi"})).status, 404, path)
        self.assertEqual(len(self.db.tickets), 2)

    async def test_screenshot_is_private_and_scoped_to_ticket(self):
        import io
        from PIL import Image
        from web_storage import ResultStorage
        image = io.BytesIO()
        Image.new("RGB", (4, 4), "red").save(image, "JPEG")
        storage = ResultStorage(self.platform.config.storage_path)
        key = storage.save(image.getvalue(), "image/jpeg")
        self.db.attachments[2] = [{"id": 7, "attachment_key": key, "created_at": datetime.now(timezone.utc)}]
        with mock.patch.dict(os.environ, ADMIN):
            data = await (await self.call("GET", "/api/admin/support/2/context")).json()
            self.assertEqual(data["attachments"][0]["id"], 7)
            self.assertNotIn(key, str(data))
            response = await self.call("GET", "/api/admin/support/2/attachment/7")
            self.assertEqual(response.status, 200)
            self.assertEqual(response.headers["Content-Type"], "image/jpeg")
            self.assertIn("no-store", response.headers["Cache-Control"])
            self.assertEqual(await response.read(), image.getvalue())
            self.assertEqual((await self.call("GET", "/api/admin/support/1/attachment/7")).status, 404)
            self.db.tg[self.uid] = 5
            self.assertEqual((await self.call("GET", "/api/admin/support/2/attachment/7")).status, 404)
            self.db.tg[self.uid] = 777
            self.assertEqual((await self.call("DELETE", "/api/admin/support/2")).status, 200)
            self.assertIsNone(storage.read(key))

    async def test_web_ticket_notification_excludes_private_text(self):
        import asyncio
        from unittest.mock import AsyncMock
        self.platform.support_notify = AsyncMock()
        self.platform.triager = None
        resp = await self.call("POST", "/api/web/support", json={"kind": "ticket", "text": "PRIVATE-платёж"})
        self.assertEqual(resp.status, 200)
        await asyncio.gather(*list(self.platform._bg))
        sent = self.platform.support_notify.await_args.args[0]
        self.assertIn("№1", sent)
        self.assertNotIn("PRIVATE", sent)
        self.db.add_user_support_message = AsyncMock(return_value="ok")
        resp = await self.call("POST", "/api/web/support/1/reply", json={"text": "PRIVATE-ответ"})
        self.assertEqual(resp.status, 200)
        await asyncio.gather(*list(self.platform._bg))
        sent = self.platform.support_notify.await_args.args[0]
        self.assertIn("Дополнение", sent)
        self.assertNotIn("PRIVATE", sent)

    async def test_reply_notifies_the_user_and_marks_answered(self):
        with mock.patch.dict(os.environ, ADMIN):
            r = await self.call("POST", "/api/admin/support/1/reply", json={"text": "We are checking your task."})
            self.assertEqual((r.status, (await r.json())["status"]), (200, "answered"))
            self.assertEqual(self.db.tickets[1]["status"], "answered")
            self.assertEqual(self.db.notes[0][:2], (self.uid, "support_reply"))
            self.assertEqual((await self.call("POST", "/api/admin/support/1/reply", json={"text": "x"})).status, 400)   # too short
            self.assertEqual((await self.call("POST", "/api/admin/support/99/reply", json={"text": "hello there"})).status, 404)

    async def test_delete_only_resolved_or_spam(self):
        with mock.patch.dict(os.environ, ADMIN):
            self.assertEqual((await self.call("DELETE", "/api/admin/support/1")).status, 409)
            self.assertEqual((await self.call("DELETE", "/api/admin/support/2")).status, 200)
            self.assertNotIn(2, self.db.tickets)

    async def test_refund_and_recheck_need_a_linked_job(self):
        with mock.patch.dict(os.environ, ADMIN):
            self.assertEqual((await self.call("POST", "/api/admin/support/1/refund")).status, 404)
            self.assertEqual((await self.call("POST", "/api/admin/support/1/recheck")).status, 404)

    async def link_job(self, status, state):
        """Ticket 1 points at a job; `state` is what the job runner says after asking the provider again."""
        job = {"id": "00000000-0000-4000-8000-000000000001", "status": status, "reserved_paid": 90, "reserved_bonus": 10, "refunded": False,
               "charged_credits": None}
        self.db.tickets[1]["job_id"] = job["id"]
        self.resolved, self.rechecks = [], []

        async def support_job(job_id):
            return dict(job)

        async def resolve_reconciliation(admin_id, job_id, action, note=""):
            self.resolved.append((action, note))
            job.update(status="failed", refunded=True)
            return "refunded"

        async def recheck(job_id):
            self.rechecks.append(job_id)
            return state
        self.db.support_job, self.db.resolve_reconciliation = support_job, resolve_reconciliation
        self.platform.jobs = SimpleNamespace(recheck=recheck)

        async def set_support_status(*a, **k):
            return None
        self.db.set_support_status = set_support_status

    async def test_refund_of_a_running_job_first_asks_the_provider(self):
        for state in ("pending", "queued", "succeeded"):
            await self.link_job("running", state)
            with mock.patch.dict(os.environ, ADMIN):
                r = await self.call("POST", "/api/admin/support/1/refund")
            self.assertEqual((r.status, (await r.json())["state"]), (409, state), state)   # the provider may still finish: no blind refund
            self.assertEqual(self.resolved, [], state)
            self.assertEqual(len(self.rechecks), 1, state)

    async def test_refund_of_a_running_job_goes_through_when_there_is_nothing_to_poll(self):
        for state in ("unknown", "failed"):
            await self.link_job("running", state)
            with mock.patch.dict(os.environ, ADMIN):
                r = await self.call("POST", "/api/admin/support/1/refund")
            self.assertEqual((r.status, (await r.json())["refunded"]), (200, 100), state)
            self.assertEqual(self.resolved, [("refund", "ticket 1")], state)      # journaled once; the job row is now failed + refunded

    async def test_a_late_provider_result_cannot_be_charged_after_the_admin_refund(self):
        await self.link_job("running", "unknown")
        with mock.patch.dict(os.environ, ADMIN):
            self.assertEqual((await self.call("POST", "/api/admin/support/1/refund")).status, 200)
            again = await self.call("POST", "/api/admin/support/1/refund")        # a second click / a retry
        self.assertEqual(again.status, 409)                                         # status failed + refunded: settled at most once
        self.assertEqual(len(self.resolved), 1)

    async def test_auto_reply_switch_is_off_by_default_and_gates_the_first_reply(self):
        calls = []

        async def llm(system, prompt):
            calls.append(prompt)
            return OK
        self.platform.triager = llm
        self.db.tickets[1]["kind"] = "feedback"
        with mock.patch.dict(os.environ, ADMIN):
            self.assertFalse((await (await self.call("GET", "/api/admin/support/settings")).json())["auto_reply"])
            await self.platform.triage_ticket(1)
            self.assertEqual((self.db.tickets[1]["status"], bool(self.db.tickets[1]["ai_draft"])), ("new", True))   # draft only
            self.assertEqual(self.db.sent, [])
            await self.call("POST", "/api/admin/support/settings", json={"auto_reply": True})
            await self.platform.triage_ticket(1)
            self.assertEqual((self.db.tickets[1]["status"], self.db.sent[0][0]), ("auto", "ai"))
            await self.platform.triage_ticket(1)   # a second pass never answers twice
            self.assertEqual(len(self.db.sent), 1)

    async def test_money_ticket_is_never_auto_answered(self):
        async def llm(system, prompt):
            return OK
        self.platform.triager = llm
        self.db.tickets[1]["text"] = "refund my money please"
        self.db.settings["support_auto_reply"] = "1"
        await self.platform.triage_ticket(1)
        self.assertEqual((self.db.tickets[1]["status"], self.db.sent), ("new", []))
        self.assertTrue(self.db.tickets[1]["ai_needs_human"])


class RetryTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_400_about_reasoning_retries_once_without_reasoning(self):
        seen = []

        async def fake(config, model, mode, context, prompt, url=ai_provider.URL, **options):
            seen.append((options.get("reasoning"), options.get("reasoning_off"), options.get("reasoning_effort")))
            if len(seen) == 1:
                err = ai_provider.AIError("rejected")
                err.status, err.raw = 400, "HTTP 400: reasoning effort 'none' is not supported"
                raise err
            return "ok"
        with mock.patch.object(ai_provider, "_post_once", fake):
            out = await ai_provider._generate_once(_cfg(), "x/model-retry", "fast", [], "hi", reasoning_mode="toggleable", reasoning=False)
        self.assertEqual((out, seen), ("ok", [(False, None, None), (False, False, None)]))   # the retry omits the field: Off is never turned into «medium»
        self.assertEqual(reasoning_caps._CAPS["x/model-retry"]["off"], False)
        reasoning_caps._CAPS.pop("x/model-retry")

    async def test_other_errors_are_not_retried(self):
        async def fake(*a, **k):
            err = ai_provider.AIError("rejected")
            err.status, err.raw = 400, "HTTP 400: bad image"
            raise err
        with mock.patch.object(ai_provider, "_post_once", fake):
            with self.assertRaises(ai_provider.AIError):
                await ai_provider._generate_once(_cfg(), "x/m", "fast", [], "hi", reasoning_mode="toggleable")
