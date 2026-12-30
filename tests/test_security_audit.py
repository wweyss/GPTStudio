"""Security audit C1 / H1 / H2 / M2: confirmed Telegram deep links, durable Stars crediting, trusted X-Real-IP, YooKassa refunds."""
import io
import os
import tempfile
import unittest
from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from sqlalchemy.engine import make_url

import database
import main
import margin_watchdog
import mini_app
import models_catalog as mc
import payment_gateways as pg
import payments
import web_auth as wa
import web_jobs
import web_platform
from database import Database, query
from test_checkout import CheckoutTests, Gateway, PayDB
from test_payments import fixed_rate, payment

SECRET = "s" * 40
ENV = {"WEB_PLATFORM_ENABLED": "1", "WEB_SESSION_SECRET": SECRET}


def person(uid=7):
    return SimpleNamespace(id=uid, username="u", full_name="U")


class DeepLinkTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        env = patch.dict(os.environ, ENV)
        env.start()
        self.addCleanup(env.stop)
        main.db = MagicMock()
        for name, value in (("ensure_user", 0), ("balances", {"paid_credits": 0, "bonus_credits": 0, "balance": 0}),
                            ("confirm_telegram_challenge", True), ("telegram_account", 7), ("telegram_challenge_kind", "telegram_link")):
            setattr(main.db, name, AsyncMock(return_value=value))
        main._code_tries.clear()

    def start(self, args):
        msg = SimpleNamespace(from_user=person(), text="/start " + args, answer=AsyncMock())
        return msg, main.start(msg, SimpleNamespace(args=args))

    def callback(self, data):
        return SimpleNamespace(data=data, from_user=person(), answer=AsyncMock(), message=SimpleNamespace(edit_text=AsyncMock()))

    async def test_start_only_warns_and_shows_the_browser_code(self):
        for args, code in (("web_abcDEF-_1234", "abcDEF-_1234"), ("weblogin_123456", "123456")):
            for kind, word in (("telegram_login", "Вход на сайт"), ("telegram_link", "Привязка Telegram")):
                main.db.telegram_challenge_kind.return_value = kind
                msg, run = self.start(args)
                await run
                text = msg.answer.await_args.args[0]
                self.assertIn(word, text)
                self.assertIn(wa.verify_hint(code, SECRET), text)
        main.db.confirm_telegram_challenge.assert_not_awaited()

    async def test_login_confirms_by_button_and_link_needs_two(self):
        main.db.telegram_challenge_kind.return_value = "telegram_login"
        await main.web_confirm(self.callback("webauth:1:123456"))
        main.db.confirm_telegram_challenge.assert_awaited_once_with(wa.challenge_hmac("123456", SECRET), 7)
        main.db.confirm_telegram_challenge.reset_mock()
        main.db.telegram_challenge_kind.return_value = "telegram_link"
        first = self.callback("webauth:1:123456")
        await main.web_confirm(first)
        main.db.confirm_telegram_challenge.assert_not_awaited()
        self.assertEqual(first.message.edit_text.await_args.kwargs["reply_markup"].inline_keyboard[0][0].callback_data, "webauth:2:123456")
        await main.web_confirm(self.callback("webauth:0:"))
        main.db.confirm_telegram_challenge.assert_not_awaited()
        await main.web_confirm(self.callback("webauth:2:123456"))
        main.db.confirm_telegram_challenge.assert_awaited_once()

    async def test_deep_links_are_rate_limited(self):
        for _ in range(8):
            msg, run = self.start("weblogin_000000")
            await run
        self.assertEqual(main.db.telegram_challenge_kind.await_count, 5)
        self.assertIn("Слишком много попыток", msg.answer.await_args.args[0])


class StarsRecoveryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        fixed_rate(self)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = folder.name
        for p in (patch.dict(os.environ, {"RESULT_STORAGE_PATH": self.root}), patch.object(main, "STARS_RETRY_DELAYS", (0, 0, 0)),
                  patch.object(main, "WebConfig", lambda: SimpleNamespace(storage_path=self.root))):
            p.start()
            self.addCleanup(p.stop)
        main.db = MagicMock()
        main.db.ensure_user = AsyncMock(return_value=0)
        main.db.balances = AsyncMock(return_value={"paid_credits": 1000, "bonus_credits": 0, "balance": 1000})
        main.profiles.clear()
        self.bot = SimpleNamespace(send_message=AsyncMock(), get_star_transactions=AsyncMock(return_value=SimpleNamespace(transactions=[])))

    def message(self):
        return SimpleNamespace(from_user=person(), successful_payment=payment(), answer=AsyncMock(), bot=self.bot)

    async def test_transient_error_is_retried(self):
        main.db.credit_stars_payment = AsyncMock(side_effect=[OSError("db"), True])
        await main.successful_payment(self.message())
        self.assertEqual(main.db.credit_stars_payment.await_count, 2)
        self.assertEqual(payments.load_pending(self.root), [])

    async def test_outage_is_persisted_then_credited_by_the_loop(self):
        main.db.credit_stars_payment = AsyncMock(side_effect=OSError("db"))
        msg = self.message()
        await main.successful_payment(msg)
        self.assertIn("зачисление задерживается", msg.answer.await_args.args[0])
        self.assertEqual(payments.load_pending(self.root)[0]["telegram_payment_charge_id"], "ch1")
        await main.reconcile_stars(self.bot)                      # still down: the record stays
        self.assertEqual(len(payments.load_pending(self.root)), 1)
        main.db.credit_stars_payment = AsyncMock(return_value=True)
        await main.reconcile_stars(self.bot)
        main.db.credit_stars_payment.assert_awaited_once_with(7, 1000, 92, "ch1", intent_id=None)
        self.assertEqual(payments.load_pending(self.root), [])

    async def test_transaction_list_credits_missed_but_not_refunded_or_old(self):
        now = datetime(2026, 12, 22, tzinfo=timezone.utc)

        def tx(ident, days=0, refund=False):
            partner = SimpleNamespace(type="user", transaction_type="invoice_payment", invoice_payload="topup:p1000:7",
                                      user=main.types.User(id=7, is_bot=False, first_name="U"))
            return SimpleNamespace(id=ident, amount=92, date=datetime.fromtimestamp(now.timestamp() - days * 86400, timezone.utc),
                                   source=None if refund else partner, receiver=partner if refund else None)
        self.bot.get_star_transactions.return_value = SimpleNamespace(
            transactions=[tx("missed"), tx("old", days=30), tx("back"), tx("back", refund=True)])
        main.db.credit_stars_payment = AsyncMock(return_value=True)
        await main.reconcile_stars(self.bot, now=now)
        main.db.credit_stars_payment.assert_awaited_once_with(7, 1000, 92, "missed", intent_id=None)


class ProxyTrustTests(unittest.TestCase):
    def ip(self, peer):
        return web_platform.client_ip(SimpleNamespace(remote=peer, headers={"X-Real-IP": "203.0.113.5"}))

    def test_only_configured_peers_may_set_the_client_ip(self):
        with patch.dict(os.environ, {"TRUSTED_PROXY_IPS": ""}):
            self.assertEqual((self.ip("127.0.0.1"), self.ip("::1")), ("203.0.113.5", "203.0.113.5"))
            for peer in ("172.18.0.1", "10.0.0.2", "192.168.1.1", "172.217.1.1"):
                self.assertEqual(self.ip(peer), peer)
        with patch.dict(os.environ, {"TRUSTED_PROXY_IPS": "127.0.0.1,172.16.0.0/12"}):
            self.assertEqual(self.ip("172.31.255.1"), "203.0.113.5")
            for peer in ("172.32.0.1", "172.15.0.1", "172.217.1.1"):
                self.assertEqual(self.ip(peer), peer)


class RefundWebhookTests(CheckoutTests):
    async def refund(self, status="succeeded", result=None):
        self.db.refund_yookassa_payment = AsyncMock(return_value=result or {"done": True, "debited": 5000, "deficit": 0})

        async def get_refund(_, rid):
            return {"id": rid, "status": status, "payment_id": "pay-12345678", "amount": {"value": "500.00", "currency": "RUB"}}
        with patch.object(pg.YooKassa, "get_refund", get_refund):
            return await self.client.post("/api/webhooks/yookassa", json={"event": "refund.succeeded", "object": {"id": "rf-12345678", "amount": "forged"}})

    async def test_refund_is_reread_from_the_api_before_debiting(self):
        self.assertEqual((await self.refund()).status, 200)
        self.db.refund_yookassa_payment.assert_awaited_once_with("pay-12345678", "rf-12345678", 50000)
        self.assertEqual((await self.refund(status="canceled")).status, 200)
        self.db.refund_yookassa_payment.assert_not_awaited()

    async def test_refund_before_crediting_asks_for_a_retry(self):
        intent = await self.db.create_payment_intent(1, "yookassa", "p5000", 5000, 50000, "RUB")
        Gateway.payment = {"id": "pay-12345678", "metadata": {"intent_id": intent["id"]}}
        self.assertEqual((await self.refund(result={"unknown": True})).status, 503)


for _name in [n for n in dir(CheckoutTests) if n.startswith("test_")]:
    setattr(RefundWebhookTests, _name, None)   # inherited for the fixtures only
del CheckoutTests


@unittest.skipUnless(os.environ.get("TEST_DATABASE_URL"), "needs disposable PostgreSQL (TEST_DATABASE_URL)")
class RefundLedgerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        url = os.environ["TEST_DATABASE_URL"]
        parsed = make_url(url)
        if parsed.database != "gptstudio_test" or parsed.username != "gptstudio_ci":
            self.fail("Refusing to reset a non-test database")
        self.db = Database(url)
        self.addAsyncCleanup(self.db.close)
        await self.db.init()
        async with self.db.engine.begin() as conn:
            await query(conn, "TRUNCATE payment_intents, auth_identities, ledger, wallets, preferences, users CASCADE")
        await self.db.ensure_user(1, "friend")
        await self.db.ensure_user(7, "t", 1)
        intent = await self.db.create_payment_intent(7, "yookassa", "p1000", 1000, 10000, "RUB")
        await self.db.set_intent_external(intent["id"], "pay-12345678")   # as checkout does; refunds find the intent by it
        await self.db.credit_stars_payment(7, 1000, 10000, "yk:pay-12345678", intent_id=intent["id"], currency="RUB", provider="yookassa")

    async def test_split_and_simultaneous_replays(self):
        import asyncio
        refund = self.db.refund_yookassa_payment
        results = await asyncio.gather(*(refund("pay-12345678", key, n)
                                         for key, n in [("a", 501), ("b", 499)] * 2))
        self.assertEqual(sum(r["done"] for r in results), 2)
        self.assertEqual(sum(r["debited"] for r in results), 100)
        self.assertEqual((await self.db.balances(7))["paid_credits"], 900)

    async def test_ten_kopecks_and_last_kopeck(self):
        for i in range(10):
            result = await self.db.refund_yookassa_payment("pay-12345678", str(i), 1)
            self.assertEqual(result["debited"], int(i == 0))
        await self.db.refund_yookassa_payment("pay-12345678", "almost", 9989)
        self.assertTrue(await self.db.has_net_deposit(7))
        self.assertTrue((await self.db.refund_yookassa_payment("pay-12345678", "last", 1))["done"])
        self.assertFalse(await self.db.has_net_deposit(7))

    async def test_cash_report_uses_each_event_time_including_shortfalls(self):
        from datetime import timedelta
        async def db_time():
            async with self.db.engine.connect() as conn:
                return (await query(conn, "SELECT clock_timestamp()")).scalar_one()
        start = await db_time() - timedelta(seconds=1)
        await self.db.change_balance(7, -1000, "spent", paid_only=True)
        for _ in range(2):
            await self.db.refund_yookassa_payment("pay-12345678", "first", 4000)
        boundary = await db_time()
        await self.db.change_balance(7, 1000, "new deposit")
        await self.db.refund_yookassa_payment("pay-12345678", "second", 6000)
        end = await db_time() + timedelta(seconds=1)
        for a, b, expected in [(start, boundary, 40), (boundary, end, 60), (start, end, 100)]:
            self.assertEqual((await self.db.yookassa_day_sums(a, b))["yk_refund_rub"], expected)
        self.assertEqual((await self.db.balances(7))["paid_credits"], 400)

    async def test_legacy_partial_goes_to_review_without_debit(self):
        async with self.db.engine.begin() as conn:
            await query(conn, "UPDATE payment_intents SET note='refund:prior=51;', refunded_at=now()")
        self.assertFalse((await self.db.refund_yookassa_payment("pay-12345678", "prior", 501))["done"])
        self.assertEqual((await self.db.refund_yookassa_payment("pay-12345678", "new", 499))["debited"], 0)
        async with self.db.engine.connect() as conn:
            self.assertEqual((await query(conn, "SELECT status FROM payment_intents")).scalar_one(), "reconciliation")

    async def test_partial_then_full_refund_once_each_with_referral_revoked(self):
        first = await self.db.refund_yookassa_payment("pay-12345678", "rf-1", 4000)
        self.assertEqual((first["debited"], first["deficit"]), (400, 0))
        self.assertEqual(first["referral_revoked"], {"referrer": 0, "user": 0})   # a partial refund never takes the referral bonus back
        self.assertFalse((await self.db.refund_yookassa_payment("pay-12345678", "rf-1", 4000))["done"])
        last = await self.db.refund_yookassa_payment("pay-12345678", "rf-2", 6000)   # the refund that completes the payment revokes it, once
        self.assertEqual(last["debited"], 600)
        self.assertTrue(last["referral_revoked"]["referrer"])
        self.assertEqual((await self.db.balances(7))["paid_credits"], 0)

    async def test_net_deposit_ignores_grants_and_fully_refunded_payments(self):
        await self.db.change_balance(1, 500, "bonus grant")
        self.assertFalse(await self.db.has_net_deposit(1))   # coins without a charge_id are not a deposit
        self.assertTrue(await self.db.has_net_deposit(7))
        await self.db.refund_yookassa_payment("pay-12345678", "rf-1", 4000)
        self.assertTrue(await self.db.has_net_deposit(7))    # partially refunded
        await self.db.refund_yookassa_payment("pay-12345678", "rf-2", 6000)
        self.assertFalse(await self.db.has_net_deposit(7))

    async def test_net_deposit_after_a_stars_refund_of_spent_coins(self):
        await self.db.credit_stars_payment(1, 100, 10, "stars_charge_1")   # no payment intent (an old invoice)
        self.assertTrue(await self.db.has_net_deposit(1))
        await self.db.change_balance(1, -(await self.db.balances(1))["paid_credits"], "spent", paid_only=True)
        await self.db.refund_stars_payment(1, "stars_charge_1")
        self.assertFalse(await self.db.has_net_deposit(1))

    async def test_trend_pass_is_charged_once_from_paid_coins_only(self):
        label = "Экспорт тренда «wanko-mero»"
        await self.db.change_balance(1, 500, "grant")
        self.assertEqual(await self.db.buy_trend_pass(1, 15, label), "charged")
        self.assertEqual(await self.db.buy_trend_pass(1, 15, label), "owned")
        self.assertTrue(await self.db.has_trend_pass(1, label))
        self.assertEqual((await self.db.balances(1))["paid_credits"], 485)
        self.assertEqual(await self.db.buy_trend_pass(1, 10**6, "other"), "funds")

    async def test_spent_coins_go_to_review_and_never_negative(self):
        await self.db.change_balance(7, -900, "spent", paid_only=True)
        result = await self.db.refund_yookassa_payment("pay-12345678", "rf-1", 10000)
        self.assertEqual((result["debited"], result["deficit"]), (100, 900))
        self.assertFalse((await self.db.refund_yookassa_payment("pay-12345678", "rf-1", 10000))["done"])




class LocalCutoutTests(unittest.TestCase):
    """«Удалить фон» → «Быстро»: flat fee, zero API cost, only a really transparent PNG from the studio."""

    def png(self, mode, alpha=None):
        from PIL import Image
        im = Image.new(mode, (8, 8), "red")
        if alpha is not None:
            im.putpixel((0, 0), (0, 0, 0, alpha))
        out = io.BytesIO()
        im.save(out, "PNG")
        return out.getvalue()

    def form(self, data, browser=True, **fields):
        base = {"action": "photo_edit", "request_id": "0" * 32, "edit_tier": "local", "edit_preset": "rmbg"}
        return mini_app.validate_form({**base, **fields}, [data], browser=browser)

    def test_only_one_png_of_the_rmbg_scenario_in_the_studio(self):
        png = self.png("RGBA", 0)
        self.assertEqual(self.form(png)["edit_tier"], "local")
        for bad in (dict(browser=False), dict(edit_preset="hd"), dict(edit_preset="rmbg,hd"), dict(count="2")):
            with self.assertRaises(mini_app.FormError):
                self.form(png, **bad)
        with self.assertRaises(mini_app.FormError):
            self.form(b"\xff\xd8\xff" + b"0" * 32)

    def test_transparency_is_verified_on_the_server(self):
        self.assertTrue(web_jobs._transparent_png(self.png("RGBA", 0)))
        self.assertFalse(web_jobs._transparent_png(self.png("RGBA")))   # fully opaque
        self.assertFalse(web_jobs._transparent_png(self.png("RGB")))
        self.assertFalse(web_jobs._transparent_png(b"not a png"))

    def test_fee_is_configurable_and_bounded(self):
        for raw, coins in (("", 15), ("20", 20), ("0", 15), ("-5", 15), ("1000", 15), ("abc", 15)):
            with patch.dict(os.environ, {"RMBG_LOCAL_CREDITS": raw}):
                self.assertEqual(mc.rmbg_local_credits(), coins)
        self.assertNotIn(mc.RMBG_LOCAL, mc.CATALOG)
        self.assertNotIn("local", mc.EDIT_TIERS)

    def test_zero_cost_is_not_a_margin_anomaly(self):
        row = {"credits_charged": 15, "api_usd": Decimal(0), "api_usd_estimated": False, "model": "local/u2netp"}
        self.assertEqual(margin_watchdog.evaluate(row, Decimal(85))["anomalies"], [])
        self.assertEqual(margin_watchdog.evaluate({**row, "model": "google/x"}, Decimal(85))["anomalies"], ["missing_cost"])


class NetDepositRowTests(unittest.TestCase):
    def test_fully_refunded(self):
        row = {"amount": 1000, "provider": "yookassa", "note": None, "refunded_at": None, "marked": False, "taken": 0}
        self.assertFalse(database._fully_refunded(row))
        self.assertFalse(database._fully_refunded({**row, "note": "refund:a=400;", "taken": 400, "refunded_at": "x"}))
        self.assertTrue(database._fully_refunded({**row, "note": "refund:a=400;refund:b=600;", "taken": 100}))
        stars = {**row, "provider": "telegram_stars"}
        self.assertFalse(database._fully_refunded(stars))
        for proof in ({"refunded_at": "x"}, {"marked": True}, {"taken": 5}):
            self.assertTrue(database._fully_refunded({**stars, **proof}))


if __name__ == "__main__":
    unittest.main()
