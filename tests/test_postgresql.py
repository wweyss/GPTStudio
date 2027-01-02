"""Destructive test fixtures are restricted to the disposable CI database."""
import asyncio
import os
import unittest
from decimal import Decimal

from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError

from database import BudgetExceeded, Database, query


class PostgreSQLTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        url = os.environ.get("TEST_DATABASE_URL", "")
        if not url:
            self.fail("Set TEST_DATABASE_URL to the disposable PostgreSQL test database")
        parsed = make_url(url)
        if parsed.database != "gptstudio_test" or parsed.username != "gptstudio_ci":
            self.fail("Refusing to reset a non-test database")
        self.db = Database(url)
        self.addAsyncCleanup(self.db.close)
        await self.db.init()
        async with self.db.engine.begin() as conn:
            actual = (await query(conn, "SELECT current_database(), current_user")).one()
            if tuple(actual) != ("gptstudio_test", "gptstudio_ci"):
                self.fail("Unexpected test database or role")
            await query(conn, """
                TRUNCATE marketing_events, marketing_account_touches, marketing_clicks, marketing_changes, marketing_placements, marketing_campaigns, messages, preferences, dialogs, image_retry, image_trial,
                ai_attempts, generation_jobs, auth_identities, web_sessions,
                auth_challenges, generation_subjobs, payment_intents, enhance_requests, admin_audit_log,
                ledger, wallets, request_claims, funds_refusals, saved_prompts, openrouter_price_cache, price_exposures, chat_roles, projects, users RESTART IDENTITY
            """)
            await query(conn, "ALTER SEQUENCE web_account_seq RESTART WITH 5000000000000000")

    async def user(self, uid=123, *, bonus=True, referrer=None):
        """Register a user; claim the (explicit) welcome bonus unless bonus=False."""
        await self.db.ensure_user(uid, "test", referrer)
        if bonus:
            await self.db.claim_welcome_bonus(uid)

    async def expire_bonus(self, uid):
        async with self.db.engine.begin() as conn:
            # simulate an expired promotional bonus: the whole bonus part is the expiring one, and its lifetime is over
            await query(conn, "UPDATE wallets SET bonus_expiring_credits=bonus_credits, bonus_expires_at=now() - interval '1 second' WHERE user_id=:uid", uid=uid)

    async def test_registration_gives_no_credits_and_is_idempotent_under_concurrency(self):
        balances = await asyncio.gather(*(self.db.ensure_user(123, "test") for _ in range(10)))
        self.assertEqual(balances, [0] * 10)
        self.assertEqual(await self.db.ledger(123), [])
        self.assertFalse(await self.db.welcome_bonus_claimed(123))

    async def test_welcome_bonus_is_claimed_once_and_never_expires(self):
        await self.db.ensure_user(123, "test")
        results = await asyncio.gather(*(self.db.claim_welcome_bonus(123) for _ in range(10)))
        self.assertEqual(sum(results), 1)
        self.assertTrue(await self.db.welcome_bonus_claimed(123))
        self.assertEqual(await self.db.balances(123), {"paid_credits": 0, "bonus_credits": 250, "balance": 250})
        self.assertEqual([r["amount"] for r in await self.db.ledger(123)], [250])
        async with self.db.engine.connect() as conn:
            row = (await query(conn, "SELECT bonus_expires_at, bonus_expiring_credits FROM wallets WHERE user_id=123")).one()
        self.assertEqual(tuple(row), (None, 0))  # welcome bonus is permanent
        self.assertIsNone(await self.db.bonus_expiry(123))
        self.assertFalse(await self.db.claim_welcome_bonus(123))
        self.assertFalse(await self.db.claim_welcome_bonus(999))  # unknown telegram_id

    async def test_expired_bonus_is_burned_with_ledger_entry(self):
        await self.user()
        await self.db.admin_credit(1, 123, 20)  # paid
        await self.expire_bonus(123)
        self.assertEqual(await self.db.balances(123), {"paid_credits": 20, "bonus_credits": 0, "balance": 20})
        rows = await self.db.ledger(123)
        self.assertEqual((rows[0]["amount"], "Сгорание" in rows[0]["reason"]), (-250, True))
        self.assertEqual(len(await self.db.ledger(123)), 3)
        await self.db.balances(123)  # burned once only
        self.assertEqual(len(await self.db.ledger(123)), 3)

    async def test_expired_bonus_cannot_be_spent(self):
        await self.user()
        await self.expire_bonus(123)
        self.assertIsNone(await self.db.reserve_credits(123, 2, "m"))
        self.assertEqual((await self.db.balances(123))["balance"], 0)

    async def test_referrer_is_recorded_once_and_never_self_or_overwritten(self):
        await self.user(1, bonus=False)
        await self.user(2, bonus=False)
        await self.db.ensure_user(10, "a", referrer_id=10)   # self-referral
        await self.db.ensure_user(11, "b", referrer_id=1)
        await self.db.ensure_user(11, "b", referrer_id=2)    # overwrite attempt
        await self.db.ensure_user(2, "c", referrer_id=1)     # existing user cannot be re-attributed
        await self.db.ensure_user(12, "d", referrer_id=999)  # unknown referrer
        async with self.db.engine.connect() as conn:
            rows = dict((await query(conn, "SELECT user_id, referrer_id FROM users")).all())
        self.assertEqual((rows[10], rows[11], rows[2], rows[12]), (None, 1, None, None))

    async def test_referral_bonus_only_after_first_payment_once(self):
        await self.user(1, bonus=False)
        await self.user(2, bonus=False, referrer=1)
        self.assertEqual((await self.db.balances(1))["balance"], 0)
        first = await self.db.credit_stars_payment(2, 100, 75, "c1")
        self.assertTrue(first)
        self.assertEqual(first.referrer_id, 1)
        self.assertEqual(await self.db.balances(1), {"paid_credits": 0, "bonus_credits": 20, "balance": 20})
        self.assertEqual(await self.db.balances(2), {"paid_credits": 100, "bonus_credits": 20, "balance": 120})
        again = await self.db.credit_stars_payment(2, 100, 75, "c1")   # redelivered payment
        second = await self.db.credit_stars_payment(2, 100, 75, "c2")  # later payment
        self.assertFalse(again)
        self.assertIsNone(second.referrer_id)
        self.assertEqual((await self.db.balances(1))["bonus_credits"], 20)
        self.assertEqual((await self.db.balances(2))["bonus_credits"], 20)
        async with self.db.engine.connect() as conn:
            expiry = (await query(conn, "SELECT bonus_expires_at > now() + interval '29 days' FROM wallets WHERE user_id=1")).scalar_one()
        self.assertTrue(expiry)

    async def test_payment_without_referrer_gives_no_bonus(self):
        await self.user(2, bonus=False)
        await self.db.credit_stars_payment(2, 100, 75, "c1")
        self.assertEqual((await self.db.balances(2))["bonus_credits"], 0)

    async def test_admin_stats(self):
        await self.user(1)
        await self.db.credit_stars_payment(1, 100, 75, "c1")
        res = await self.db.reserve_credits(1, 5, "m")
        await self.db.capture_credits(1, res, 3, "m", api_usd=Decimal("0.25"), model="a/b")
        stats = await self.db.admin_stats()
        self.assertEqual((stats["users"], stats["stars_all"], stats["sold_all"], stats["stars_24h"]), (1, 75, 100, 75))
        self.assertEqual(stats["api_usd_all"], Decimal("0.25"))
        self.assertEqual((stats["bonus_credits"], stats["bonus_holders"]), (247, 1))
        await self.expire_bonus(1)
        self.assertEqual((await self.db.admin_stats())["bonus_credits"], 0)

    async def test_concurrent_debits_never_overdraw(self):
        await self.user()
        results = await asyncio.gather(*(self.db.change_balance(123, -40, "test") for _ in range(10)))
        self.assertEqual(sum(results), 6)  # 250 welcome credits cover exactly six debits of 40
        self.assertEqual(await self.db.ensure_user(123, "test"), 10)
        self.assertEqual(sum(r["amount"] for r in await self.db.ledger(123)), 10)

    async def test_balance_and_ledger_rollback_together(self):
        await self.user()
        with self.assertRaises(IntegrityError):
            await self.db.change_balance(123, -10, None)
        self.assertEqual(await self.db.ensure_user(123, "test"), 250)
        self.assertEqual(len(await self.db.ledger(123)), 1)

    async def test_model_switch_requires_new_consent(self):
        await self.user()
        await self.db.set_ai_enabled(123, True)
        await self.db.save_exchange(123, "old prompt", "old reply", kind="ai")
        self.assertTrue(await self.db.select_model(123, "claude"))
        self.assertFalse(await self.db.ai_enabled(123))
        self.assertEqual(await self.db.model_slot(123), "sonnet56")  # the legacy alias "claude" is stored as its successor
        self.assertEqual(await self.db.ai_context(123), [])
        self.assertEqual(await self.db.ensure_user(123, "test"), 250)
        self.assertFalse(await self.db.select_model(123, "claude"))
        await self.db.set_ai_enabled(123, True)
        self.assertTrue(await self.db.select_model(123, "primary"))
        self.assertFalse(await self.db.ai_enabled(123))

    async def test_every_catalog_text_model_can_be_selected(self):
        """Regression: the preferences_model_slot_check constraint must accept every Sprint 5 slot (migration 0006)."""
        import models_catalog as mc
        await self.user()
        current = "primary"
        for key in mc.TEXT_BY_KEY:
            changed = await self.db.select_model(123, key)
            self.assertEqual(changed, key != current, key)
            self.assertEqual(await self.db.model_slot(123), key)
            current = key
        with self.assertRaises(ValueError):
            await self.db.select_model(123, "nope")

    async def test_request_claim_is_once_per_user_and_expires_only_after_retention(self):
        import asyncio
        from database import CLAIM_RETENTION_HOURS
        await self.user(123)
        await self.user(124)
        self.assertTrue(await self.db.claim_request(123, "rid-12345678"))
        self.assertFalse(await self.db.claim_request(123, "rid-12345678"))
        self.assertTrue(await self.db.claim_request(124, "rid-12345678"))  # ids are per user
        results = await asyncio.gather(*(self.db.claim_request(123, "rid-parallel1") for _ in range(8)))
        self.assertEqual(sum(results), 1)
        async with self.db.engine.begin() as conn:
            await query(conn, "UPDATE request_claims SET created_at=now() - make_interval(hours => :h) WHERE request_id='rid-12345678' AND user_id=123",
                        h=CLAIM_RETENTION_HOURS - 1)
        self.assertFalse(await self.db.claim_request(123, "rid-12345678"))  # still inside the retention window
        async with self.db.engine.begin() as conn:
            await query(conn, "UPDATE request_claims SET created_at=now() - make_interval(hours => :h) WHERE request_id='rid-12345678' AND user_id=123",
                        h=CLAIM_RETENTION_HOURS + 1)
        self.assertTrue(await self.db.claim_request(123, "rid-12345678"))  # purged

    async def test_miniapp_intake_is_atomic_and_shares_legacy_replay_guard(self):
        await self.user(123)
        await self.user(124)
        payload = {"action": "generate", "model": "flux", "prompt": "cat"}
        results = await asyncio.gather(*[
            self.db.enqueue_miniapp_request(123, "rid-intake-01", payload) for _ in range(8)
        ])
        self.assertEqual(results.count(("created", "queued")), 1)
        self.assertEqual(results.count(("existing", "queued")), 7)
        self.assertFalse(await self.db.claim_request(123, "rid-intake-01"))
        self.assertEqual(await self.db.enqueue_miniapp_request(123, "rid-intake-01", {**payload, "prompt": "dog"}), ("conflict", None))
        self.assertEqual(await self.db.enqueue_miniapp_request(123, "rid-intake-02", payload), ("busy", None))
        self.assertEqual(await self.db.enqueue_miniapp_request(124, "rid-intake-01", payload), ("created", "queued"))
        self.assertTrue(await self.db.claim_request(123, "rid-legacy-01"))
        self.assertEqual(await self.db.enqueue_miniapp_request(123, "rid-legacy-01", payload), ("conflict", None))

    async def test_miniapp_start_is_exclusive_and_clears_payload(self):
        await self.user(123)
        payload = {"action": "generate", "model": "flux", "prompt": "cat"}
        await self.db.enqueue_miniapp_request(123, "rid-intake-03", payload)
        results = await asyncio.gather(*[
            self.db.start_miniapp_request(123, "rid-intake-03") for _ in range(6)
        ])
        self.assertEqual(results.count(payload), 1)
        self.assertEqual(results.count(None), 5)
        async with self.db.engine.begin() as conn:
            row = (await query(conn, "SELECT miniapp_state, miniapp_payload FROM request_claims WHERE user_id=123 AND request_id='rid-intake-03'")).mappings().one()
            self.assertEqual(row["miniapp_state"], "running")
            self.assertIsNone(row["miniapp_payload"])
        self.assertTrue(await self.db.finish_miniapp_request(123, "rid-intake-03"))
        self.assertFalse(await self.db.finish_miniapp_request(123, "rid-intake-03"))
        self.assertIsNone(await self.db.start_miniapp_request(123, "rid-intake-03"))
        self.assertEqual(await self.db.enqueue_miniapp_request(123, "rid-intake-03", payload), ("existing", "finished"))

    async def test_miniapp_recovery_never_replays_started_or_expired_jobs(self):
        payload = {"action": "generate", "model": "flux", "prompt": "cat"}
        for uid in (123, 124, 125):
            await self.user(uid)
            await self.db.enqueue_miniapp_request(uid, "rid-recover-01", payload)
        await self.db.start_miniapp_request(124, "rid-recover-01")
        async with self.db.engine.begin() as conn:
            await query(conn, "UPDATE request_claims SET created_at=now()-interval '3 hours' WHERE user_id IN (124,125)")
        self.assertTrue(await self.db.claim_request(123, "rid-cleanup-01"))
        recovered = await self.db.recover_miniapp_requests()
        self.assertEqual(recovered["queued"], [{"user_id": 123, "request_id": "rid-recover-01"}])
        self.assertEqual({row["user_id"]: row["miniapp_state"] for row in recovered["interrupted"]}, {124: "uncertain", 125: "expired"})
        self.assertIsNone(await self.db.start_miniapp_request(124, "rid-recover-01"))
        self.assertIsNone(await self.db.start_miniapp_request(125, "rid-recover-01"))
        self.assertEqual((await self.db.recover_miniapp_requests())["interrupted"], [])
        self.assertEqual(await self.db.start_miniapp_request(123, "rid-recover-01"), payload)

    async def test_capture_records_whether_cost_is_estimated(self):
        await self.user()
        first = await self.db.reserve_credits(123, 5, "m")
        await self.db.capture_credits(123, first, 3, "m", api_usd=Decimal("0.01"), model="a/b", api_estimated=True)
        second = await self.db.reserve_credits(123, 5, "m")
        await self.db.capture_credits(123, second, 3, "m", api_usd=Decimal("0.02"), model="a/b")
        async with self.db.engine.connect() as conn:
            flags = [r[0] for r in (await query(conn, "SELECT api_usd_estimated FROM ledger WHERE id IN (:a,:b) ORDER BY id",
                                                a=first.ledger_id, b=second.ledger_id)).all()]
        self.assertEqual(flags, [True, False])
        stats = await self.db.admin_stats()
        self.assertEqual(stats["api_usd_est_all"], Decimal("0.01"))
        self.assertEqual(stats["api_usd_all"], Decimal("0.03"))

    async def test_history_preferences_and_user_isolation(self):
        for uid in (123, 456):
            await self.db.ensure_user(uid, "test")
        await self.db.set_section(123, "chat")
        await self.db.set_mode(123, "creative")
        self.assertEqual(await self.db.section(123), "chat")
        self.assertEqual(await self.db.mode(123), "creative")
        await self.db.save_exchange(123, "a", "b", kind="ai")
        await self.db.save_exchange(456, "private", "reply", kind="ai")
        self.assertEqual(await self.db.profile_stats(123), {"dialogs": 1, "requests": 1})
        self.assertEqual([r["content"] for r in await self.db.ai_context(123)], ["a", "b"])
        self.assertEqual([r["content"] for r in await self.db.recent_prompts(123)], ["a"])
        await self.db.clear_history(123)
        self.assertEqual(await self.db.profile_stats(123), {"dialogs": 0, "requests": 0})
        self.assertEqual(await self.db.profile_stats(456), {"dialogs": 1, "requests": 1})

    async def test_chat_question_is_committed_first_and_the_answer_joins_it_once(self):
        import uuid
        await self.db.ensure_user(123, "test")
        job = uuid.uuid4()
        self.assertIsNotNone(await self.db.save_user_message(123, job, "вопрос", model_slot="primary"))
        self.assertIsNone(await self.db.save_user_message(123, job, "вопрос", model_slot="primary"))   # idempotent per job
        await asyncio.sleep(0.01)
        await self.db.save_assistant_message(123, job, "вопрос", "ответ", model_slot="primary", reasoning="думаю")
        await self.db.save_assistant_message(123, job, "вопрос", "ответ", model_slot="primary")        # a retry / reconciliation adds nothing
        rows = await self.db.ai_history(123)
        self.assertEqual([(r["role"], r["content"]) for r in rows], [("user", "вопрос"), ("assistant", "ответ")])
        self.assertLess(rows[0]["created_at"], rows[1]["created_at"])   # no longer the same instant

    async def test_chat_answer_creates_a_missing_question_and_follows_a_fresh_dialog(self):
        import uuid
        await self.db.ensure_user(123, "test")
        job = uuid.uuid4()
        await self.db.save_user_message(123, job, "старый вопрос", model_slot="primary")
        await self.db.new_dialog(123)   # the backend started a new dialog (idle / over the history limit) while the job ran
        await self.db.save_assistant_message(123, job, "старый вопрос", "ответ", model_slot="primary")
        self.assertEqual([r["role"] for r in await self.db.ai_history(123)], ["user", "assistant"])   # both rows are in the CURRENT dialog
        lost = uuid.uuid4()   # the early commit of the question was lost: the answer brings it back
        await self.db.save_assistant_message(123, lost, "потерянный вопрос", "ответ 2", model_slot="primary")
        self.assertEqual([r["content"] for r in (await self.db.ai_history(123))[-2:]], ["потерянный вопрос", "ответ 2"])

    async def test_price_exposures_count_once_per_user_and_feed_the_cohort_stats(self):
        for uid in (1, 2):
            await self.db.ensure_user(uid, "test")
        await self.db.record_price_exposure(1, "t1", "gpt_image", "A")
        await self.db.record_price_exposure(1, "t1", "gpt_image", "A")
        await self.db.record_price_exposure(2, "t1", "gpt_image", "B")
        stats = await self.db.price_experiment_stats("t1")
        self.assertEqual((stats["A"]["seen_users"], stats["A"]["views"], stats["B"]["seen_users"]), (1, 2, 1))
        self.assertEqual(await self.db.price_experiment_stats("other"), {})

    async def test_web_chat_dialog_queries_respect_ownership(self):
        for uid in (123, 456):
            await self.db.ensure_user(uid, "test")
        await self.db.save_exchange(123, "первый вопрос", "ответ", kind="ai")
        first = (await self.db.list_dialogs(123))[1]
        second = await self.db.fresh_dialog(123)
        self.assertNotEqual(first, second)
        self.assertEqual(await self.db.fresh_dialog(123), second)  # an empty current dialog is reused
        await self.db.save_exchange(456, "чужой", "секрет", kind="ai")
        rows, current = await self.db.list_dialogs(123)
        self.assertEqual((current, [(r["id"], r["first_prompt"], r["total"]) for r in rows]), (second, [(first, "первый вопрос", 2)]))
        self.assertEqual([m["content"] for m in await self.db.dialog_messages(123, first)], ["первый вопрос", "ответ"])
        foreign = (await self.db.list_dialogs(456))[1]
        self.assertIsNone(await self.db.dialog_messages(123, foreign))
        self.assertFalse(await self.db.activate_dialog(123, foreign))
        self.assertTrue(await self.db.activate_dialog(123, first))
        self.assertEqual((await self.db.list_dialogs(123))[1], first)

    async def test_global_and_per_user_quotas_under_concurrency(self):
        for uid in (123, 456, 789):
            await self.db.ensure_user(uid, "test")
        results = await asyncio.gather(*(self._reserved(uid)
                                         for uid in (123, 456, 789) for _ in range(5)))
        self.assertEqual(sum(results), 4)
        self.assertTrue(all(sum(results[i:i+5]) <= 2 for i in (0, 5, 10)))

    async def test_only_one_image_attempt_and_one_explicit_retry(self):
        await self.db.ensure_user(123, "test")
        first = await asyncio.gather(*(self.db.reserve_image_trial(123) for _ in range(5)))
        self.assertEqual(sum(first), 1)
        self.assertTrue(await self.db.image_trial_used())
        retry = await asyncio.gather(*(self.db.reserve_image_trial(123, allow_retry=True) for _ in range(5)))
        self.assertEqual(sum(retry), 1)
        self.assertTrue(await self.db.image_trial_used(allow_retry=True))

    async def _reserved(self, uid):
        return bool(await self.db.reserve_ai_attempt(uid, total_limit=4, personal_limit=2))

    async def test_released_attempt_is_refunded(self):
        await self.db.ensure_user(123, "test")
        ids = [await self.db.reserve_ai_attempt(123, total_limit=4, personal_limit=1)]
        self.assertIsNone(await self.db.reserve_ai_attempt(123, total_limit=4, personal_limit=1))
        await self.db.release_ai_attempt(ids[0])
        self.assertTrue(await self.db.reserve_ai_attempt(123, total_limit=4, personal_limit=1))

    async def test_released_image_trial_can_be_reused(self):
        await self.db.ensure_user(123, "test")
        self.assertTrue(await self.db.reserve_image_trial(123))
        await self.db.release_image_trial(123)
        self.assertFalse(await self.db.image_trial_used())

    async def test_admin_credit_writes_ledger_and_rejects_unknown_user(self):
        await self.db.ensure_user(123, "test")
        self.assertTrue(await self.db.admin_credit(1, 123, 50))
        self.assertFalse(await self.db.admin_credit(1, 999, 50))
        rows = await self.db.ledger(123)
        self.assertEqual(rows[0]["amount"], 50)
        self.assertIn("admin 1", rows[0]["reason"])

    async def test_starter_bonus_is_bonus_credits(self):
        await self.user()
        self.assertEqual(await self.db.balances(123), {"paid_credits": 0, "bonus_credits": 250, "balance": 250})

    async def test_spend_bonus_first_then_paid(self):
        await self.user()
        await self.db.admin_credit(1, 123, 20)  # -> paid_credits
        self.assertTrue(await self.db.change_balance(123, -260, "x"))
        self.assertEqual(await self.db.balances(123), {"paid_credits": 10, "bonus_credits": 0, "balance": 10})

    async def test_paid_only_ignores_bonus(self):
        await self.user()
        self.assertIsNone(await self.db.reserve_credits(123, 7, "claude", paid_only=True))
        await self.db.admin_credit(1, 123, 10)
        res = await self.db.reserve_credits(123, 7, "claude", paid_only=True)
        self.assertEqual((res.paid, res.bonus), (7, 0))
        self.assertEqual((await self.db.balances(123))["bonus_credits"], 250)

    async def test_reserve_capture_returns_rest_and_records_api_usd(self):
        await self.user()
        res = await self.db.reserve_credits(123, 7, "m")
        self.assertEqual(await self.db.capture_credits(123, res, 3, "m", api_usd=Decimal("0.001"), model="a/b"), 3)
        self.assertEqual((await self.db.balances(123))["balance"], 247)
        async with self.db.engine.connect() as conn:
            row = (await query(conn, "SELECT amount, api_usd, model FROM ledger WHERE id=:i", i=res.ledger_id)).one()
        self.assertEqual((row[0], row[1], row[2]), (-3, Decimal("0.00100000"), "a/b"))

    async def test_refund_restores_exact_split(self):
        await self.user()
        await self.db.admin_credit(1, 123, 10)
        res = await self.db.reserve_credits(123, 255, "m")
        self.assertEqual((res.bonus, res.paid), (250, 5))
        await self.db.refund_credits(123, res, "refund")
        self.assertEqual(await self.db.balances(123), {"paid_credits": 10, "bonus_credits": 250, "balance": 260})

    # ------------------------------------------------------------------ Stage A: durable operations (idempotency, queue, budget, bonuses)
    async def promo(self, uid, amount):
        async with self.db.engine.begin() as conn:
            await self.db._grant_bonus(conn, uid, amount, "promo")  # expiring (30 days) bonus

    async def wallet(self, uid):
        async with self.db.engine.connect() as conn:
            return dict((await query(conn, "SELECT paid_credits, bonus_credits, bonus_expiring_credits, bonus_expires_at, balance FROM wallets "
                                           "WHERE user_id=:uid", uid=uid)).mappings().one())

    def job(self, **over):
        import uuid
        return {"id": str(uuid.uuid4()), "request_id": "req-" + uuid.uuid4().hex[:12], "fingerprint": "a" * 64, "action": "generate",
                "model_slot": "flux", "actual_model": "m", "prompt": "p", "params": {"lane": "fast"}, **over}

    async def test_double_capture_and_double_refund_are_idempotent(self):
        await self.user(bonus=False)
        await self.db.admin_credit(1, 123, 20)
        res = await self.db.reserve_credits(123, 10, "m")
        self.assertEqual(await self.db.capture_credits(123, res, 4, "done"), 4)
        self.assertEqual(await self.db.capture_credits(123, res, 4, "done"), 0)   # second capture: nothing
        self.assertFalse(await self.db.refund_credits(123, res, "late refund"))     # a refund after a capture: nothing
        self.assertEqual((await self.wallet(123))["paid_credits"], 16)
        res = await self.db.reserve_credits(123, 6, "m")
        self.assertTrue(await self.db.refund_credits(123, res, "refund"))
        self.assertFalse(await self.db.refund_credits(123, res, "refund"))         # double refund: credited once
        self.assertEqual(await self.db.capture_credits(123, res, 6, "x"), 0)       # capture after a refund: nothing
        self.assertEqual((await self.wallet(123))["paid_credits"], 16)

    async def test_parallel_spend_from_site_and_telegram_never_overspends(self):
        await self.user(bonus=False)
        await self.db.admin_credit(1, 123, 10)
        calls = [self.db.reserve_credits(123, 4, "tg") for _ in range(3)]
        for _ in range(3):
            calls.append(self.db.create_job(123, self.job(), 4, "web", paid_only=True))
        results = await asyncio.gather(*calls)
        ok = sum(1 for r in results[:3] if r is not None) + sum(1 for r in results[3:] if r[0] == "created")
        self.assertEqual(ok, 2)
        self.assertEqual((await self.wallet(123))["paid_credits"], 2)

    async def test_queue_full_is_decided_before_the_reserve(self):
        self.db.QUEUE_LIMIT = 2
        for uid in (1001, 1002, 1003):
            await self.user(uid, bonus=False)
            await self.db.admin_credit(1, uid, 10)
        self.assertEqual((await self.db.create_job(1001, self.job(), 4, "a", paid_only=True))[0], "created")
        self.assertEqual((await self.db.create_job(1002, self.job(), 4, "a", paid_only=True))[0], "created")
        self.assertEqual((await self.db.create_job(1003, self.job(), 4, "a", paid_only=True))[0], "overload")
        self.assertEqual((await self.wallet(1003))["paid_credits"], 10)  # nothing frozen

    async def test_claim_next_job_gives_each_row_to_one_worker_per_lane(self):
        await self.user(bonus=False)
        await self.db.admin_credit(1, 123, 100)
        ids = []
        for lane in ("fast", "fast", "heavy"):
            state, row = await self.db.create_job(123, self.job(params={"lane": lane}), 1, "a", paid_only=True)
            ids.append(str(row["id"]))
        claimed = await asyncio.gather(*(self.db.claim_next_job("fast") for _ in range(4)))
        got = [str(c["id"]) for c in claimed if c]
        self.assertEqual(sorted(got), sorted(ids[:2]))                       # two fast rows, each exactly once; the 4 workers got 2 + 2 x None
        self.assertEqual(str((await self.db.claim_next_job("heavy"))["id"]), ids[2])
        self.assertIsNone(await self.db.claim_next_job("heavy"))

    async def test_restart_recovery_keeps_segment_progress_and_requeues(self):
        await self.user(bonus=False)
        await self.db.admin_credit(1, 123, 100)
        state, row = await self.db.create_job(123, self.job(params={"lane": "heavy"}), 21, "video", paid_only=True)
        job = await self.db.claim_next_job("heavy")
        await self.db.save_progress(job["id"], [{"i": 0, "key": "ab/x.mp4", "usd": 0.5}, {"i": 1, "request_id": "fal-req-1"}])
        await self.db.set_provider_task(job["id"], "fal-req-1")
        (unfinished,) = await self.db.unfinished_jobs()
        self.assertEqual((unfinished["status"], unfinished["provider_task_id"], unfinished["progress"][0]["key"]), ("running", "fal-req-1", "ab/x.mp4"))
        self.assertTrue(await self.db.resume_job(job["id"]))
        self.assertEqual((await self.db.job_by_id(job["id"]))["status"], "queued")
        self.assertEqual((await self.wallet(123))["paid_credits"], 79)  # still reserved exactly once

    async def test_result_survives_a_failed_capture_and_is_settled_once(self):
        await self.user(bonus=False)
        await self.db.admin_credit(1, 123, 20)
        state, row = await self.db.create_job(123, self.job(), 7, "a", paid_only=True)
        job = await self.db.claim_job(row["id"])
        await self.db.save_job_result(job["id"], {"text": "ok", "final": 5}, api_usd=Decimal("0.01"))
        stored = await self.db.job_by_id(job["id"])
        self.assertEqual(stored["result"]["final"], 5)  # PostgreSQL error after the provider answered: result is kept, no second AI call needed
        self.assertEqual(await self.db.finalize_job_success(stored, 5, "a", paid_only=True), 5)
        self.assertIsNone(await self.db.finalize_job_success(stored, 5, "a", paid_only=True))  # settled once
        self.assertFalse(await self.db.finalize_job_failure(stored, "late", "a"))               # and never refunded afterwards
        self.assertEqual((await self.wallet(123))["paid_credits"], 15)

    async def test_margin_watchdog_counts_final_capture_and_standalone_once(self):
        import datetime as dt
        await self.user(bonus=False)
        await self.db.admin_credit(1, 123, 200)
        _, row = await self.db.create_job(123, self.job(), 50, "job", paid_only=True)
        job = await self.db.claim_job(row["id"])
        await self.db.save_job_result(job["id"], {"text": "ok"}, api_usd=Decimal("0.05"),
                                      actual_model="actual", provider_used="kie")
        self.assertEqual(await self.db.finalize_job_success(job, 20, "job", paid_only=True), 20)
        # Jobs completed in the window count even when reserved earlier.
        async with self.db.engine.begin() as conn:
            await query(conn, "UPDATE generation_jobs SET created_at=now()-interval '2 hours' WHERE id=:id", id=job["id"])
            await query(conn, "UPDATE ledger SET created_at=now()-interval '2 hours' WHERE id=:id", id=job["reservation_ledger_id"])
        direct = await self.db.reserve_credits(123, 30, "bot", paid_only=True)
        await self.db.capture_credits(123, direct, 10, "bot", api_usd=Decimal(".01"), model="direct", api_estimated=True)
        no_cost = await self.db.reserve_credits(123, 5, "no cost", paid_only=True)
        await self.db.capture_credits(123, no_cost, 5, "no cost")
        refunded = await self.db.reserve_credits(123, 7, "failure", paid_only=True)
        await self.db.refund_credits(123, refunded, "refund")
        await self.db.reserve_credits(123, 8, "running", paid_only=True)
        _, trial = await self.db.create_job(123, self.job(params={"trial": True}), 0, "trial", paid_only=True, trial=True)
        trial = await self.db.claim_job(trial["id"])
        await self.db.save_job_result(trial["id"], {"text": "ok"}, api_usd=Decimal(".02"), provider_used="fal")
        self.assertEqual(await self.db.finalize_job_success(trial, 1, "trial", paid_only=True), 0)
        end = dt.datetime.now(dt.timezone.utc)
        data = await self.db.margin_audit(end-dt.timedelta(hours=1), end, Decimal(100))
        summary = data["summary"]
        self.assertEqual(summary["total_requests"], 4)
        self.assertEqual(summary["credits_charged"], 35)
        self.assertEqual(summary["loss_count"], 1)   # the free trial (0 coins, known API cost) is acquisition cost, not a pricing loss
        self.assertEqual(summary["low_margin_count"], 2)
        self.assertEqual(summary["missing_cost_count"], 1)
        self.assertEqual(summary["estimated_cost_count"], 1)
        self.assertEqual(summary["known_api_cost_rub"], 8)
        self.assertIsNone(summary["gross_margin_pct"])
        rows = {r["job_id"]: r for r in data["rows"] if r["job_id"]}
        self.assertEqual(rows[str(job["id"])]["credits_charged"], 20)
        self.assertEqual(rows[str(job["id"])]["provider_used"], "kie")
        self.assertEqual(rows[str(trial["id"])]["credits_charged"], 0)
        anomalies = await self.db.margin_audit(end-dt.timedelta(hours=1), end, Decimal(100), only_anomalies=True)
        self.assertEqual(anomalies["summary"], summary)
        self.assertEqual(len(anomalies["rows"]), 3)
        self.assertEqual(rows[str(trial["id"])]["anomalies"], [])

    async def test_full_refund_restores_the_expiring_bonus_with_its_original_expiry(self):
        await self.user(bonus=False)
        await self.promo(123, 30)
        await self.db.admin_credit(1, 123, 10)
        before = await self.wallet(123)
        res = await self.db.reserve_credits(123, 35, "m")
        self.assertEqual((res.paid, res.bonus, res.bonus_exp), (5, 30, 30))
        await self.db.refund_credits(123, res, "refund")
        after = await self.wallet(123)
        self.assertEqual((after["paid_credits"], after["bonus_credits"], after["bonus_expiring_credits"]), (10, 30, 30))
        self.assertEqual(after["bonus_expires_at"], before["bonus_expires_at"])  # not extended, not made permanent

    async def test_partial_capture_returns_the_unused_part_to_its_buckets(self):
        await self.user(bonus=False)
        await self.promo(123, 30)
        await self.db.admin_credit(1, 123, 10)
        res = await self.db.reserve_credits(123, 35, "m")
        self.assertEqual(await self.db.capture_credits(123, res, 20, "partial"), 20)  # 15 back: 5 paid + 10 of the expiring bonus
        wallet = await self.wallet(123)
        self.assertEqual((wallet["paid_credits"], wallet["bonus_credits"], wallet["bonus_expiring_credits"]), (10, 10, 10))
        async with self.db.engine.connect() as conn:
            paid, settled_at = (await query(conn, "SELECT settled_paid_credits, settled_at FROM ledger WHERE id=:id",
                                           id=res.ledger_id)).one()
            self.assertEqual(paid, 0)
            self.assertIsNotNone(settled_at)

    async def test_funds_refusal_is_one_row_per_user_model_and_hour(self):
        await self.user(bonus=False)
        for _ in range(3):
            await self.db.record_funds_refusal(123, "audio", "eleven_tts", need=12, have=3, prompt="Привет " * 200)
        await self.db.record_funds_refusal(123, "audio", "suno", need=40, have=3, prompt="песня про зиму")
        rows = await self.db.list_funds_refusals()
        self.assertEqual({(r["model_slot"], r["attempts"]) for r in rows}, {("eleven_tts", 3), ("suno", 1)})
        tts = next(r for r in rows if r["model_slot"] == "eleven_tts")
        self.assertEqual((len(tts["prompt"]), tts["need"], tts["have"], tts["user_id"], tts["paid_after"]), (500, 12, 3, 123, False))

    async def test_funds_refusal_shows_who_topped_up_afterwards_and_forgets_after_30_days(self):
        await self.user(bonus=False)
        await self.db.record_funds_refusal(123, "audio", "eleven_tts", need=12, have=3, prompt="первый")
        intent = await self.db.create_payment_intent(123, "yookassa", "p500", 500, 5000, "RUB")
        async with self.db.engine.begin() as conn:
            await query(conn, "UPDATE payment_intents SET status='paid' WHERE id=CAST(:i AS UUID)", i=intent["id"])
        self.assertTrue((await self.db.list_funds_refusals())[0]["paid_after"])
        async with self.db.engine.begin() as conn:
            await query(conn, "UPDATE funds_refusals SET created_at=now() - interval '31 days', last_at=now() - interval '31 days'")
        await self.db.record_funds_refusal(124, "images", "flux", need=5, have=0, prompt="кот")   # the next write sweeps the old rows
        self.assertEqual([r["model_slot"] for r in await self.db.list_funds_refusals()], ["flux"])

    async def test_funds_refusal_summary_by_model(self):
        for uid in (1, 2, 3):
            await self.user(uid, bonus=False)
        await self.db.record_funds_refusal(1, "audio", "eleven_tts", need=10, have=4, prompt="а")
        await self.db.record_funds_refusal(2, "audio", "eleven_tts", need=12, have=2, prompt="б")
        await self.db.record_funds_refusal(2, "audio", "eleven_tts", need=12, have=2, prompt="б")   # a repeat: attempts, not a new person
        await self.db.record_funds_refusal(3, "audio", "suno", need=50, have=0, prompt="в")
        rows = {r["model_slot"]: r for r in await self.db.funds_refusal_summary()}
        tts = rows["eleven_tts"]
        self.assertEqual((tts["users"], tts["attempts"], tts["median_short"], tts["paid_users"]), (2, 3, 8, 0))
        self.assertEqual((rows["suno"]["users"], rows["suno"]["median_short"]), (1, 50))
        self.assertEqual(list(rows)[0], "eleven_tts")   # the most refused model first

    AD_PHOTO, AD_VOICE, AD_OLD = "1931171227912017493", "1931171227912017494", "1931171055040206931"

    async def direct_seed(self, conn):
        """Yandex Direct state as production has it: stray campaigns, `ya` placements, a duplicate placement, one test campaign."""
        from uuid import uuid4
        from marketing.store import MarketingStore
        store = MarketingStore()

        async def visit(campaign, *, source="yandex", medium="cpc", content=None, clicks=1):
            placement = await store.ensure_direct_placement(conn, {"utm_source": source, "utm_medium": medium, "campaign": campaign,
                                                                   "utm_content": content, "utm_term": None})
            for _ in range(clicks):
                await store.record_click(conn, placement["id"], "web")
            return placement
        photo = await visit("718161297", content=self.AD_PHOTO, clicks=3)
        await visit("718161297", content=self.AD_VOICE, clicks=2)
        await visit("718161297", content=self.AD_OLD)
        await visit("718161297", source="ya", content=self.AD_PHOTO)
        dup = uuid4()   # what an old race left behind: the same placement twice
        await query(conn, """INSERT INTO marketing_placements(id, campaign_id, platform_name, utm_source, utm_medium, utm_content)
                             SELECT :d, campaign_id, platform_name, utm_source, utm_medium, utm_content FROM marketing_placements WHERE id=:p""",
                    d=dup, p=photo["id"])
        await query(conn, "INSERT INTO marketing_clicks(id, placement_id, platform) VALUES (:i, :p, 'web'), (:j, :p, 'web')",
                    i=uuid4(), j=uuid4(), p=dup)
        await visit("sitelink_video")
        await visit("karty")
        await visit("Прямая реклама: yandex", medium="unknown")
        await visit("ym_check_20261225", source="qa_playwright", medium="integration_test", clicks=2)

    async def direct_rows(self, conn):
        rows = (await query(conn, """SELECT c.name AS campaign, p.utm_source, p.utm_medium, p.utm_content, p.creative_name,
                                            (SELECT count(*) FROM marketing_clicks k WHERE k.placement_id=p.id) AS clicks
                                     FROM marketing_placements p JOIN marketing_campaigns c ON c.id=p.campaign_id
                                     ORDER BY c.name, p.utm_content NULLS FIRST, p.utm_medium""")).mappings().all()
        return [dict(r) for r in rows]

    async def test_direct_merge_dry_run_reports_and_writes_nothing(self):
        from marketing.store import MarketingStore
        async with self.db.engine.begin() as conn:
            await self.direct_seed(conn)
            before = await self.direct_rows(conn)
            plan = await MarketingStore().merge_direct_campaigns(conn, "718161297", dry_run=True)
            self.assertEqual(await self.direct_rows(conn), before)
        self.assertEqual(sorted(plan["campaigns_merged"]), ["karty", "sitelink_video", "Прямая реклама: yandex"])

    async def test_direct_merge_one_campaign_one_row_per_ad_and_no_click_lost(self):
        from marketing.store import MarketingStore
        labels = {self.AD_PHOTO: "4 Фото", self.AD_VOICE: "5 Музыка и голос"}
        async with self.db.engine.begin() as conn:
            await self.direct_seed(conn)
            total = (await query(conn, "SELECT count(*) FROM marketing_clicks")).scalar_one()
            await MarketingStore().merge_direct_campaigns(conn, "718161297", labels=labels, dry_run=False)
            rows = await self.direct_rows(conn)
            self.assertEqual((await query(conn, "SELECT count(*) FROM marketing_clicks")).scalar_one(), total)
        main = {(r["utm_medium"], r["utm_content"]): (r["clicks"], r["creative_name"]) for r in rows if r["campaign"] == "718161297"}
        self.assertEqual(main, {("cpc", self.AD_PHOTO): (6, "4 Фото"), ("cpc", self.AD_VOICE): (2, "5 Музыка и голос"),
                                ("cpc", self.AD_OLD): (1, "Объявление вне выгрузки"), ("cpc", "sitelink_video"): (1, None),
                                ("cpc", "karty"): (1, None), ("unknown", None): (1, None)})
        self.assertTrue(all(r["utm_source"] == "yandex" for r in rows if r["campaign"] == "718161297"))
        self.assertEqual(sorted({r["campaign"] for r in rows}), ["718161297", "ym_check_20261225"])   # strays gone, the test campaign untouched
        self.assertEqual([r["clicks"] for r in rows if r["campaign"] == "ym_check_20261225"], [2])

    async def test_direct_merge_is_repeatable(self):
        from marketing.store import MarketingStore
        async with self.db.engine.begin() as conn:
            await self.direct_seed(conn)
            store = MarketingStore()
            await store.merge_direct_campaigns(conn, "718161297", labels={self.AD_PHOTO: "4 Фото"}, dry_run=False)
            once = await self.direct_rows(conn)
            plan = await store.merge_direct_campaigns(conn, "718161297", labels={self.AD_PHOTO: "4 Фото"}, dry_run=False)
            self.assertEqual(await self.direct_rows(conn), once)
        self.assertEqual((plan["campaigns_merged"], plan["placements_moved"], plan["duplicates_merged"], plan["sources_fixed"]), ([], 0, 0, 0))

    async def test_marketing_settlement_extra_spend_preserves_actual_paid_split(self):
        await self.user(bonus=False)
        await self.promo(123, 5)
        await self.db.admin_credit(1, 123, 10)
        res = await self.db.reserve_credits(123, 3, "m")
        self.assertEqual(await self.db.capture_credits(123, res, 8, "done"), 8)
        wallet = await self.wallet(123)
        self.assertEqual((wallet["paid_credits"], wallet["bonus_credits"]), (7, 0))
        async with self.db.engine.connect() as conn:
            self.assertEqual((await query(conn, "SELECT settled_paid_credits FROM ledger WHERE id=:id",
                                          id=res.ledger_id)).scalar_one(), 3)

    async def test_permanent_bonus_stays_permanent_on_refund(self):
        await self.user()  # welcome bonus 250: permanent
        res = await self.db.reserve_credits(123, 20, "m")
        await self.db.refund_credits(123, res, "refund")
        wallet = await self.wallet(123)
        self.assertEqual((wallet["bonus_credits"], wallet["bonus_expiring_credits"], wallet["bonus_expires_at"]), (250, 0, None))

    async def test_bonus_that_expires_during_generation_burns_instead_of_turning_permanent(self):
        import dataclasses
        await self.user(bonus=False)
        await self.promo(123, 30)
        await self.db.admin_credit(1, 123, 10)
        res = await self.db.reserve_credits(123, 35, "m")
        async with self.db.engine.connect() as conn:
            past = (await query(conn, "SELECT now() - interval '1 minute'")).scalar_one()
        expired = dataclasses.replace(res, bonus_exp_at=past)  # the lifetime ended while the generation ran
        await self.db.refund_credits(123, expired, "refund")
        wallet = await self.wallet(123)
        self.assertEqual((wallet["paid_credits"], wallet["bonus_credits"], wallet["bonus_expiring_credits"]), (10, 0, 0))
        rows = await self.db.ledger(123)
        self.assertEqual(rows[0]["amount"], 5)  # only the paid part came back

    async def test_job_failure_restores_the_expiring_bonus(self):
        await self.user(bonus=False)
        await self.promo(123, 30)
        state, row = await self.db.create_job(123, self.job(), 30, "a", paid_only=False)
        self.assertEqual((row["reserved_bonus"], row["reserved_bonus_exp"]), (30, 30))
        self.assertTrue(await self.db.finalize_job_failure(await self.db.claim_job(row["id"]), "boom", "a"))
        wallet = await self.wallet(123)
        self.assertEqual((wallet["bonus_credits"], wallet["bonus_expiring_credits"]), (30, 30))

    async def test_parallel_requests_cannot_exceed_the_user_hour_cap(self):
        await self.user(bonus=False)
        await self.db.admin_credit(1, 123, 100)
        budget = {"user_cr_per_hour": 10}
        results = await asyncio.gather(*(self.db.create_job(123, self.job(), 4, "a", paid_only=True, budget=budget) for _ in range(4)))
        self.assertEqual(sorted(r[0] for r in results), ["created", "created", "limit", "limit"])
        with self.assertRaises(BudgetExceeded):
            await self.db.reserve_credits(123, 4, "tg", budget=budget)

    async def test_parallel_requests_cannot_exceed_the_global_api_budget(self):
        for uid in (2001, 2002, 2003):
            await self.user(uid, bonus=False)
            await self.db.admin_credit(1, uid, 50)
        budget = {"global_usd_per_hour": 1.0, "est_usd": Decimal("0.6")}
        results = await asyncio.gather(*(self.db.create_job(uid, self.job(), 5, "a", paid_only=True, budget=budget) for uid in (2001, 2002, 2003)))
        self.assertEqual(sorted(r[0] for r in results), ["budget", "budget", "created"])  # open reservations count: 0.6 + 0.6 > 1.0
        refused = [uid for uid, r in zip((2001, 2002, 2003), results) if r[0] == "budget"]
        for uid in refused:
            self.assertEqual((await self.wallet(uid))["paid_credits"], 50)

    async def test_stale_reservation_is_refunded_once(self):
        await self.user(bonus=False)
        await self.promo(123, 10)
        await self.db.admin_credit(1, 123, 10)
        res = await self.db.reserve_credits(123, 15, "m")
        self.assertEqual(await self.db.recover_stale_reservations(max_age_minutes=45), 0)  # fresh: a live operation owns it
        async with self.db.engine.begin() as conn:
            await query(conn, "UPDATE ledger SET created_at = now() - interval '2 hours' WHERE id=:id", id=res.ledger_id)
        self.assertEqual(await self.db.recover_stale_reservations(max_age_minutes=45), 1)
        self.assertEqual(await self.db.recover_stale_reservations(max_age_minutes=45), 0)
        wallet = await self.wallet(123)
        self.assertEqual((wallet["paid_credits"], wallet["bonus_credits"], wallet["bonus_expiring_credits"]), (10, 10, 10))


    # ------------------------------------------------------------------ Stage B: subjobs, intents, refunds, merge, diagnostics
    async def test_subjobs_keep_finished_images_and_never_restart_a_started_one(self):
        await self.user(bonus=False)
        await self.db.admin_credit(1, 123, 100)
        job = self.job(params={"lane": "heavy", "count": 4})
        state, row = await self.db.create_job(123, job, 28, "batch", paid_only=True)
        self.assertEqual(state, "created")
        await self.db.subjobs_init(row["id"], 4)
        await self.db.subjobs_init(row["id"], 4)  # idempotent
        self.assertTrue(await self.db.subjob_start(row["id"], 0))
        self.assertFalse(await self.db.subjob_start(row["id"], 0))
        await self.db.subjob_done(row["id"], 0, key="ab/x.png", mime="image/png", filename="x.png", api_usd=Decimal("0.04"), request_id="req1")
        self.assertTrue(await self.db.subjob_start(row["id"], 1))
        self.assertEqual(await self.db.subjobs_abandon_started(row["id"]), 1)  # restart: the started one is lost, not re-sent
        statuses = {r["idx"]: r["status"] for r in await self.db.subjobs(row["id"])}
        self.assertEqual(statuses, {0: "done", 1: "lost", 2: "pending", 3: "pending"})

    async def test_payment_intent_rejects_crypto_provider(self):  # 259-FZ: only YooKassa and Telegram Stars
        await self.user(bonus=False)
        for provider in ("cryptobot", "usdt", "ton"):
            with self.assertRaises(ValueError):
                await self.db.create_payment_intent(123, provider, "p1000", 100, 1000, "RUB")

    async def test_stars_payment_uses_frozen_intent_terms_and_is_idempotent(self):
        await self.user(bonus=False)
        intent = await self.db.create_payment_intent(123, "telegram_stars", "p1000", 100, 75, "XTR")
        from database import PaymentMismatch
        with self.assertRaises(PaymentMismatch):  # a different amount / user / credits than invoiced
            await self.db.credit_stars_payment(123, 100, 1, "bad1", intent_id=intent["id"])
        with self.assertRaises(PaymentMismatch):
            await self.db.credit_stars_payment(124, 100, 75, "bad2", intent_id=intent["id"])
        results = await asyncio.gather(*(self.db.credit_stars_payment(123, 100, 75, "ch-1", intent_id=intent["id"]) for _ in range(5)))
        self.assertEqual(sum(bool(r) for r in results), 1)
        self.assertEqual((await self.wallet(123))["paid_credits"], 100)
        self.assertEqual((await self.db.payment_intent(intent["id"]))["status"], "paid")
    async def test_stars_refund_replay_after_new_topup(self):
        for uid, spent, legacy in ((501, 100, False), (502, 60, False), (503, 100, True)):
            await self.user(uid, bonus=False)
            a, b = f"A-{uid}", f"B-{uid}"
            async def topup(charge, old=False):
                intent = None if old else (await self.db.create_payment_intent(
                    uid, "telegram_stars", "p1000", 100, 75, "XTR"))["id"]
                await self.db.credit_stars_payment(uid, 100, 75, charge, intent_id=intent)
                return intent
            first = await topup(a, legacy)
            await self.db.change_balance(uid, -spent, "spent", paid_only=True)
            result = await self.db.refund_stars_payment(uid, a)
            self.assertEqual((result["debited"], result["deficit"]), (100-spent, spent))
            second = await topup(b)
            async def snapshot():
                async with self.db.engine.connect() as conn:
                    return (await query(conn, "SELECT id, amount, refund_charge_id FROM ledger WHERE user_id=:u ORDER BY id", u=uid)).all()
            before = await snapshot()
            repeats = await asyncio.gather(*(self.db.refund_stars_payment(uid, a) for _ in range(2)))
            self.assertEqual([(r["done"], r["debited"]) for r in repeats], [(False, 0)] * 2)
            self.assertEqual(await snapshot(), before)
            self.assertEqual((await self.db.balances(uid))["paid_credits"], 100)
            self.assertEqual((await self.db.payment_intent(second))["status"], "paid")
            if first:
                async with self.db.engine.connect() as conn:
                    row = (await query(conn, "SELECT status, note FROM payment_intents WHERE external_id=:a", a=a)).one()
                    self.assertEqual(tuple(row), ("reconciliation", f"deficit {spent}"))

    async def test_stars_parallel_checkout_and_independent_refunds(self):
        await self.user(1, bonus=False)
        await self.user(2, bonus=False, referrer=1)
        i = (await self.db.create_payment_intent(2, "telegram_stars", "p1000", 100, 75, "XTR"))["id"]
        won = await asyncio.gather(*(self.db.claim_stars_checkout(i, 2, str(n)) for n in range(5)))
        self.assertEqual(sum(won), 1)
        self.assertTrue(await self.db.claim_stars_checkout(i, 2, str(won.index(True))))
        for charge in ("A", "B", "A", "B"):
            await self.db.credit_stars_payment(2, 100, 75, charge, intent_id=i)
        self.assertFalse(await self.db.claim_stars_checkout(i, 2, str(won.index(True))))
        self.assertEqual((await self.db.balances(2))["paid_credits"], 200)
        await self.db.change_balance(2, -125, "spent", paid_only=True)
        for charge, expected in (("B", 25), ("A", 100)):
            result = await self.db.refund_stars_payment(2, charge)
            self.assertEqual(result["deficit"], expected)
            self.assertFalse((await self.db.refund_stars_payment(2, charge))["done"])
            self.assertEqual((await self.db.balances(1))["bonus_credits"], 20 if charge == "B" else 0)
        async with self.db.engine.connect() as conn:
            rows = (await query(conn, "SELECT external_id, status FROM payment_intents WHERE user_id=2")).all()
            self.assertEqual(dict((r[0],r[1]) for r in rows), {"A":"reconciliation","B":"reconciliation"})

    async def test_late_charge_after_first_refund(self):
        await self.user(bonus=False)
        i = (await self.db.create_payment_intent(123, "telegram_stars", "p1000", 100, 75, "XTR"))["id"]
        for charge in ("A", "B"):
            self.assertTrue(await self.db.credit_stars_payment(123, 100, 75, charge, intent_id=i))
            self.assertTrue((await self.db.refund_stars_payment(123, charge))["done"])
            self.assertFalse(await self.db.credit_stars_payment(123, 100, 75, charge, intent_id=i))
        self.assertEqual((await self.db.balances(123))["paid_credits"], 0)

    async def test_two_distinct_stars_charges(self):
        await self.user(bonus=False)
        intent = await self.db.create_payment_intent(123, "telegram_stars", "p1000", 100, 75, "XTR")
        for charge in ("qa-first", "qa-second", "qa-first", "qa-second"):
            await self.db.credit_stars_payment(123, 100, 75, charge, intent_id=intent["id"])
        self.assertEqual((await self.wallet(123))["paid_credits"], 200)


    async def test_stars_refund_takes_credits_back_once_and_never_goes_negative(self):
        await self.user(bonus=False)
        intent = await self.db.create_payment_intent(123, "telegram_stars", "p1000", 100, 75, "XTR")
        await self.db.credit_stars_payment(123, 100, 75, "ch-r", intent_id=intent["id"])
        await self.db.change_balance(123, -30, "spent", paid_only=True)
        first = await self.db.refund_stars_payment(123, "ch-r")
        again = await self.db.refund_stars_payment(123, "ch-r")
        self.assertEqual((first["done"], first["debited"], first["deficit"]), (True, 70, 30))  # 30 were spent: manual review
        self.assertFalse(again["done"])
        wallet = await self.wallet(123)
        self.assertEqual((wallet["paid_credits"], wallet["balance"]), (0, 0))
        self.assertEqual((await self.db.payment_intent(intent["id"]))["status"], "reconciliation")

    async def test_refunded_stars_no_longer_count_towards_the_spend_limit_exemption(self):
        await self.user(bonus=False)
        await self.db.credit_stars_payment(123, 3330, 333, "ch-big")            # 333 stars at 1.5 RUB/star = 499.5 RUB >= 499
        self.assertTrue(await self.db.limit_exempt(123, 499, 1.5))
        self.assertEqual(await self.db.user_topup_rub(123, 1.5), 333 * 1.5)
        await self.db.refund_stars_payment(123, "ch-big")                      # Telegram took the payment back
        self.assertEqual(await self.db.user_topup_rub(123, 1.5), 0)
        self.assertFalse(await self.db.limit_exempt(123, 499, 1.5))            # the exemption is gone with the money

    async def test_refund_of_the_first_referred_payment_revokes_the_referral_bonus_once(self):
        await self.user(1, bonus=False)
        await self.user(2, bonus=False, referrer=1)
        await self.db.credit_stars_payment(2, 100, 75, "c1")
        await self.db.credit_stars_payment(2, 100, 75, "c2")
        later = await self.db.refund_stars_payment(2, "c2")  # not the first payment: the bonus stays
        self.assertEqual(later["referral_revoked"], {"referrer": 0, "user": 0})
        self.assertEqual((await self.db.balances(1))["bonus_credits"], 20)
        await self.db.change_balance(1, -5, "spent", paid_only=False)  # the referrer already spent part of the bonus
        first = await self.db.refund_stars_payment(2, "c1")
        self.assertEqual(first["referral_revoked"], {"referrer": 15, "user": 20})
        again = await self.db.refund_stars_payment(2, "c1")
        self.assertFalse(again["done"])
        self.assertEqual(await self.db.balances(1), {"paid_credits": 0, "bonus_credits": 0, "balance": 0})  # never negative
        self.assertEqual((await self.db.balances(2))["bonus_credits"], 0)
        async with self.db.engine.connect() as conn:
            rows = (await query(conn, "SELECT count(*) FROM ledger WHERE reason LIKE 'Отзыв%'")).scalar_one()
        self.assertEqual(rows, 2)

    async def test_merge_requires_an_empty_web_account_and_moves_history(self):
        await self.user(111, bonus=False)  # telegram account
        web = await self.db.login_identity("email", "a@example.com")
        self.assertEqual(await self.db.merge_empty_web_account(web, 111), "merged")
        self.assertEqual(await self.db.telegram_account(111), 111)
        async with self.db.engine.connect() as conn:
            owner = (await query(conn, "SELECT user_id FROM auth_identities WHERE provider='email' AND provider_subject='a@example.com'")).scalar_one()
            merged = (await query(conn, "SELECT merged_into FROM users WHERE user_id=:u", u=web)).scalar_one()
        self.assertEqual((owner, merged), (111, 111))
        # an account with money or an open reservation is never merged
        rich = await self.db.login_identity("email", "b@example.com")
        async with self.db.engine.begin() as conn:
            await self.db._grant_bonus(conn, rich, 5, "promo")
        self.assertEqual(await self.db.merge_empty_web_account(rich, 111), "conflict")
        self.assertEqual((await self.wallet(rich))["bonus_credits"], 5)

    async def test_web_registration_stores_a_valid_referrer_once(self):
        await self.user(111, bonus=False)
        web = await self.db.login_identity("email", "r1@example.com", referrer_id=111)
        self.assertEqual(await self.db.referrer_of(web), 111)
        self.assertEqual(await self.db.login_identity("email", "r1@example.com", referrer_id=999), web)  # an existing account keeps its referrer
        self.assertEqual(await self.db.referrer_of(web), 111)
        ghost = await self.db.login_identity("yandex", "ya-r2", "Ya", referrer_id=424242)  # an unknown author is ignored
        self.assertIsNone(await self.db.referrer_of(ghost))
        plain = await self.db.login_identity("email", "r3@example.com")
        self.assertIsNone(await self.db.referrer_of(plain))

    async def test_telegram_id_linked_to_a_web_account_gets_no_second_welcome_bonus(self):
        web = await self.db.login_identity("email", "c@example.com")
        self.assertEqual(await self.db.link_telegram(web, 222), "linked")
        await self.db.ensure_user(222, "tg")  # the bot sees the same Telegram id
        self.assertTrue(await self.db.welcome_bonus_claimed(222))  # already marked: no second bonus
        self.assertFalse(await self.db.claim_welcome_bonus(222))

    async def test_enhance_request_is_claimed_once(self):
        await self.user(bonus=False)
        self.assertEqual((await self.db.enhance_claim(123, "rid-12345678", "fp1"))[0], "new")
        self.assertEqual((await self.db.enhance_claim(123, "rid-12345678", "fp1"))[0], "pending")
        self.assertEqual((await self.db.enhance_claim(123, "rid-12345678", "other"))[0], "conflict")
        await self.db.enhance_finish(123, "rid-12345678", "done", "text", 1)
        state, saved = await self.db.enhance_claim(123, "rid-12345678", "fp1")
        self.assertEqual((state, saved["result_text"]), ("done", "text"))

    async def test_wallet_vs_ledger_mismatch_and_manual_resolution_are_journaled(self):
        await self.user(bonus=False)
        await self.db.admin_credit(1, 123, 20)
        async with self.db.engine.begin() as conn:
            await query(conn, "UPDATE wallets SET paid_credits=paid_credits+5, balance=balance+5 WHERE user_id=123")
        rows = await self.db.admin_wallet_ledger_mismatches()
        self.assertEqual([(r["user_id"], r["balance"], r["ledger_sum"]) for r in rows], [(123, 25, 20)])
        state, row = await self.db.create_job(123, self.job(), 10, "x", paid_only=True)
        await self.db.mark_reconciliation(row["id"])
        self.assertEqual(await self.db.resolve_reconciliation(9, row["id"], "refund", "dispute"), "refunded")
        self.assertEqual(await self.db.resolve_reconciliation(9, row["id"], "refund"), "noop")
        async with self.db.engine.connect() as conn:
            logged = (await query(conn, "SELECT COUNT(*) FROM admin_audit_log WHERE admin_id=9")).scalar_one()
        self.assertEqual(logged, 2)

    async def test_edit_quote_limit_and_queue_recovery(self):
        import tempfile
        from test_sprint6_jobs import Backend, REAL_PNG
        from web_jobs import WebJobs
        from web_storage import ResultStorage
        await self.user(bonus=False)
        await self.db.admin_credit(1, 123, 100)
        with tempfile.TemporaryDirectory() as root:
            backend = Backend()
            jobs = WebJobs(self.db, ResultStorage(root, 1), backend)
            form = dict(action="photo_edit", edit_preset="custom", edit_tier="speed",
                        model="edit_speed", offered_slot="edit_speed", prompt="qa",
                        request_id="bot-123-123", images=[(REAL_PNG, "image/png")])
            before = await self.db.ledger(123)
            status, body = await jobs.submit(123, form, telegram_id=123, max_credits=5)
            self.assertEqual((status, body["credits"]), (409, 7))
            self.assertEqual(await self.db.ledger(123), before)
            self.assertEqual(await self.db.queued_count(), 0)
            for _ in range(2):
                status, body = await jobs.submit(123, form, telegram_id=123, max_credits=7)
                self.assertEqual(status, 202)
            self.assertEqual((await self.wallet(123))["paid_credits"], 93)
            self.assertEqual(await self.db.queued_count(), 1)
            self.assertEqual(len(await self.db.ledger(123)), len(before)+1)
            row = await self.db.claim_next_job()
            self.assertEqual(str(row["id"]), body["generation_id"])
            self.assertIsNone(await self.db.claim_next_job())
            self.assertEqual(backend.calls, 0)

    async def test_editor_worker_process_restart(self):
        import sys
        import tempfile
        from pathlib import Path
        from test_sprint6_jobs import Backend, REAL_PNG
        from web_jobs import WebJobs
        from web_storage import ResultStorage

        await self.user(bonus=False)
        await self.db.admin_credit(1, 123, 100)
        with tempfile.TemporaryDirectory() as root:
            storage = ResultStorage(root, 1)
            jobs = WebJobs(self.db, storage, Backend())

            async def submit(rid):
                form = dict(action="photo_edit", edit_preset="custom", edit_tier="speed",
                            model="edit_speed", offered_slot="edit_speed", prompt="qa",
                            request_id=rid, images=[(REAL_PNG, "image/png")])
                status, body = await jobs.submit(123, form, telegram_id=123, max_credits=7)
                self.assertEqual(status, 202)
                row = await self.db.job_by_id(body["generation_id"])
                path = Path(storage.path(row["params"]["inputs"][0]["key"]))
                self.assertTrue(path.is_file())
                return row["id"], path

            async def worker(mode, expected=0):
                proc = await asyncio.create_subprocess_exec(
                    sys.executable, "-c", "import sys; sys.path.insert(0, 'tests'); "
                    "from test_postgresql import run_editor_worker; run_editor_worker()",
                    mode, root, cwd=Path(__file__).resolve().parents[1])
                try:
                    self.assertEqual(await asyncio.wait_for(proc.wait(), 40), expected)
                finally:
                    if proc.returncode is None:
                        proc.kill()
                        await proc.wait()

            first, photo = await submit("bot-123-456")
            await worker("finish")
            done = await self.db.job_by_id(first)
            self.assertEqual(done["status"], "succeeded")
            self.assertNotIn("inputs", done["params"])
            self.assertFalse(photo.exists())
            self.assertEqual((await self.wallet(123))["paid_credits"], 93)
            second, photo = await submit("bot-123-457")
            before = await self.db.ledger(123)
            await worker("interrupt", 73)
            self.assertEqual((await self.db.job_by_id(second))["status"], "running")
            for _ in range(2):
                await worker("recover")
                self.assertEqual((await self.db.job_by_id(second))["status"], "reconciliation")
                self.assertEqual(await self.db.ledger(123), before)
                self.assertEqual((await self.wallet(123))["paid_credits"], 86)
                self.assertTrue(photo.exists())
                self.assertIsNone(await self.db.claim_next_job())
            self.assertEqual((Path(root) / "calls").read_text().splitlines(), ["finish", "interrupt"])


def run_editor_worker():
    """Fresh interpreter, real disposable queue and mock provider only."""
    import sys
    from pathlib import Path
    from unittest.mock import AsyncMock, patch
    import web_jobs
    from web_storage import ResultStorage
    from test_sprint6_jobs import Backend

    mode, root = sys.argv[1:]
    url = os.environ["TEST_DATABASE_URL"]
    parsed = make_url(url)
    if (parsed.database, parsed.username) != ("gptstudio_test", "gptstudio_ci"):
        raise RuntimeError("Disposable database required")

    class OfflineBackend(Backend):
        async def edit(self, *args):
            with (Path(root) / "calls").open("a") as log:
                print(mode, file=log)
            if mode == "interrupt":
                os._exit(73)  # Simulate sudden process loss inside an accepted call.
            return await self._out()

    async def run():
        db = Database(url)
        jobs = web_jobs.WebJobs(db, ResultStorage(root, 1), OfflineBackend())
        try:
            with patch.object(web_jobs.mc, "get_usd_rub", AsyncMock(return_value=90)):
                await jobs.start()
                await asyncio.wait_for(jobs.queue.join(), 20)
        finally:
            await jobs.stop()
            await db.close()

    asyncio.run(run())
