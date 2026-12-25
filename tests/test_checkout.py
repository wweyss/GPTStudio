"""RUB (YooKassa) and crypto checkout: consent, frozen intent with the legal edition, authoritative status re-read, idempotent crediting."""
import hashlib
import hmac
import datetime as dt
import json
import unittest
from unittest import mock

import payment_gateways as pg
from database import PaymentMismatch
from test_sprint6 import ORIGIN, FakeDB, PlatformCase

LEGAL = {"LEGAL_APPROVED": "1", "LEGAL_SELLER_NAME": "Иванов И. И.", "LEGAL_TAX_ID": "123456789012", "LEGAL_LOCATION": "Москва",
         "LEGAL_SUPPORT_EMAIL": "s@example.test", "LEGAL_EFFECTIVE_DATE": "2026-12-20", "YOOKASSA_SHOP_ID": "1", "YOOKASSA_SECRET_KEY": "k",
         "CRYPTOBOT_TOKEN": "tok"}


class PayDB(FakeDB):
    def __init__(self):
        super().__init__()
        self.intents, self.credited, self.failed = {}, {}, []

    async def create_payment_intent(self, uid, provider, key, credits, amount_minor, currency, *, idempotency_key=None, legal=None, receipt_email=None):
        for i in self.intents.values():
            if i["user_id"] == uid and i.get("idem") == idempotency_key:
                return i
        iid = f"00000000-0000-4000-8000-{len(self.intents) + 1:012d}"
        self.intents[iid] = {"id": iid, "user_id": uid, "provider": provider, "package_key": key, "credits": credits, "amount_minor": amount_minor,
                             "currency": currency, "status": "pending", "idem": idempotency_key, "legal": legal, "external_id": None,
                             "note": None, "receipt_email": receipt_email, "created_at": dt.datetime.now(dt.timezone.utc)}
        return self.intents[iid]

    async def recent_pending_intents(self, uid, provider, minutes=10):
        return [i for i in self.intents.values() if i["user_id"] == uid and i["provider"] == provider and i["status"] in ("created", "pending")]

    async def set_intent_note(self, iid, note):
        self.intents[str(iid)]["note"] = note

    async def set_intent_external(self, iid, external, status=None):
        self.intents[str(iid)]["external_id"] = external
        return True

    async def intent_status(self, iid, status, note=None):
        self.failed.append((str(iid), status))

    async def payment_intent(self, iid):
        return self.intents.get(str(iid))

    async def operations(self, uid, limit=50):
        return []

    async def usage_counts(self, uid):
        return {}

    async def active_sessions(self, uid):
        return []

    async def pending_intents(self, uid, limit=5):
        return [dict(i) for i in self.intents.values()
                if i["user_id"] == uid and i["status"] in ("created", "pending") and i["external_id"]]

    async def credit_stars_payment(self, uid, credits, amount, charge, *, intent_id=None, currency="XTR", provider="telegram_stars", reason=None):
        intent = self.intents[str(intent_id)]
        if intent["provider"] != provider or intent["amount_minor"] != amount or intent["currency"] != currency or intent["user_id"] != uid:
            raise PaymentMismatch("x")
        if charge in self.credited:
            return False
        self.credited[charge] = credits
        intent["status"] = "paid"
        return True


class Gateway:
    created = []
    payment = {}

    @classmethod
    def patch(cls):
        async def create_payment(self, intent, title, return_url, email=None, embedded=False):
            cls.created.append((intent, email))
            if embedded:
                return {"id": "2f0c1e5b-000f-5000-8000-1a2b3c4d5e6f", "token": "ct-abc", "url": None}
            return {"id": "2f0c1e5b-000f-5000-8000-1a2b3c4d5e6f", "url": "https://yoomoney.ru/checkout/payments/v2/contract?orderId=1"}

        async def get_payment(self, pid):
            return cls.payment
        return (mock.patch.object(pg.YooKassa, "create_payment", create_payment), mock.patch.object(pg.YooKassa, "get_payment", get_payment))


class CheckoutTests(PlatformCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.db.__class__ = PayDB
        self.db.intents, self.db.credited, self.db.failed = {}, {}, []
        Gateway.created = []
        self.env = mock.patch.dict("os.environ", LEGAL)
        self.env.start()
        self.patches = list(Gateway.patch())
        for p in self.patches:
            p.start()

    async def asyncTearDown(self):
        for p in self.patches:
            p.stop()
        self.env.stop()
        await super().asyncTearDown()

    async def pay(self, body, method="yookassa"):
        body = {"email": "buyer@example.com", **body} if method == "yookassa" else body   # the receipt e-mail is mandatory for YooKassa
        return await self.client.post(f"/api/web/topup/{method}", json=body, headers={**ORIGIN, "X-CSRF-Token": await self.csrf()})

    async def test_fresh_pending_exposes_resume_and_expired_does_not(self):
        import web_platform as wp
        now = dt.datetime.now(dt.timezone.utc)
        base = {"id": "00000000-0000-4000-8000-000000000001", "provider": "yookassa", "credits": 2500, "amount_minor": 25000}
        fresh = wp.public_pending({**base, "created_at": now - dt.timedelta(minutes=3)})
        old = wp.public_pending({**base, "created_at": now - dt.timedelta(minutes=12)})
        self.assertEqual(fresh["intent"], base["id"])
        self.assertTrue(fresh["pending"] and fresh["expires_at"])
        self.assertNotIn("intent", old)
        self.assertTrue(old["expired"] and not old["pending"])
        self.assertNotIn("intent", wp.public_pending({**base, "provider": "cryptobot", "created_at": now}))

    async def test_consent_is_required_and_the_package_must_exist(self):
        await self.login()
        self.assertEqual((await self.pay({"package": "p1000"})).status, 400)
        self.assertEqual((await self.pay({"package": "p1000", "consent": "yes"})).status, 400)
        self.assertEqual((await self.pay({"package": "p999", "consent": True})).status, 400)
        self.assertEqual(self.db.intents, {})

    async def test_anonymous_and_unapproved_legal_cannot_pay(self):
        self.assertEqual((await self.client.post("/api/web/topup/yookassa", json={"package": "p1000", "consent": True}, headers=ORIGIN)).status, 401)
        await self.login()
        with mock.patch.dict("os.environ", {"LEGAL_APPROVED": "0"}):
            self.assertEqual((await self.pay({"package": "p1000", "consent": True})).status, 503)
        self.assertEqual(self.db.intents, {})

    async def test_checkout_freezes_server_price_and_the_legal_edition(self):
        await self.login()
        r = await self.pay({"package": "p5000", "consent": True, "credits": 99999999, "rub": 1})   # client-sent price is ignored
        body = await r.json()
        self.assertEqual((r.status, body["ok"]), (200, True))
        self.assertTrue(body["url"].startswith("https://"))
        intent = next(iter(self.db.intents.values()))
        self.assertEqual((intent["credits"], intent["amount_minor"], intent["currency"], intent["provider"]), (5000, 50000, "RUB", "yookassa"))
        self.assertEqual(len(intent["legal"]["hash"]), 64)

    async def test_receipt_email_is_required_and_forwarded(self):
        await self.login()
        for bad in ("no-at-sign", "a@"):
            r = await self.pay({"package": "p1000", "consent": True, "email": bad})
            self.assertEqual((r.status, (await r.json())["code"]), (400, "email_invalid"), bad)
        self.assertEqual((self.db.intents, Gateway.created), ({}, []))   # no orphan intent, nothing sent to YooKassa
        r = await self.pay({"package": "p1000", "consent": True, "email": " Buyer@Example.com "})
        self.assertEqual(r.status, 200)
        self.assertEqual(Gateway.created[-1][1], "Buyer@Example.com")
        self.assertEqual(Gateway.created[-1][0]["receipt_email"], "Buyer@Example.com")   # saved on the intent for the receipt mail

    async def test_blank_receipt_email_does_not_block_payment(self):
        await self.login()
        for blank in (None, "", " "):
            r = await self.pay({"package": "p1000", "consent": True, "email": blank, "request_id": f"req-blank-{id(blank)}"})
            self.assertEqual(r.status, 200, blank)
            self.assertFalse(Gateway.created[-1][1])
            self.assertFalse(Gateway.created[-1][0]["receipt_email"])

    async def test_embedded_returns_confirmation_token_not_url(self):
        await self.login()
        r = await self.pay({"package": "p1000", "consent": True, "embedded": True})
        data = await r.json()
        self.assertEqual((r.status, data["confirmation_token"]), (200, "ct-abc"))
        self.assertNotIn("url", data)
        r = await self.pay({"package": "p1000", "consent": True, "embedded": "yes", "request_id": "other-key-1"})
        self.assertIn("url", await r.json())   # only a literal true selects the widget

    async def test_custom_amount_is_priced_by_the_server(self):
        await self.login()
        r = await self.pay({"amount_rub": 50, "consent": True, "credits": 99999999, "rub": 1})
        self.assertEqual((r.status, (await r.json())["ok"]), (200, True))
        intent = next(iter(self.db.intents.values()))
        self.assertEqual((intent["package_key"], intent["credits"], intent["amount_minor"], intent["currency"]), ("custom", 500, 5000, "RUB"))
        r = await self.pay({"amount_rub": 1234, "consent": True, "request_id": "custom-0002-abcd"})
        self.assertEqual(r.status, 200)
        self.assertEqual(sorted(i["credits"] for i in self.db.intents.values()), [500, 12340])

    async def test_custom_amount_rejects_bad_values(self):
        await self.login()
        for bad in (49, 0, -50, 50001, 50.5, "100", True, None, [100]):
            self.assertEqual((await self.pay({"amount_rub": bad, "consent": True})).status, 400, bad)
        self.assertEqual((await self.pay({"amount_rub": 100})).status, 400)   # consent still required
        self.assertEqual((await self.pay({"amount_rub": 100, "consent": True}, method="crypto")).status, 400)   # YooKassa only
        self.assertEqual(self.db.intents, {})

    async def test_topup_lists_custom_limits_and_no_stars_on_the_site(self):
        body = await (await self.client.get("/api/web/topup")).json()
        self.assertEqual(body["custom"], {"min": 50, "max": 50000})
        self.assertFalse(body["methods"]["stars"])

    async def test_status_endpoint_is_owner_only_and_follows_the_intent(self):
        await self.login()
        iid = (await (await self.pay({"package": "p1000", "consent": True})).json())["intent"]
        read = lambda i: self.client.get(f"/api/web/topup/status?intent={i}")
        self.assertEqual((await (await read(iid)).json())["status"], "pending")
        self.db.intents[iid]["status"] = "paid"
        body = await (await read(iid)).json()
        self.assertEqual((body["status"], body["credits"], body["rub"]), ("paid", 1000, 100))
        self.db.intents[iid]["status"] = "cancelled"
        self.assertEqual((await (await read(iid)).json())["status"], "cancelled")
        self.db.intents[iid]["user_id"] += 1   # somebody else's payment
        self.assertEqual((await read(iid)).status, 404)
        self.assertEqual((await read("nope")).status, 404)

    async def test_identical_fresh_pending_payment_is_reused(self):
        await self.login()
        a = await (await self.pay({"amount_rub": 100, "consent": True, "request_id": "req-aaaaaaaa"})).json()
        b = await (await self.pay({"amount_rub": 100, "consent": True, "request_id": "req-bbbbbbbb"})).json()
        self.assertEqual(a["intent"], b["intent"])
        self.assertEqual(len(self.db.intents), 1)
        c = await (await self.pay({"amount_rub": 150, "consent": True, "request_id": "req-cccccccc"})).json()   # another amount -> new intent
        self.assertNotEqual(a["intent"], c["intent"])
        d = await (await self.pay({"amount_rub": 100, "consent": True, "email": "other@example.com", "request_id": "req-dddddddd"})).json()   # another e-mail
        self.assertNotIn(d["intent"], (a["intent"], c["intent"]))
        self.db.intents[a["intent"]]["created_at"] -= dt.timedelta(minutes=6)   # older than 5 minutes: not reused
        e = await (await self.pay({"amount_rub": 100, "consent": True, "request_id": "req-eeeeeeee"})).json()
        self.assertNotEqual(a["intent"], e["intent"])

    async def test_too_many_unfinished_payments_are_rate_limited(self):
        await self.login()
        for n in range(5):
            r = await self.pay({"amount_rub": 100 + n, "consent": True, "request_id": f"req-limit-{n:03d}"})
            self.assertEqual(r.status, 200)
        r = await self.pay({"amount_rub": 500, "consent": True, "request_id": "req-limit-999"})
        self.assertEqual(r.status, 429)
        self.assertIn("Слишком много незавершённых платежей", (await r.json())["error"])
        self.assertEqual(len(self.db.intents), 5)
        r = await self.pay({"amount_rub": 100, "consent": True, "request_id": "req-limit-again"})   # a fresh duplicate is still served
        self.assertEqual(r.status, 200)

    async def test_pending_payment_is_listed_until_it_is_credited(self):
        await self.login()
        iid = (await (await self.pay({"package": "p1000", "consent": True})).json())["intent"]
        ops = (await (await self.client.get("/api/profile/overview")).json())["operations"]
        self.assertEqual([(o["pending"], o["amount"], o["reason"]) for o in ops], [(True, 1000, "Пополнение ЮKassa")])
        self.db.intents[iid]["status"] = "paid"
        self.assertEqual((await (await self.client.get("/api/profile/overview")).json())["operations"], [])

    def test_history_reason_hides_provider_payment_ids(self):
        from web_platform import public_reason
        self.assertEqual(public_reason("Пополнение ЮKassa (платёж 32bf5680-000f-5001-a000-1c23f2b0cd78)"), "Пополнение ЮKassa")
        self.assertEqual(public_reason("Пополнение криптовалютой (счёт 123456)"), "Пополнение криптовалютой")

    async def webhook(self, status="succeeded", value="500.00", intent_id=None, event="payment.succeeded"):
        await self.login()
        await self.pay({"package": "p5000", "consent": True})
        iid = intent_id or next(iter(self.db.intents))
        Gateway.payment = {"id": "2f0c1e5b-000f-5000-8000-1a2b3c4d5e6f", "status": status, "paid": status == "succeeded",
                           "amount": {"value": value, "currency": "RUB"}, "metadata": {"intent_id": iid}}
        return await self.client.post("/api/webhooks/yookassa", json={"event": event, "object": {"id": Gateway.payment["id"]}})

    async def test_webhook_credits_once_even_when_delivered_twice(self):
        first = await self.webhook()
        second = await self.client.post("/api/webhooks/yookassa", json={"event": "payment.succeeded", "object": {"id": Gateway.payment["id"]}})
        self.assertEqual((await first.json())["result"], "credited")
        self.assertEqual((await second.json())["result"], "duplicate")
        self.assertEqual(self.db.credited, {"yk:2f0c1e5b-000f-5000-8000-1a2b3c4d5e6f": 5000})

    async def test_webhook_never_trusts_the_body_amount_or_status(self):
        resp = await self.webhook(value="1.00")                                   # the API says 1 RUB for a 500 RUB intent
        self.assertEqual((await resp.json())["result"], "mismatch")
        self.assertEqual(self.db.credited, {})

    async def test_pending_and_cancelled_payments_credit_nothing(self):
        await self.webhook(status="pending")
        self.assertEqual(self.db.credited, {})
        resp = await self.client.post("/api/webhooks/yookassa", json={"event": "payment.canceled", "object": {"id": "2f0c1e5b-000f-5000-8000-1a2b3c4d5e6f"}})
        Gateway.payment["status"] = "canceled"
        self.assertEqual(resp.status, 200)
        self.assertEqual(self.db.credited, {})

    async def test_bot_checkout_tags_intent_and_webhook_confirms_in_telegram(self):
        from payments import PACKAGES
        sent = []

        async def notify(uid, text):
            sent.append((uid, text))
        self.platform.user_notify = notify
        await self.login()
        uid = next(iter(self.db.users)) if getattr(self.db, "users", None) else 1
        url = await self.platform.bot_checkout(uid, PACKAGES["p5000"], "GPTStudio_bot")
        self.assertTrue(url.startswith("https://"))
        intent = next(iter(self.db.intents.values()))
        self.assertEqual((intent["note"], intent["provider"], intent["amount_minor"], intent["credits"]), ("bot", "yookassa", 50000, 5000))
        Gateway.payment = {"id": "2f0c1e5b-000f-5000-8000-1a2b3c4d5e6f", "status": "succeeded", "paid": True,
                           "amount": {"value": "500.00", "currency": "RUB"}, "metadata": {"intent_id": intent["id"]}}
        hook = lambda: self.client.post("/api/webhooks/yookassa", json={"event": "payment.succeeded", "object": {"id": Gateway.payment["id"]}})
        self.assertEqual((await (await hook()).json())["result"], "credited")
        await hook()   # duplicate delivery: no second message
        self.assertEqual(len(sent), 1)
        self.assertIn("500 ₽", sent[0][1])
        self.assertIn("+5000", sent[0][1])

    async def test_site_payment_sends_no_telegram_message(self):
        sent = []

        async def notify(uid, text):
            sent.append(text)
        self.platform.user_notify = notify
        await self.webhook()
        self.assertEqual(sent, [])

    async def test_crypto_webhook_needs_a_valid_signature(self):
        body = json.dumps({"update_type": "invoice_paid", "payload": {"invoice_id": 7}}).encode()
        bad = await self.client.post("/api/webhooks/cryptobot", data=body, headers={"crypto-pay-api-signature": "00"})
        self.assertEqual(bad.status, 403)
        key = hashlib.sha256(b"tok").digest()
        sig = hmac.new(key, body, hashlib.sha256).hexdigest()
        with mock.patch.object(pg.CryptoPay, "get_invoice", mock.AsyncMock(return_value={"status": "active", "invoice_id": 7})):
            ok = await self.client.post("/api/webhooks/cryptobot", data=body, headers={"crypto-pay-api-signature": sig})
        self.assertEqual(ok.status, 200)
        self.assertEqual(self.db.credited, {})


class GatewayUnitTests(unittest.TestCase):
    def test_receipt_and_money_shapes(self):
        intent = {"amount_minor": 50000}
        receipt = pg.YooKassa.receipt(intent, "GPT Studio", "a@b.test")
        self.assertEqual(receipt["items"][0]["amount"], {"value": "500.00", "currency": "RUB"})
        self.assertEqual((receipt["items"][0]["payment_subject"], receipt["items"][0]["payment_mode"]), ("service", "full_payment"))
        self.assertIsNone(pg.YooKassa.receipt(intent, "x", None))
        self.assertEqual(pg.minor_from("500.00"), 50000)

    def test_create_payment_embedded_body_and_token(self):
        import asyncio
        sent = {}

        async def fake(method, url, **kw):
            sent.update(kw["json"])
            conf = kw["json"]["confirmation"]
            return {"id": "2f0c1e5b-000f-5000-8000-1a2b3c4d5e6f", "confirmation": {"type": conf["type"], "confirmation_token": "ct-1", "confirmation_url": "https://yoomoney.ru/x"}}
        gw = pg.YooKassa("shop", "key")
        intent = {"id": 1, "user_id": 2, "amount_minor": 10000}
        with mock.patch.object(pg, "_request", fake):
            out = asyncio.run(gw.create_payment(intent, "t", "https://x.ru/r", "a@b.test", embedded=True))
            self.assertEqual(sent["confirmation"], {"type": "embedded"})
            self.assertEqual(out["token"], "ct-1")
            out = asyncio.run(gw.create_payment(intent, "t", "https://x.ru/r", "a@b.test"))
            self.assertEqual(sent["confirmation"]["type"], "redirect")
            self.assertTrue(out["url"].startswith("https://"))

    def test_yookassa_ip_ranges(self):
        self.assertTrue(pg.yookassa_ip_ok("185.71.76.5"))
        self.assertFalse(pg.yookassa_ip_ok("8.8.8.8"))
        self.assertFalse(pg.yookassa_ip_ok("not an ip"))


if __name__ == "__main__":
    unittest.main()
