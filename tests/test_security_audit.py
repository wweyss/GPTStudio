"""Security audit C1 / H1 / H2 / M2: confirmed Telegram deep links, durable Stars crediting, trusted X-Real-IP, YooKassa refunds."""
import os
import tempfile
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from sqlalchemy.engine import make_url

import main
import payment_gateways as pg
import payments
import web_auth as wa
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

    async def test_partial_then_full_refund_once_each_with_referral_revoked(self):
        first = await self.db.refund_yookassa_payment("pay-12345678", "rf-1", 4000)
        self.assertEqual((first["debited"], first["deficit"]), (400, 0))
        self.assertTrue(first["referral_revoked"]["referrer"])
        self.assertFalse((await self.db.refund_yookassa_payment("pay-12345678", "rf-1", 4000))["done"])
        self.assertEqual((await self.db.refund_yookassa_payment("pay-12345678", "rf-2", 6000))["debited"], 600)
        self.assertEqual((await self.db.balances(7))["paid_credits"], 0)

    async def test_spent_coins_go_to_review_and_never_negative(self):
        await self.db.change_balance(7, -900, "spent", paid_only=True)
        result = await self.db.refund_yookassa_payment("pay-12345678", "rf-1", 10000)
        self.assertEqual((result["debited"], result["deficit"]), (100, 900))
        self.assertFalse((await self.db.refund_yookassa_payment("pay-12345678", "rf-1", 10000))["done"])


if __name__ == "__main__":
    unittest.main()
