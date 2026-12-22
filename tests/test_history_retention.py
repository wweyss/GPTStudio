"""History retention: period validation, manual clear (soft-hide), 30-day ceiling, endpoint auth/CSRF, and migration shape."""
import re
import unittest
from unittest import mock
from pathlib import Path

import database
from test_sprint6 import ORIGIN, FakeDB, PlatformCase

ROOT = Path(__file__).resolve().parent.parent


class RetentionDB(FakeDB):
    def __init__(self):
        super().__init__()
        self.retention, self.cleared, self.hidden_calls, self.trash_calls, self.outcome = {}, [], [], [], "ok"

    async def history_retention(self, uid):
        return self.retention.get(uid, "90d")

    async def set_history_retention(self, uid, value):
        if value not in database.HISTORY_RETENTION_SECONDS:
            return False
        self.retention[uid] = value
        return True

    async def hide_history(self, uid):
        self.cleared.append(uid)
        return 0, 0

    async def list_generations(self, uid, limit=20, cursor=None, kind=None, q=None, oldest=False):
        self.trash_calls.append(("lib", uid, q))
        self.last_list = (kind, oldest)
        return [], False

    async def list_trash(self, uid, limit=20, cursor=None, q=None):
        self.trash_calls.append(("trash", uid, q))
        return [], False

    async def set_generation_hidden(self, uid, gid, hidden):
        self.hidden_calls.append((uid, gid, hidden))
        return self.outcome


class RetentionUnits(unittest.TestCase):
    def test_periods(self):
        self.assertEqual({k: database.retention_seconds(k) for k in ("1h", "24h", "7d", "30d", "90d")},
                         {"1h": 3600, "24h": 86400, "7d": 604800, "30d": 2592000, "90d": 7776000})

    def test_unknown_or_missing_falls_back_to_90_days_ceiling(self):
        for bad in (None, "", "90d", "forever", "1H"):
            self.assertEqual(database.retention_seconds(bad), 90 * 86400)
        self.assertEqual(database.DEFAULT_RETENTION, "90d")
        self.assertLessEqual(max(database.HISTORY_RETENTION_SECONDS.values()), database.MAX_RETENTION_SECONDS)

    def test_sql_filters_hidden_and_old_rows_without_delete(self):
        src = (ROOT / "database.py").read_text(encoding="utf-8")
        for name in ("list_generations", "get_generation", "list_dialogs", "dialog_messages"):
            body = src.split(f"async def {name}", 1)[1].split("    async def ", 1)[0]
            self.assertIn("hidden_at IS NULL", body, name)
        sweep = src.split("async def hide_expired_history", 1)[1].split("    async def ", 1)[0]
        self.assertIn("LEAST(", sweep)
        self.assertNotIn("DELETE", sweep)
        manual = src.split("async def hide_history", 1)[1].split("    async def ", 1)[0]
        self.assertNotIn("DELETE", manual)
        self.assertNotIn("ledger", manual)
        self.assertNotIn("wallets", manual)

    def test_migration_is_additive_and_chained(self):
        text = (ROOT / "migrations/versions/0012_history_retention.py").read_text(encoding="utf-8")
        self.assertIn('down_revision = "0011_message_model"', text)
        self.assertNotRegex(text, r"(?i)\bDELETE\b|\bTRUNCATE\b|DROP TABLE")
        for needle in ("history_retention", "'1h','24h','7d','30d'", "generation_jobs ADD COLUMN IF NOT EXISTS hidden_at", "dialogs ADD COLUMN IF NOT EXISTS hidden_at"):
            self.assertIn(needle, text)


class RetentionApi(PlatformCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.db.__class__ = RetentionDB
        self.db.retention, self.db.cleared, self.db.hidden_calls, self.db.trash_calls, self.db.outcome = {}, [], [], [], "ok"

    async def post(self, path, body):
        return await self.client.post(path, json=body, headers={**ORIGIN, "X-CSRF-Token": await self.csrf()})

    async def test_history_filter_and_order_are_validated(self):
        await self.login()
        self.assertEqual((await self.client.get("/api/miniapp/history?kind=photo&order=old")).status, 200)
        self.assertEqual(self.db.last_list, ("photo", True))
        self.assertEqual((await self.client.get("/api/miniapp/history")).status, 200)
        self.assertEqual(self.db.last_list, (None, False))
        self.assertEqual((await self.client.get("/api/miniapp/history?order=sideways")).status, 400)
        self.assertEqual((await self.client.get("/api/miniapp/history?kind=bogus")).status, 400)

    async def test_requires_login(self):
        self.assertEqual((await self.client.get("/api/history/settings")).status, 401)
        self.assertEqual((await self.client.post("/api/history/clear", json={}, headers=ORIGIN)).status, 401)

    async def test_save_valid_and_reject_invalid_periods(self):
        await self.login()
        for value in ("1h", "24h", "7d", "30d", "90d"):
            r = await self.post("/api/history/settings", {"history_retention": value})
            self.assertEqual((r.status, (await r.json())["history_retention"]), (200, value))
        for bad in ("365d", "", None, 7, "1H"):
            self.assertEqual((await self.post("/api/history/settings", {"history_retention": bad})).status, 400)
        self.assertEqual((await (await self.client.get("/api/history/settings")).json())["history_retention"], "90d")

    async def test_writes_need_csrf(self):
        await self.login()
        self.assertEqual((await self.client.post("/api/history/settings", json={"history_retention": "1h"}, headers=ORIGIN)).status, 403)
        self.assertEqual((await self.client.post("/api/history/clear", json={}, headers=ORIGIN)).status, 403)
        self.assertEqual(self.db.cleared, [])

    async def test_manual_clear_hides_only_own_history(self):
        await self.login()
        r = await self.post("/api/history/clear", {})
        self.assertEqual(r.status, 200)
        self.assertEqual(len(self.db.cleared), 1)

    async def test_trash_hide_restore_need_login_and_csrf(self):
        gid = "6b0f0b52-6d5e-4f43-9d1c-0a0a0a0a0a0a"
        for path in ("hide", "restore"):
            self.assertEqual((await self.client.post(f"/api/history/{gid}/{path}", json={}, headers=ORIGIN)).status, 401)
        await self.login()
        for path in ("hide", "restore"):
            self.assertEqual((await self.client.post(f"/api/history/{gid}/{path}", json={}, headers=ORIGIN)).status, 403)
        self.assertEqual(self.db.hidden_calls, [])

    async def test_hide_restore_outcomes(self):
        await self.login()
        gid = "6b0f0b52-6d5e-4f43-9d1c-0a0a0a0a0a0a"
        self.assertEqual((await self.post(f"/api/history/{gid}/hide", {})).status, 200)
        self.assertEqual((await self.post(f"/api/history/{gid}/restore", {})).status, 200)
        self.assertEqual([c[2] for c in self.db.hidden_calls], [True, False])
        self.db.outcome = "expired"
        self.assertEqual((await self.post(f"/api/history/{gid}/restore", {})).status, 409)
        self.db.outcome = "missing"
        self.assertEqual((await self.post(f"/api/history/{gid}/restore", {})).status, 404)

    async def test_trash_listing_and_search_are_scoped(self):
        await self.login()
        r = await self.client.get("/api/miniapp/history?trash=1&q=%D0%BA%D0%BE%D1%82")
        self.assertEqual(r.status, 200)
        r = await self.client.get("/api/miniapp/history?q=cat")
        self.assertEqual(r.status, 200)
        self.assertEqual([c[0] for c in self.db.trash_calls], ["trash", "lib"])
        self.assertEqual(self.db.trash_calls[0][2], "кот")

    async def test_topup_examples_come_from_the_charging_quote_and_floor(self):
        from decimal import Decimal
        import models_catalog as mc
        prices = {"banana3": 12, "wan": 130, "primary": 7}

        async def fake(spec, *a, **k):
            return mc.Quote(spec, spec.model, Decimal(1), prices[spec.key], available=spec.key != "primary")
        self.platform._topup_units = None
        with mock.patch.object(mc, "quote", fake):
            body = await (await self.client.get("/api/web/topup")).json()
        first = body["packages"][0]
        self.assertEqual(first["examples"], [{"label": "фото в Nano Banana 3", "count": 1000 // 12},
                                              {"label": "видео по 5 с (HappyWan 4.0)", "count": 1000 // 130}])   # unavailable slot: no invented line
        self.assertTrue(all(isinstance(e["count"], int) and e["count"] >= 1 for p in body["packages"] for e in p["examples"]))

    async def test_topup_window_data_is_public_display_only(self):
        with mock.patch("models_catalog.quote", mock.AsyncMock(side_effect=RuntimeError)):
            self.platform._topup_units = None
            r = await self.client.get("/api/web/topup")
        body = await r.json()
        self.assertEqual(r.status, 200)
        self.assertFalse(body["methods"]["yookassa"] or body["methods"]["crypto"] or body["methods"]["promo"])   # nothing configured in the test env
        self.assertTrue(body["packages"] and all(set(p) == {"key", "name", "credits", "stars", "rub", "bonus", "examples"} for p in body["packages"]))
        self.assertEqual({p["bonus"] for p in body["packages"]}, {0})
        self.assertEqual([(p["credits"], p["rub"]) for p in body["packages"]], [(1000, 100), (2500, 250), (5000, 500), (10000, 1000), (25000, 2500)])
        self.assertFalse(body["legal"]["ready"])
        self.assertEqual(set(body["legal"]["links"]), {"offer", "tariffs", "privacy", "terms", "requisites"})

    def test_trash_sql_is_update_only_and_owner_scoped(self):
        src = (ROOT / "database.py").read_text(encoding="utf-8")
        for name in ("list_trash", "set_generation_hidden"):
            body = src.split(f"async def {name}", 1)[1].split("    async def ", 1)[0]
            self.assertIn("user_id=:uid", body, name)
            self.assertNotIn("DELETE", body, name)
        self.assertIn("hidden_at IS NOT NULL", src.split("async def list_trash", 1)[1].split("    async def ", 1)[0])
        self.assertIn("ESCAPE", src.split("def _search_clause", 1)[1].split("async def ", 1)[0])


if __name__ == "__main__":
    unittest.main()
