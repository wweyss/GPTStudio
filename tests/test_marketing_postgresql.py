"""Integration tests isolated in a rolled-back schema, never the existing app tables."""
import os
import unittest
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

from marketing.schema import STATEMENTS
from marketing.attribution import AttributionStore
from marketing.report import MarketingReport
from marketing.store import Conflict, MarketingStore


@unittest.skipUnless(os.getenv("TEST_DATABASE_URL"), "Requires disposable PostgreSQL TEST_DATABASE_URL")
class MarketingPostgreSQLTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        url = make_url(os.environ["TEST_DATABASE_URL"])
        if url.database != "gptstudio_test" or url.username != "gptstudio_ci":
            self.fail("Refusing to use a non-test database")
        self.engine = create_async_engine(url)
        self.addAsyncCleanup(self.engine.dispose)
        self.conn = await self.engine.connect()
        self.addAsyncCleanup(self.conn.close)
        self.tx = await self.conn.begin()
        self.addAsyncCleanup(self.tx.rollback)
        self.assertEqual(tuple((await self.conn.execute(text("SELECT current_database(), current_user"))).one()),
                         ("gptstudio_test", "gptstudio_ci"))
        schema = "marketing_test_" + uuid4().hex
        await self.conn.execute(text(f"CREATE SCHEMA {schema}"))
        await self.conn.execute(text(f"SET LOCAL search_path TO {schema}, pg_catalog"))
        await self.conn.execute(text("CREATE TABLE users(user_id BIGINT PRIMARY KEY, created_at TIMESTAMPTZ NOT NULL DEFAULT now(), merged_into BIGINT REFERENCES users(user_id))"))
        await self.conn.execute(text("INSERT INTO users(user_id) VALUES (7), (8)"))
        for statement in STATEMENTS:
            await self.conn.execute(text(statement))
        await self.conn.execute(text("ALTER TABLE marketing_clicks ADD COLUMN rb_clickid VARCHAR(256)"))
        self.store = MarketingStore()
        self.attribution = AttributionStore()
        self.campaign = await self.store.create_campaign(self.conn, 7, "Новый год")
        self.data = {"campaign_id": str(self.campaign["id"]), "platform_name": "Канал",
                     "utm_source": "telegram", "utm_medium": "paid", "spend_kopecks": 150000}
        self.placement = await self.store.create_placement(self.conn, 7, self.data)

    async def test_placement_history_and_optimistic_version(self):
        pid = self.placement["id"]
        updated = await self.store.update_placement(self.conn, 7, pid, 1, dict(self.data, actual_views=0))
        self.assertEqual(updated["actual_views"], 0)
        self.assertEqual(updated["version"], 2)
        with self.assertRaises(Conflict):
            await self.store.update_placement(self.conn, 7, pid, 1, self.data)
        with self.assertRaises(ValueError):
            await self.store.update_placement(self.conn, 7, pid, 2, dict(self.data, utm_source="vk"))
        count = (await self.conn.execute(text("SELECT count(*) FROM marketing_changes"))).scalar_one()
        self.assertEqual(count, 3)

    async def test_clicks_separate_platforms_and_anonymization(self):
        pid, browser = self.placement["id"], uuid4()
        click = await self.store.record_click(self.conn, pid, "bot", browser, rb_clickid="QA123")
        self.assertEqual(click["rb_clickid"], "QA123")
        await self.store.record_click(self.conn, pid, "web", browser)
        suspect = await self.store.record_click(self.conn, pid, "bot", None, True)
        self.assertIsNotNone(await self.store.verified_click(self.conn, click["id"], "bot"))
        self.assertIsNone(await self.store.verified_click(self.conn, click["id"], "web"))
        self.assertIsNone(await self.store.verified_click(self.conn, suspect["id"], "bot"))
        now = datetime.now(timezone.utc)
        counts = await self.store.click_totals(self.conn, pid, now - timedelta(days=1), now + timedelta(days=1))
        self.assertEqual(counts["raw_clicks"], 3)
        self.assertEqual(counts["eligible_clicks"], 2)
        self.assertEqual(counts["observed_browsers"], 1)
        self.assertEqual(counts["suspicious_clicks"], 1)
        await self.conn.execute(text("UPDATE marketing_clicks SET occurred_at=now()-interval '31 days' WHERE id=:id"), {"id": click["id"]})
        await self.store.anonymize_expired_visitors(self.conn)
        self.assertIsNone(await self.store.verified_click(self.conn, click["id"], "bot"))
        row = (await self.conn.execute(text("SELECT browser_id, rb_clickid FROM marketing_clicks WHERE id=:id"), {"id": click["id"]})).one()
        self.assertEqual(tuple(row), (None, None))

    async def test_idempotent_confirmed_event_across_platforms(self):
        event = dict(event_type="topup_completed", operation_key="ledger:123", platform="bot",
                     occurred_at=datetime.now(timezone.utc), user_id=7, placement_id=self.placement["id"])
        self.assertTrue(await self.store.record_event(self.conn, **event))
        self.assertFalse(await self.store.record_event(self.conn, **dict(event, platform="web")))
        with self.assertRaises(ValueError):
            await self.store.record_event(self.conn, **dict(event, user_id=None))
        with self.assertRaises(ValueError):
            await self.store.record_event(self.conn, **dict(event, event_type="first_payment"))
        count = (await self.conn.execute(text("SELECT count(*) FROM marketing_events"))).scalar_one()
        self.assertEqual(count, 1)

    async def test_claim_browser_history_preserves_first_touch_and_rejects_reuse(self):
        pid, browser = self.placement["id"], uuid4()
        second = await self.store.create_placement(self.conn, 7, dict(self.data, utm_source="max"))
        older = await self.store.record_click(self.conn, pid, "web", browser)
        newer = await self.store.record_click(self.conn, second["id"], "web", browser)
        await self.conn.execute(text("UPDATE marketing_clicks SET occurred_at=now()-interval '2 hours' WHERE id=:id"), {"id": older["id"]})
        await self.conn.execute(text("UPDATE marketing_clicks SET occurred_at=now()-interval '1 hour' WHERE id=:id"), {"id": newer["id"]})
        self.assertFalse(await self.attribution.claim_click(self.conn, user_id=7, click_id=older["id"], platform="web", browser_id=uuid4()))
        self.assertFalse(await self.attribution.claim_click(self.conn, user_id=7, click_id=older["id"], platform="bot"))
        self.assertEqual(await self.attribution.claim_registration_browser_history(self.conn, user_id=7, browser_id=browser), 2)
        self.assertEqual(await self.attribution.claim_registration_browser_history(self.conn, user_id=7, browser_id=browser), 0)
        self.assertFalse(await self.attribution.claim_click(self.conn, user_id=8, click_id=older["id"], platform="web", browser_id=browser))
        state = await self.attribution.account_attribution(self.conn, 7)
        self.assertEqual(state["first_placement_id"], pid)
        self.assertEqual(state["last_placement_id"], second["id"])

    async def test_preview_expired_and_post_registration_click_not_acquisition(self):
        pid = self.placement["id"]
        await self.conn.execute(text("UPDATE users SET created_at=now()-interval '1 day' WHERE user_id=7"))
        recent = await self.store.record_click(self.conn, pid, "bot")
        preview = await self.store.record_click(self.conn, pid, "bot", suspected=True)
        expired = await self.store.record_click(self.conn, pid, "bot")
        await self.conn.execute(text("UPDATE marketing_clicks SET occurred_at=now()-interval '31 days' WHERE id=:id"), {"id": expired["id"]})
        self.assertFalse(await self.attribution.claim_click(self.conn, user_id=7, click_id=preview["id"], platform="bot"))
        self.assertFalse(await self.attribution.claim_click(self.conn, user_id=7, click_id=expired["id"], platform="bot"))
        self.assertTrue(await self.attribution.claim_click(self.conn, user_id=7, click_id=recent["id"], platform="bot"))
        self.assertFalse(await self.attribution.claim_click(self.conn, user_id=8, click_id=recent["id"], platform="bot"))
        state = await self.attribution.account_attribution(self.conn, 7)
        self.assertIsNone(state["first_placement_id"])
        self.assertEqual(state["last_placement_id"], pid)

    async def test_merge_and_cohort_payments_do_not_duplicate_accounts(self):
        pid = self.placement["id"]
        second = await self.store.create_placement(self.conn, 7, dict(self.data, utm_source="max"))
        # Two separate accounts had different touches. Older account owns the
        # acquisition after the real merge; the newer contact remains last touch.
        await self.conn.execute(text("UPDATE users SET created_at=now()-interval '2 hours' WHERE user_id=7"))
        await self.conn.execute(text("UPDATE users SET created_at=now()-interval '1 hour' WHERE user_id=8"))
        first = await self.store.record_click(self.conn, pid, "bot")
        later = await self.store.record_click(self.conn, second["id"], "miniapp")
        await self.conn.execute(text("UPDATE marketing_clicks SET occurred_at=now()-interval '3 hours' WHERE id=:id"), {"id": first["id"]})
        await self.conn.execute(text("UPDATE marketing_clicks SET occurred_at=now()-interval '90 minutes' WHERE id=:id"), {"id": later["id"]})
        self.assertTrue(await self.attribution.claim_click(self.conn, user_id=7, click_id=first["id"], platform="bot"))
        self.assertTrue(await self.attribution.claim_click(self.conn, user_id=8, click_id=later["id"], platform="miniapp"))
        await self.conn.execute(text("UPDATE users SET merged_into=7 WHERE user_id=8"))
        await self.conn.execute(text("INSERT INTO users(user_id) VALUES (9)"))
        state = await self.attribution.account_attribution(self.conn, 8)
        self.assertEqual(state["canonical_id"], 7)
        self.assertEqual(state["first_placement_id"], pid)
        self.assertEqual(state["last_placement_id"], second["id"])
        now = (await self.conn.execute(text("SELECT now()"))).scalar_one()
        for kind, key, uid in (("topup_completed", "ledger:11", 7),
                               ("topup_completed", "ledger:12", 8),
                               ("generation_completed", "job:1", 8),
                               ("topup_completed", "ledger:13", 9)):
            self.assertTrue(await self.store.record_event(self.conn, event_type=kind, operation_key=key,
                           platform="web", occurred_at=now, user_id=uid))
        start = now - timedelta(days=1)
        rows = await MarketingReport().cohorts(self.conn, cohort_from=start, cohort_to=now+timedelta(seconds=1),
                                               observed_to=now+timedelta(seconds=2), coverage_from=start)
        by_placement = {row["placement_id"]: row for row in rows}
        self.assertEqual(set(by_placement), {pid, None})
        paid = by_placement[pid]
        self.assertEqual((paid["new_registrations"], paid["activated_users"], paid["new_paying_users"],
                          paid["repeat_paying_users"], paid["completed_topups"]), (1, 1, 1, 1, 2))
        unknown = by_placement[None]
        # Payment before first generation is still a valid payment.
        self.assertEqual((unknown["new_registrations"], unknown["activated_users"], unknown["new_paying_users"]), (1, 0, 1))


    async def test_lifetime_performance_zero_coverage_filters_existing_and_conversion(self):
        pid = self.placement["id"]
        unused = await self.store.create_placement(self.conn, 7, dict(self.data, utm_source="max"))
        old = await self.store.create_placement(self.conn, 7, self.data)
        now = (await self.conn.execute(text("SELECT now()"))).scalar_one()
        await self.conn.execute(text("UPDATE marketing_placements SET created_at=now()-interval '2 days' WHERE id=:id"), {"id": old["id"]})
        await self.conn.execute(text("UPDATE users SET created_at=now()-interval '1 hour' WHERE user_id=8"))
        # Registration is after the first click and the other user was already registered.
        first = await self.store.record_click(self.conn, pid, "bot", uuid4())
        await self.conn.execute(text("UPDATE marketing_clicks SET occurred_at=now()-interval '5 minutes' WHERE id=:id"), {"id": first["id"]})
        recent = await self.store.record_click(self.conn, pid, "web", None)
        await self.store.record_click(self.conn, pid, "web", None, True)
        self.assertTrue(await self.attribution.claim_click(self.conn, user_id=7, click_id=first["id"], platform="bot"))
        # A separate verified Telegram touch after registration.
        returning = await self.store.record_click(self.conn, pid, "bot", uuid4())
        self.assertTrue(await self.attribution.claim_click(self.conn, user_id=8, click_id=returning["id"], platform="bot"))
        for key in ("ledger:1","ledger:2"):
            await self.store.record_event(self.conn, event_type="topup_completed", operation_key=key,
                                          platform="web", occurred_at=now, user_id=7)
        _, rows = await MarketingReport().placement_snapshot(self.conn, coverage_from=now-timedelta(days=1))
        by_id = {r["placement_id"]:r for r in rows}
        self.assertEqual(set(by_id), {pid, unused["id"], old["id"]})
        self.assertEqual(by_id[pid]["eligible_clicks"], 3)
        self.assertEqual(by_id[pid]["suspicious_clicks"], 1)
        self.assertEqual(by_id[pid]["new_registrations"], 1)
        self.assertEqual(by_id[pid]["existing_reengaged_users"], 1)
        self.assertEqual(by_id[pid]["new_paying_users"], 1)
        self.assertEqual(by_id[pid]["repeat_topups"], 1)
        self.assertEqual(by_id[pid]["cac_rub"], 1500)
        self.assertIsNone(by_id[pid]["observed_browsers"])
        self.assertEqual(by_id[unused["id"]]["new_registrations"], 0)
        self.assertIsNone(by_id[old["id"]]["new_registrations"])
        self.assertFalse(by_id[old["id"]]["complete_coverage"])
        _, filtered = await MarketingReport().placement_snapshot(
            self.conn, coverage_from=now-timedelta(days=1), source="max")
        self.assertEqual([r["placement_id"] for r in filtered], [unused["id"]])

    async def test_confirmed_ledger_and_free_job_facts(self):
        # Isolated minimal schema matches the authoritative columns in 0040.
        await self.conn.execute(text("""
            CREATE TABLE ledger(user_id BIGINT, created_at TIMESTAMPTZ DEFAULT now(),
                settle_state TEXT, amount BIGINT, reason TEXT, settled_at TIMESTAMPTZ,
                settled_paid_credits BIGINT, api_usd NUMERIC, api_usd_estimated BOOLEAN,
                stars INTEGER, charge_id TEXT)
        """))
        await self.conn.execute(text("""
            CREATE TABLE generation_jobs(user_id BIGINT, updated_at TIMESTAMPTZ DEFAULT now(),
                status TEXT, refunded BOOLEAN, reservation_ledger_id BIGINT,
                charged_credits BIGINT, api_usd NUMERIC, api_usd_estimated BOOLEAN)
        """))
        await self.conn.execute(text("""
            CREATE TABLE payment_intents(user_id BIGINT, currency TEXT, amount_minor BIGINT,
                paid_at TIMESTAMPTZ, refunded_at TIMESTAMPTZ, status TEXT, refund_events JSONB)
        """))
        pid = self.placement["id"]
        click = await self.store.record_click(self.conn, pid, "bot", uuid4())
        await self.conn.execute(text("UPDATE marketing_clicks SET occurred_at=now()-interval '1 minute' WHERE id=:id"), {"id":click["id"]})
        await self.attribution.claim_click(self.conn, user_id=7, click_id=click["id"], platform="bot")
        await self.conn.execute(text("""
            INSERT INTO ledger(user_id, settle_state, amount, reason, settled_at, settled_paid_credits, api_usd, api_usd_estimated, stars, charge_id)
            VALUES (7,'captured',-100,'generation',now(),80,.02,FALSE,NULL,NULL),
                   (7,'captured',-10,'Улучшение промпта',now(),0,.01,TRUE,NULL,NULL),
                   (7,'refunded',-999,'failed',NULL,NULL,NULL,FALSE,NULL,NULL),
                   (7,NULL,1000,'topup',NULL,NULL,NULL,FALSE,25,'unique1'),
                   (7,NULL,1000,'topup',NULL,NULL,NULL,FALSE,0,'unique2')
        """))
        await self.conn.execute(text("""
            INSERT INTO generation_jobs(user_id,status,refunded,reservation_ledger_id,charged_credits,api_usd,api_usd_estimated)
            VALUES (7,'succeeded',FALSE,NULL,0,.01,FALSE),
                   (7,'succeeded',FALSE,1,100,.02,FALSE)
        """))
        await self.conn.execute(text("""
            INSERT INTO payment_intents VALUES (7,'RUB',10000,now(),now(),'paid',
                jsonb_build_array(jsonb_build_object('minor',4000,'at',now()),
                                  jsonb_build_object('minor',6000,'at',now()+interval '1 day')))
        """))
        now = (await self.conn.execute(text("SELECT now()"))).scalar_one()
        _, rows = await MarketingReport(confirmed=True, usd_rub=lambda: 100).placement_snapshot(
            self.conn, coverage_from=now-timedelta(days=1))
        row = rows[0]
        self.assertEqual(row["new_registrations"], 1)
        self.assertEqual(row["activated_users"], 1)
        self.assertEqual(row["completed_topups"], 2)
        self.assertEqual(row["new_paying_users"], 1)
        self.assertEqual(row["paid_credits"], 80)
        self.assertEqual(float(row["nominal_paid_rub"]), 8)
        self.assertEqual(float(row["api_cost_rub"]), 4)
        self.assertEqual(float(row["nominal_margin_rub"]), 3)
        self.assertEqual(row["received_rub_kopecks"], 10000)
        self.assertEqual(row["refunded_rub_kopecks"], 4000)
        self.assertEqual(row["received_stars"], 25)
        self.assertIsNone(row["romi_pct"])
