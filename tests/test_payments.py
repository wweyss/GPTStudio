import os
import json
import unittest
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from sqlalchemy.engine import make_url

import cbr_rate
import main
import payments
from database import Database, query
from payments import PACKAGES, invoice_kwargs, package_from_payload, payment_valid

CBR = Decimal("83.7233")   # every Stars price below is ceil(RUB / (0.013 x CBR)) at this rate
EXPECTED = [(1000, 92), (2500, 230), (5000, 460), (10000, 919), (25000, 2297)]  # 10 credits = 1 RUB; 100/250/500/1000/2500 RUB


def fixed_rate(case):
    patcher = patch.object(cbr_rate, "last_known", return_value=CBR)
    patcher.start()
    case.addCleanup(patcher.stop)


def payment(key="p1000", uid=7, currency="XTR", amount=None, charge="ch1"):
    pkg = PACKAGES[key]
    return SimpleNamespace(invoice_payload=f"topup:{key}:{uid}", currency=currency,
                           total_amount=pkg.stars if amount is None else amount, telegram_payment_charge_id=charge)


class InvoiceTests(unittest.TestCase):
    def setUp(self):
        fixed_rate(self)

    def test_package_table(self):
        self.assertEqual([(p.credits, p.stars) for p in PACKAGES.values()], EXPECTED)

    def test_stars_never_sell_below_the_rub_nominal(self):
        for usd_rub in (Decimal("60"), Decimal("83.7233"), Decimal("85"), Decimal("101.3")):
            rate = Decimal("0.013") * usd_rub
            for p in PACKAGES.values():
                stars = payments.stars_for_rub(p.rub, usd_rub)
                self.assertGreaterEqual(stars * rate, p.rub, (p.key, usd_rub))   # the seller always gets at least the nominal
                self.assertLess((stars - 1) * rate, p.rub, (p.key, usd_rub))     # and the price is the tightest such integer

    def test_stars_follow_the_cbr_rate_and_the_manual_override(self):
        self.assertEqual(payments.stars_for_rub(100, Decimal("100")), 77)   # 100 / 1.3
        with patch.object(cbr_rate, "last_known", return_value=Decimal("100")):
            self.assertEqual(PACKAGES["p1000"].stars, 77)
        with patch.dict(os.environ, {"STAR_RUB_RATE": "2"}):
            self.assertEqual(PACKAGES["p1000"].stars, 50)

    def test_invoice_is_stars(self):
        kw = invoice_kwargs(7, PACKAGES["p2500"])
        self.assertEqual(kw["currency"], "XTR")
        self.assertEqual(kw["provider_token"], "")
        self.assertEqual([(p.amount) for p in kw["prices"]], [230])
        self.assertEqual(kw["payload"], "topup:p2500:7")

    def test_payload_bound_to_user_and_package(self):
        self.assertIs(package_from_payload("topup:p1000:7", 7), PACKAGES["p1000"])
        for bad in ("topup:p1000:8", "topup:p999:7", "x:p1000:7", "garbage", None):
            self.assertIsNone(package_from_payload(bad, 7))

    def test_payment_validation(self):
        self.assertIs(payment_valid(payment(), 7), PACKAGES["p1000"])
        self.assertIsNone(payment_valid(payment(currency="USD"), 7))
        self.assertIsNone(payment_valid(payment(amount=1), 7))
        self.assertIsNone(payment_valid(payment(), 8))


class HandlerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        fixed_rate(self)
        main.db = MagicMock()
        main.db.ensure_user = AsyncMock(return_value=0)
        main.db.balances = AsyncMock(return_value={"paid_credits": 100, "bonus_credits": 50, "balance": 150})
        main.db.create_payment_intent = AsyncMock(return_value={"id": "11111111-1111-4111-8111-111111111111"})
        main.profiles.clear()

    def message(self, pay):
        return SimpleNamespace(from_user=SimpleNamespace(id=7, username=None, full_name="x"), successful_payment=pay, answer=AsyncMock())

    async def test_success_credits_paid_and_sends_receipt(self):
        main.db.credit_stars_payment = AsyncMock(return_value=True)
        msg = self.message(payment())
        await main.successful_payment(msg)
        main.db.credit_stars_payment.assert_awaited_once_with(7, 1000, 92, "ch1", intent_id=None)
        self.assertIn("Зачислено на основной баланс", msg.answer.await_args.args[0])

    async def test_duplicate_is_silent(self):
        main.db.credit_stars_payment = AsyncMock(return_value=False)
        msg = self.message(payment())
        await main.successful_payment(msg)
        msg.answer.assert_not_awaited()

    async def test_tampered_amount_not_credited(self):
        main.db.credit_stars_payment = AsyncMock()
        msg = self.message(payment(amount=1))
        await main.successful_payment(msg)
        main.db.credit_stars_payment.assert_not_awaited()

    async def test_pre_checkout(self):
        ok = SimpleNamespace(from_user=SimpleNamespace(id=7), answer=AsyncMock(), **{k: v for k, v in vars(payment()).items() if k != "telegram_payment_charge_id"})
        await main.pre_checkout(ok)
        ok.answer.assert_awaited_once_with(ok=True)
        bad = SimpleNamespace(from_user=SimpleNamespace(id=8), answer=AsyncMock(), invoice_payload="topup:p1000:7", currency="XTR", total_amount=92)
        await main.pre_checkout(bad)
        self.assertFalse(bad.answer.await_args.kwargs["ok"])

    async def test_profile_split_and_refresh(self):
        user = SimpleNamespace(id=7, username="test", full_name="Test")
        self.assertEqual(await main.register(user), 150)
        self.assertEqual(main.profiles[7]["paid_credits"], 100)
        self.assertEqual(main.profiles[7]["bonus_credits"], 50)
        self.assertEqual(main.profiles[7]["balance"], 150)
        self.assertEqual(len(main.profiles[7]["packages"]), 5)
        main.db.balances.return_value = {"paid_credits": 400, "bonus_credits": 50, "balance": 450}
        await main.refresh_balance(7)
        self.assertEqual((main.profiles[7]["paid_credits"], main.profiles[7]["bonus_credits"], main.profiles[7]["balance"]), (400, 50, 450))

    async def test_mini_app_topup_invoice_only_after_authentication(self):
        from test_mini_app import signed, TOKEN
        msg = self.message(None)
        msg.answer_invoice = AsyncMock()
        msg.web_app_data = SimpleNamespace(data=json.dumps({"action": "topup", "package": "p5000", "init_data": signed()}))
        with patch.dict(os.environ, {"BOT_TOKEN": TOKEN}):
            await main.mini_app_data(msg)
            kw = msg.answer_invoice.await_args.kwargs
            self.assertEqual((kw["currency"], kw["prices"][0].amount, kw["payload"]), ("XTR", 460, "pi:11111111-1111-4111-8111-111111111111"))
            msg.answer_invoice.reset_mock()
            msg.web_app_data.data = json.dumps({"action": "topup", "package": "p5000", "init_data": signed(user_id=8)})
            await main.mini_app_data(msg)
            msg.answer_invoice.assert_not_awaited()

    async def test_keyboard_topup_with_empty_init_data(self):
        from mini_app import build_profile_url
        from urllib.parse import parse_qs, urlsplit
        from test_mini_app import TOKEN
        q = parse_qs(urlsplit(build_profile_url("https://example.com/app", {"id": 7}, TOKEN)).query)
        payload = {"action": "topup", "package": "p1000", "init_data": "",
                   "profile_data": q["data"][0], "profile_sig": q["sig"][0]}
        msg = self.message(None)
        msg.answer_invoice = AsyncMock()
        msg.web_app_data = SimpleNamespace(data=json.dumps(payload))
        with patch.dict(os.environ, {"BOT_TOKEN": TOKEN}):
            await main.mini_app_data(msg)
            self.assertEqual(msg.answer_invoice.await_args.kwargs["prices"][0].amount, 92)
            msg.answer_invoice.reset_mock()
            msg.from_user.id = 8
            await main.mini_app_data(msg)
            msg.answer_invoice.assert_not_awaited()

    async def test_buy_sends_invoice(self):
        cb = SimpleNamespace(data="topup:buy:p5000", from_user=SimpleNamespace(id=7, username=None, full_name="x"),
                             answer=AsyncMock(), message=SimpleNamespace(answer_invoice=AsyncMock()))
        await main.topup_buy(cb)
        kw = cb.message.answer_invoice.await_args.kwargs
        self.assertEqual((kw["currency"], kw["prices"][0].amount), ("XTR", 460))


class TopupTotalsTests(unittest.IsolatedAsyncioTestCase):
    """limit_exempt / user_topup_rub without PostgreSQL: the SQL text is checked and the arithmetic runs on stubbed sums."""
    def make_db(self, rub_minor, star_sum, exempt_row=None):
        import database
        seen = []

        class Result:
            def __init__(self, value):
                self.value = value

            def scalar_one(self):
                return self.value

            def scalar_one_or_none(self):
                return self.value

        async def fake_query(conn, sql, **params):
            seen.append(sql)
            if "spend_limit_exempt" in sql:
                return Result(exempt_row)
            return Result(rub_minor if "payment_intents" in sql else star_sum)

        class Conn:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False
        db = Database.__new__(Database)
        db.engine = SimpleNamespace(connect=lambda: Conn())
        patcher = patch.object(database, "query", fake_query)
        patcher.start()
        self.addCleanup(patcher.stop)
        return db, seen

    async def test_the_stars_sum_is_signed_and_includes_refund_rows(self):
        db, seen = self.make_db(0, 333)
        await db.user_topup_rub(7, 1.5)
        sql = next(q for q in seen if "SUM(stars)" in q)
        self.assertIn("refund_charge_id IS NOT NULL", sql)    # refund rows (negative stars) are part of the total
        self.assertNotIn("stars > 0", sql)                    # the old filter that ignored refunds

    async def test_refunded_topup_does_not_keep_the_exemption(self):
        paid, _ = self.make_db(0, 333)                        # 333 stars paid, nothing refunded
        self.assertTrue(await paid.limit_exempt(7, 499, 1.5))
        refunded, _ = self.make_db(0, 0)                      # the same payment after Telegram refunded it: 333 + (-333)
        self.assertFalse(await refunded.limit_exempt(7, 499, 1.5))
        self.assertEqual(await refunded.user_topup_rub(7, 1.5), 0)
        over, _ = self.make_db(0, -50)                        # never negative
        self.assertEqual(await over.user_topup_rub(7, 1.5), 0)

    async def test_default_star_rate_is_the_dynamic_cbr_rate(self):
        fixed_rate(self)
        db, _ = self.make_db(0, 100)
        self.assertAlmostEqual(await db.user_topup_rub(7), 100 * 0.013 * 83.7233, places=4)
        self.assertTrue(await db.limit_exempt(7, 100, None))   # 108.8 RUB >= 100 at the real rate (1.5 RUB/star would have said 150)
        self.assertFalse(await db.limit_exempt(7, 499, None))


@unittest.skipUnless(os.environ.get("TEST_DATABASE_URL"), "needs disposable PostgreSQL (TEST_DATABASE_URL)")
class StarsLedgerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        url = os.environ["TEST_DATABASE_URL"]
        parsed = make_url(url)
        if parsed.database != "gptstudio_test" or parsed.username != "gptstudio_ci":
            self.fail("Refusing to reset a non-test database")
        self.db = Database(url)
        self.addAsyncCleanup(self.db.close)
        await self.db.init()
        async with self.db.engine.begin() as conn:
            await query(conn, "TRUNCATE marketing_events, marketing_account_touches, marketing_clicks, marketing_changes, marketing_placements, marketing_campaigns, messages, preferences, dialogs, image_retry, image_trial, ai_attempts, request_claims, generation_jobs, generation_subjobs, payment_intents, enhance_requests, admin_audit_log, auth_identities, web_sessions, auth_challenges, ledger, wallets, saved_prompts, openrouter_price_cache, chat_roles, projects, users RESTART IDENTITY")
            await query(conn, "ALTER SEQUENCE web_account_seq RESTART WITH 5000000000000000")
        await self.db.ensure_user(7, "t")
        await self.db.claim_welcome_bonus(7)

    async def test_credits_paid_once_per_charge_id(self):
        self.assertTrue(await self.db.credit_stars_payment(7, 100, 75, "ch1"))
        self.assertFalse(await self.db.credit_stars_payment(7, 100, 75, "ch1"))
        self.assertEqual(await self.db.balances(7), {"paid_credits": 100, "bonus_credits": 250, "balance": 350})
        rows = [r for r in await self.db.ledger(7) if "ch1" in r["reason"]]
        self.assertEqual(len(rows), 1)
        self.assertTrue(await self.db.credit_stars_payment(7, 300, 199, "ch2"))

    async def test_referral_not_paid_for_tiny_payment_or_self_referral(self):
        await self.db.ensure_user(8, "inv", referrer_id=7)
        await self.db.claim_welcome_bonus(8)
        self.assertTrue(await self.db.credit_stars_payment(8, 10, 1, "tiny", currency="RUB"))   # 1 kopeck: no reward
        async with self.db.engine.connect() as conn:
            self.assertIsNone((await query(conn, "SELECT referral_rewarded_at FROM users WHERE user_id=8")).scalar_one())

    async def test_partial_refund_keeps_referral_bonus(self):
        await self.db.ensure_user(8, "inv", referrer_id=7)
        await self.db.claim_welcome_bonus(8)
        result = await self.db.credit_stars_payment(8, 1000, 10000, "full1", currency="RUB")
        self.assertEqual(result.referrer_id, 7)
        async with self.db.engine.begin() as conn:
            self.assertEqual(await self.db._revoke_referral_bonus(conn, 8, "full1", full=False), {"referrer": 0, "user": 0})

    async def test_concurrent_duplicate_credits_once(self):
        import asyncio
        res = await asyncio.gather(*(self.db.credit_stars_payment(7, 100, 75, "same") for _ in range(8)))
        self.assertEqual(sum(bool(r) for r in res), 1)
        self.assertEqual(sum(res), 1)
        self.assertEqual((await self.db.balances(7))["paid_credits"], 100)


if __name__ == "__main__":
    unittest.main()
