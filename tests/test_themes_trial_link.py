"""Colour themes + theme analytics, dynamic Telegram Stars rate (CBR), the free watermarked trial and its anti-abuse rules,
the universal WEB-N referral link and the one-time Telegram-link bonus. In-memory DB + mocks; no network, no paid calls."""
import io
import os
import unittest
from types import SimpleNamespace
from decimal import Decimal
from unittest import mock

from PIL import Image

import cbr_rate
import database
import models_catalog as mc
import pricing
import watermark
from test_admin_trends_refs import AdminTrendCase
from test_sprint6 import ORIGIN, PlatformCase
from test_sprint6_jobs import JobCase, JobDB, PNG, TelegramLinkTests

ADMIN = {"ADMIN_IDS": "777"}


class StarRateTests(unittest.TestCase):
    def test_rate_follows_the_cbr_usd_rate(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(pricing.star_rub_rate(Decimal("100")), Decimal("1.300"))
            self.assertEqual(pricing.star_rub_rate("85"), Decimal("0.013") * 85)

    def test_env_override_only_when_explicitly_set(self):
        with mock.patch.dict(os.environ, {"STAR_RUB_RATE": "1.5"}, clear=True):
            self.assertEqual(pricing.star_rub_rate(Decimal("100")), Decimal("1.5"))
        for bad in ("", "  ", "abc", "0", "-2"):
            with mock.patch.dict(os.environ, {"STAR_RUB_RATE": bad}, clear=True):
                self.assertEqual(pricing.star_rub_rate(Decimal("100")), Decimal("1.300"), bad)

    def test_last_known_rate_never_raises(self):
        with mock.patch.dict(cbr_rate._memory, {"last": None}):
            self.assertEqual(cbr_rate.last_known(), cbr_rate.FALLBACK_RATE)
        with mock.patch.dict(cbr_rate._memory, {"last": Decimal("91.5")}):
            self.assertEqual(cbr_rate.last_known(), Decimal("91.5"))

    def test_constants_of_the_migration_and_bonus(self):
        self.assertEqual(database.TELEGRAM_LINK_BONUS, database.WELCOME_BONUS)  # reuses the existing welcome-bonus sum, no new amount
        self.assertEqual(database.THEMES, ("default", "burgundy", "emerald", "sapphire", "ruby", "orchid", "indigo", "platinum", "titanium", "crimson", "aqua", "amethyst"))
        self.assertEqual(database.THEME_ALIASES, {"luxury": "burgundy"})


class WatermarkTests(unittest.TestCase):
    def test_trial_copy_has_repeated_diagonal_marks(self):
        src = Image.new("RGB", (800, 600), (40, 80, 160))
        buf = io.BytesIO()
        src.save(buf, "PNG")
        out, mime = watermark.apply(buf.getvalue(), "image/png")
        self.assertEqual(mime, "image/png")
        img = Image.open(io.BytesIO(out)).convert("RGB")
        self.assertEqual(img.size, (800, 600))
        from PIL import ImageChops
        diff = ImageChops.difference(img, src)
        for x in (0, 400):
            for y in (0, 300):
                self.assertIsNotNone(diff.crop((x, y, x + 400, y + 300)).getbbox())
        self.assertIsNotNone(diff.crop((330, 240, 470, 360)).getbbox())
        self.assertGreater(diff.convert('L').histogram()[0], 800 * 600 * 0.7)
        self.assertEqual(Image.open(io.BytesIO(buf.getvalue())).getpixel((400, 300)), (40, 80, 160))
        self.assertNotEqual(out, buf.getvalue())

    def test_jpeg_webp_and_non_images(self):
        for fmt, mime in (("JPEG", "image/jpeg"), ("WEBP", "image/webp")):
            buf = io.BytesIO()
            Image.new("RGB", (120, 90), (1, 2, 3)).save(buf, fmt)
            self.assertEqual(watermark.apply(buf.getvalue(), mime)[1], mime)
        with self.assertRaises(ValueError):
            watermark.apply(b"x", "video/mp4")


class AceStepAndCsvTests(AdminTrendCase):
    def test_ace_step_is_back_next_to_the_others(self):
        import models_catalog as mc
        import music_provider
        ace = mc.ALL["ace_step"]
        self.assertEqual((ace.model, ace.provider, ace.kind), ("fal-ai/ace-step", "fal", "music"))
        self.assertEqual([k for k in ("suno", "ace_step", "minimax_music") if k in mc.ALL], ["suno", "ace_step", "minimax_music"])
        _, custom, body = music_provider.music_request_body("ace_step", "pop", "la la")
        self.assertEqual((custom, body), (True, {"tags": "pop", "lyrics": "la la", "duration": 60}))
        _, custom, body = music_provider.music_request_body("ace_step", "lo-fi", "")
        self.assertEqual((custom, body["lyrics"], "instrumental" in body["tags"]), (False, "[instrumental]", True))
        with self.assertRaises(Exception):
            music_provider.music_request_body("ace_step", "x" * 501)
        with mock.patch.dict(os.environ, {"FAL_KEY": "k"}, clear=True):  # one FAL_KEY enables ACE-Step and MiniMax, Suno needs its own key
            self.assertTrue(music_provider.model_enabled("ace_step") and music_provider.model_enabled("minimax_music"))
            self.assertFalse(music_provider.model_enabled("suno"))

    async def test_finance_csv_is_admin_only_bom_and_safe(self):
        import datetime as dt

        async def rows(a, b):
            return [(dt.date.today(), "fal-ai/ace-step", 0.5, 40), (dt.date.today(), "=cmd|x", 0.1, 1)]
        self.db.finance_rows = rows
        with mock.patch.dict(os.environ, ADMIN), mock.patch("web_admin.get_usd_rub", mock.AsyncMock(return_value=Decimal("100"))):
            self.db.tg[self.uid] = 5
            self.assertEqual((await self.client.get("/api/admin/finance-report.csv")).status, 404)
            self.db.tg[self.uid] = 777
            r = await self.client.get("/api/admin/finance-report.csv")
            raw = await r.read()
            self.assertEqual((r.status, r.headers["Content-Type"]), (200, "text/csv; charset=utf-8"))
            self.assertTrue(raw.startswith(b"\xef\xbb\xbf"))
            text = raw.decode("utf-8-sig")
            self.assertIn("Выручка, ₽", text)
            self.assertIn("ACE-Step;fal.ai;40;0.5000;50.00", text)
            self.assertNotIn(";=cmd", text)                                  # spreadsheet formula injection is neutralised
            self.assertEqual((await self.client.get("/api/admin/finance-report.csv?from=2026-12-10&to=2026-01-01")).status, 400)
            self.assertEqual((await self.client.get("/api/admin/finance-report.csv?from=bad")).status, 400)


class ThemeCase(AdminTrendCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        db = self.db
        db.theme_views, db.theme_switches, db.theme_active, db.settings = set(), [], [], {}
        theme_stats = [{"day": __import__("datetime").date(2026, 12, 15), "theme": "indigo", "views": 10, "switches": 2, "registrations": 3,
                        "paid_users": 1, "revenue_rub": Decimal("499.50")},
                       {"day": __import__("datetime").date(2026, 12, 16), "theme": "default", "views": 40, "switches": 0, "registrations": 4,
                        "paid_users": 0, "revenue_rub": Decimal("0")}]

        async def theme_event(vhash, theme, event):
            if theme not in database.THEMES or event not in ("view", "switch"):
                return False
            if event == "view":
                db.theme_views.add((vhash, theme))
            else:
                db.theme_switches.append((vhash, theme))
            return True

        async def theme_user_active(uid, theme):
            db.theme_active.append((uid, theme))
            return True

        async def get_settings(*keys):
            return {k: v for k, v in db.settings.items() if k in keys}

        async def set_setting(key, value):
            db.settings[key] = str(value)

        async def stats(days=30):
            return theme_stats
        db.theme_event, db.theme_user_active, db.get_settings, db.set_setting, db.theme_stats = theme_event, theme_user_active, get_settings, set_setting, stats

    def body(self, **over):
        return {"visitor_id": "visitor-123456", "theme": "indigo", "event": "view", **over}


class TopupExamplesTests(unittest.TestCase):
    def test_chat_example_is_a_current_flagship_not_deepseek(self):
        import web_platform
        keys = [k for k, _ in web_platform.WebPlatform.TOPUP_EXAMPLE_SLOTS]
        labels = " ".join(label for _, label in web_platform.WebPlatform.TOPUP_EXAMPLE_SLOTS)
        self.assertIn("sonnet56", keys)
        self.assertNotIn("DeepSeek", labels)
        self.assertTrue(all(k in mc.ALL for k in keys))   # every example is a real catalog slot priced by the live quote()


class ThemeEventTests(ThemeCase):
    async def test_view_and_switch_are_stored_anonymously(self):
        for event in ("view", "switch"):
            r = await self.client.post("/api/web/theme-event", json=self.body(event=event), headers=ORIGIN)
            self.assertEqual(r.status, 200, event)
        self.assertEqual(len(self.db.theme_views), 1)
        self.assertEqual(len(self.db.theme_switches), 1)
        stored = next(iter(self.db.theme_views))[0]
        self.assertNotIn("visitor-123456", stored)             # only a hash of the visitor id reaches storage
        self.assertEqual(len(stored), 32)

    async def test_active_event_attributes_the_signed_in_account(self):
        r = await self.client.post("/api/web/theme-event", json=self.body(event="active", theme="burgundy"), headers=ORIGIN)
        self.assertEqual(r.status, 200)
        self.assertEqual(self.db.theme_active, [(self.uid, "burgundy")])
        self.client.session.cookie_jar.clear()                  # anonymous 'active' is accepted but attributes nobody
        await self.client.post("/api/web/theme-event", json=self.body(event="active"), headers=ORIGIN)
        self.assertEqual(len(self.db.theme_active), 1)

    async def test_staff_account_does_not_skew_the_experiment(self):
        with mock.patch.dict(os.environ, ADMIN):
            self.db.tg[self.uid] = 777                          # an ADMIN_IDS account
            r = await self.client.post("/api/web/theme-event", json=self.body(event="active", theme="burgundy"), headers=ORIGIN)
            self.assertEqual(r.status, 200)
        self.assertEqual(self.db.theme_active, [])

    async def test_config_serves_the_split_arms(self):
        cfg = await (await self.client.get("/api/public/theme-config")).json()
        self.assertEqual(cfg["arms"], self.platform.wave_arms())
        self.assertEqual(len(cfg["arms"]), 4)
        from datetime import datetime, timedelta, timezone
        seen = set()
        for w in range(1, 53, 1):
            wave = self.platform.wave_arms(datetime(2026, 1, 1, tzinfo=timezone.utc) + timedelta(weeks=w))
            self.assertEqual((wave[0], len(set(wave))), ("platinum", 4))
            seen.update(wave)
        from database import THEMES
        self.assertEqual(seen, set(THEMES) - {"default"})   # over a year every theme gets a wave
        self.db.settings["theme_split_arms"] = "aqua, bogus, aqua, ruby"       # unknown names and repeats are dropped
        self.assertEqual((await (await self.client.get("/api/public/theme-config")).json())["arms"], ["aqua", "ruby"])
        self.db.settings["theme_split_arms"] = "aqua"                          # fewer than two arms is no experiment: back to the default set
        self.assertEqual(len((await (await self.client.get("/api/public/theme-config")).json())["arms"]), 4)

    async def test_bad_input_is_rejected(self):
        for bad in (self.body(theme="neon"), self.body(event="purchase"), self.body(visitor_id="x"), self.body(visitor_id="a b c d e f g h"),
                    self.body(visitor_id="é" * 12), {"theme": "indigo", "event": "view"}):
            r = await self.client.post("/api/web/theme-event", json=bad, headers=ORIGIN)
            self.assertEqual(r.status, 400, bad)
        self.assertEqual((await self.client.post("/api/web/theme-event", json=self.body(), headers={"Origin": "https://evil.example"})).status, 400)
        big = self.body(visitor_id="v" * 64, extra="z" * 600)
        self.assertEqual((await self.client.post("/api/web/theme-event", json=big, headers=ORIGIN)).status, 400)
        self.assertEqual((self.db.theme_views, self.db.theme_switches), (set(), []))

    async def test_events_per_visitor_are_rate_limited(self):
        codes = [(await self.client.post("/api/web/theme-event", json=self.body(event="switch"), headers=ORIGIN)).status for _ in range(45)]
        self.assertEqual(codes.count(200), self.platform.THEME_EVENTS_PER_HOUR)
        self.assertEqual(codes[-1], 429)

    async def test_config_default_is_on_and_toggle_is_admin_only(self):
        self.assertEqual((await (await self.client.get("/api/public/theme-config")).json())["auto_split"], True)
        with mock.patch.dict(os.environ, ADMIN):
            self.db.tg[self.uid] = 5
            h = await self.hdr_csrf()
            self.assertEqual((await self.client.post("/api/admin/theme-split", json={"enabled": True}, headers=h)).status, 404)
            self.assertEqual((await self.client.get("/api/admin/theme-stats")).status, 404)
            self.db.tg[self.uid] = 777
            self.assertEqual((await self.client.post("/api/admin/theme-split", json={"enabled": "yes"}, headers=h)).status, 400)
            r = await self.client.post("/api/admin/theme-split", json={"enabled": True}, headers=h)
            self.assertEqual((r.status, (await r.json())["auto_split"]), (200, True))
        self.assertTrue((await (await self.client.get("/api/public/theme-config")).json())["auto_split"])

    async def test_retired_luxury_theme_maps_to_burgundy(self):
        r = await self.client.post("/api/web/theme-event", json=self.body(event="switch", theme="luxury"), headers=ORIGIN)
        self.assertEqual(r.status, 200)
        self.assertEqual([t for _, t in self.db.theme_switches], ["burgundy"])
        for new in ("titanium", "crimson", "aqua", "amethyst"):
            self.assertIn(new, database.THEMES)

    async def test_background_glow_setting_is_admin_only_and_validated(self):
        self.assertEqual((await (await self.client.get("/api/public/theme-config")).json())["glow"], "ribbons")  # default: glowing 3D ribbons
        with mock.patch.dict(os.environ, ADMIN):
            self.db.tg[self.uid] = 5
            h = await self.hdr_csrf()
            self.assertEqual((await self.client.post("/api/admin/bg-glow", json={"glow": "classic"}, headers=h)).status, 404)
            self.db.tg[self.uid] = 777
            self.assertEqual((await self.client.post("/api/admin/bg-glow", json={"glow": "neon"}, headers=h)).status, 400)
            r = await self.client.post("/api/admin/bg-glow", json={"glow": "classic"}, headers=h)
            self.assertEqual((r.status, (await r.json())["glow"]), (200, "classic"))
            self.assertEqual((await (await self.client.get("/api/admin/theme-stats")).json())["glow"], "classic")
        self.assertEqual((await (await self.client.get("/api/public/theme-config")).json())["glow"], "classic")

    async def test_toggle_works_with_string_body_without_json_content_type(self):
        """Regression: the admin script sent JSON.stringify(...) without Content-Type and got «Некорректное значение»."""
        with mock.patch.dict(os.environ, ADMIN):
            self.db.tg[self.uid] = 777
            h = await self.hdr_csrf()
            r = await self.client.post("/api/admin/theme-split", data='{"enabled": true}', headers={**h, "Content-Type": "text/plain"})
            self.assertEqual((r.status, (await r.json())["auto_split"]), (200, True))
            r = await self.client.post("/api/admin/theme-split", data='{"enabled": 1}', headers={**h, "Content-Type": "text/plain"})
            self.assertEqual(r.status, 400)
        self.assertEqual(len(database.THEMES), 12)
        js = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "admin_panel.js"), encoding="utf-8").read()
        self.assertIn("между 4 группами", js)
        self.assertNotIn("33% / 33% / 33%", js)
        self.assertIn("h['Content-Type']='application/json'", js)

    async def test_admin_stats_totals_and_conversions(self):
        with mock.patch.dict(os.environ, ADMIN):
            self.db.tg[self.uid] = 777
            d = await (await self.client.get("/api/admin/theme-stats?days=30")).json()
        self.assertEqual(set(d["totals"]), set(database.THEMES))
        ind = d["totals"]["indigo"]
        self.assertEqual((ind["views"], ind["registrations"], ind["paid_users"], ind["revenue_rub"]), (10, 3, 1, 499.5))
        self.assertEqual((ind["reg_rate"], ind["pay_rate"]), (0.3, 0.3333))
        self.assertEqual(d["totals"]["burgundy"]["reg_rate"], 0.0)  # no division by zero
        self.assertEqual(len(d["days"]), 2)


class ReferralLinkTests(PlatformCase):
    async def test_web_n_cookie_becomes_the_referrer_of_a_new_account(self):
        base = 5000000000000000
        self.client.session.cookie_jar.update_cookies({"gs_ref": "WEB-7"})
        await self.login("new@example.com")
        self.assertEqual(self.db.referrers[max(self.db.referrers)], base + 7)

    async def test_telegram_id_cookie_still_works_and_garbage_is_ignored(self):
        self.client.session.cookie_jar.update_cookies({"gs_ref": "12345"})
        await self.login("a@example.com")
        self.assertEqual(self.db.referrers[max(self.db.referrers)], 12345)
        self.client.session.cookie_jar.clear()
        for junk in ("WEB-", "WEB-x", "web-1; drop", "-5", "1" * 30):
            self.client.session.cookie_jar.update_cookies({"gs_ref": junk})
            await self.login(f"{abs(hash(junk))}@example.com")
            self.assertIsNone(self.db.referrers[max(self.db.referrers)], junk)

    async def test_me_exposes_the_universal_link_and_bonus(self):
        await self.login()
        me = await (await self.client.get("/api/auth/me")).json()
        self.assertEqual(me["user"]["ref_link"], f"https://gptstudioai.ru/?ref=WEB-{max(self.db.referrers) - 5000000000000000}")
        self.assertEqual(me["bonus"]["tg_link"], database.TELEGRAM_LINK_BONUS)
        self.assertIn("links", me)
        self.assertEqual(me["user"]["trial"]["available"], False)  # a DB without the trial tables never breaks /me
        self.client.session.cookie_jar.clear()
        guest = await (await self.client.get("/api/auth/me")).json()
        self.assertEqual((guest["user"], guest["bonus"]["tg_link"]), (None, database.TELEGRAM_LINK_BONUS))


class LinkBonusTests(TelegramLinkTests):
    """The Telegram-link bonus (the welcome-bonus sum) is paid by the platform only for a fresh 'linked' result, once per telegram id."""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.paid = []
        self.once = set()

        async def grant_link_bonus(uid, tid):
            if tid in self.once:
                return 0
            self.once.add(tid)
            self.paid.append((uid, tid))
            return database.TELEGRAM_LINK_BONUS
        self.db.grant_link_bonus = grant_link_bonus

    async def link(self, tid):
        code = await self.start("/api/auth/link/telegram/start")
        await self.confirm(code, tid)
        return await self.verify("/api/auth/link/telegram/verify")

    async def test_bonus_is_paid_once_on_a_fresh_link_and_reported(self):
        r = await self.link(555)
        d = await r.json()
        self.assertEqual((d["state"], d["bonus"]), ("linked", database.TELEGRAM_LINK_BONUS))
        self.assertEqual(self.paid, [(next(iter(self.db.sessions.values())), 555)])

    async def test_no_bonus_for_conflict_or_merge_or_repeat(self):
        self.db.wallet["paid"] = 5
        r = await self.link(777)                                  # a telegram that already owns a wallet; this account has data -> conflict
        self.assertEqual(r.status, 409)
        self.assertEqual(self.paid, [])
        self.csrf_value = await self.csrf()
        self.db.wallet["paid"] = 0
        merged = await (await self.link(777)).json()              # empty web account merges into the telegram wallet: no new bonus
        self.assertEqual((merged["state"], merged["bonus"]), ("merged", 0))
        self.assertEqual(self.paid, [])

    async def test_relink_of_the_same_telegram_never_pays_twice(self):
        await self.link(555)
        self.db.tg_accounts.pop(555)                              # unlinked somewhere else, then linked again by another account
        self.db.sessions.clear()
        await self.login("second@example.com")
        self.csrf_value = await self.csrf()
        d = await (await self.link(555)).json()
        self.assertEqual((d["state"], d["bonus"]), ("linked", 0))
        self.assertEqual(len(self.paid), 1)

    async def test_a_failing_bonus_never_breaks_the_link(self):
        async def boom(uid, tid):
            raise RuntimeError("db down")
        self.db.grant_link_bonus = boom
        d = await (await self.link(556)).json()
        self.assertEqual((d["ok"], d["state"], d["bonus"]), (True, "linked", 0))


class TrialDB(JobDB):
    """JobDB + the trial rules of Database (one per real identity and per user, per-IP cap, release on failure)."""

    def __init__(self):
        super().__init__()
        self.trials, self.music_trials, self.identities, self.paid = {}, {}, {}, set()

    async def balances(self, uid):
        return {"paid_credits": self.wallet["paid"], "bonus_credits": 0, "balance": self.wallet["paid"]}

    async def trial_identity(self, uid):
        return self.identities.get(uid)

    async def has_paid(self, uid):
        return uid in self.paid

    async def claim_trial(self, uid, key, ip_hash, kind="image"):
        book = self.music_trials if kind == "music" else self.trials
        live = [t for t in book.values() if t["status"] in ("claimed", "used")]
        if any(t["user_id"] == uid or t["key"] == key for t in live):
            return "used"
        if ip_hash and sum(t["ip"] == ip_hash for t in live) >= database.TRIAL_IP_LIMIT:
            return "ip"
        book[uid] = {"user_id": uid, "key": key, "ip": ip_hash, "status": "claimed", "job": None}
        return "ok"

    async def release_trial(self, uid, kind="image"):
        book = self.music_trials if kind == "music" else self.trials
        if uid in book and book[uid]["job"] is None:
            book[uid]["status"] = "released"

    async def create_job(self, uid, job, amount, label, *, paid_only, budget=None, trial=False):
        if not trial:
            return await super().create_job(uid, job, amount, label, paid_only=paid_only, budget=budget)
        row = {**job, "user_id": uid, "status": "queued", "reservation_ledger_id": None, "reserved_paid": 0, "reserved_bonus": 0,
               "charged_credits": None, "refunded": False, "result": None, "error": None, "progress": [], "provider_task_id": None,
               "created_at": __import__("datetime").datetime.now(__import__("datetime").timezone.utc), "id": __import__("uuid").UUID(job["id"])}
        self.by_id[job["id"]] = row
        self.jobs.append(row)
        (self.music_trials if trial == "music" else self.trials)[uid]["job"] = job["id"]
        return "created", row

    async def finalize_job_success(self, job, final, label, *, paid_only):
        if job.get("reservation_ledger_id") is None and (job.get("params") or {}).get("trial"):
            row = self.by_id[str(job["id"])]
            row["status"], row["charged_credits"] = "succeeded", 0
            (self.music_trials if job["params"].get("trial_kind") == "music" else self.trials)[job["user_id"]]["status"] = "used"
            return 0
        return await super().finalize_job_success(job, final, label, paid_only=paid_only)

    async def finalize_job_failure(self, job, error, label):
        if job.get("reservation_ledger_id") is None and (job.get("params") or {}).get("trial"):
            self.by_id[str(job["id"])].update(status="failed", refunded=True, error=error)
            (self.music_trials if job["params"].get("trial_kind") == "music" else self.trials)[job["user_id"]]["status"] = "released"
            return True
        return await super().finalize_job_failure(job, error, label)

    async def watermark_job(self, uid):
        t = self.trials.get(uid)
        return t["job"] if t and t["job"] and t["status"] in ("claimed", "used") and uid not in self.paid else None


class TrialCase(JobCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        old = self.db
        self.db = self.platform.db = self.jobs.db = TrialDB()
        self.db.__dict__.update({k: v for k, v in old.__dict__.items() if k not in ("trials", "music_trials", "identities", "paid")})
        self.db.wallet = {"paid": 0, "bonus": 0}
        await self.login("t@example.com")
        self.csrf_value = await self.csrf()
        self.uid = list(self.db.sessions.values())[-1]
        self.db.identities[self.uid] = "google:g-1"
        self.backend.data = PNG

    async def trial_post(self, **over):
        return await self.post(self.form(model="flux", **over), headers={"X-Real-IP": "203.0.113.5"})


class TrialTests(TrialCase):
    async def test_real_account_gets_one_free_image_with_no_coins_charged(self):
        r = await self.trial_post()
        self.assertEqual(r.status, 202)
        gid = (await r.json())["generation_id"]
        await self.settle()
        row = (await (await self.client.get(f"/api/miniapp/history/{gid}")).json())["item"]
        self.assertEqual((row["status"], row["credits"], row["watermarked"]), ("succeeded", 0, True))
        self.assertEqual((self.db.wallet["paid"], self.db.ledger), (0, []))  # nothing is credited, reserved or charged
        self.assertEqual(self.db.trials[self.uid]["status"], "used")

    async def test_second_trial_and_second_account_with_the_same_identity_are_refused(self):
        self.assertEqual((await self.trial_post()).status, 202)
        await self.settle()
        again = await self.trial_post()
        self.assertEqual(again.status, 402)                              # the normal "not enough coins" answer
        self.assertEqual(self.backend.calls, 1)
        self.db.trials.clear()                                           # another account of the same Google identity (should be impossible) ...
        self.db.trials[999] = {"user_id": 999, "key": "google:g-1", "ip": "x", "status": "used", "job": "j"}
        self.assertEqual((await self.trial_post(request_id="req-other-1")).status, 402)

    async def test_email_only_account_never_gets_the_trial(self):
        self.db.identities.pop(self.uid)
        self.assertEqual((await self.trial_post()).status, 402)
        self.assertEqual((self.backend.calls, self.db.trials), (0, {}))

    async def test_ip_limit_blocks_mass_accounts(self):
        for n in range(database.TRIAL_IP_LIMIT):
            self.db.trials[1000 + n] = {"user_id": 1000 + n, "key": f"yandex:{n}", "ip": None, "status": "used", "job": "j"}
        ip_hash = __import__("hashlib").sha256(b"trial:203.0.113.5").hexdigest()[:40]
        for t in self.db.trials.values():
            t["ip"] = ip_hash
        r = await self.trial_post()
        self.assertEqual(r.status, 429)
        self.assertEqual(self.backend.calls, 0)

    async def test_paid_account_gets_no_free_trial_and_pays_normally(self):
        self.db.paid.add(self.uid)
        self.assertEqual((await self.trial_post()).status, 402)
        self.db.wallet["paid"] = 20
        r = await self.trial_post(request_id="req-paid-0001")
        self.assertEqual(r.status, 202)
        await self.settle()
        self.assertEqual(self.db.wallet["paid"], 13)                      # charged the usual 7

    async def test_trial_is_limited_to_the_light_image_model_without_photos(self):
        for model in ("banana_pro", "veo"):
            r = await self.post(self.form(model=model), headers={"X-Real-IP": "203.0.113.5"})
            self.assertIn(r.status, (402, 409, 503), model)
        self.assertEqual((self.backend.calls, self.db.trials), (0, {}))

    async def test_failed_trial_is_released_and_can_be_retried(self):
        self.backend.error = __import__("ai_provider").AIError("provider down")
        gid = (await (await self.trial_post()).json())["generation_id"]
        await self.settle()
        self.assertEqual(self.db.by_id[gid]["status"], "failed")
        self.assertEqual(self.db.trials[self.uid]["status"], "released")
        self.backend.error = None
        self.assertEqual((await self.trial_post(request_id="req-retry-001")).status, 202)

    async def test_unmarkable_file_is_never_served_clean(self):
        gid = (await (await self.trial_post()).json())["generation_id"]
        await self.settle()                                               # the fake provider's PNG is truncated: the mark cannot be drawn
        dl = await self.client.get(f"/api/miniapp/history/{gid}/download?i=0&preview=1")
        self.assertEqual(dl.status, 404)

    async def test_download_is_watermarked_until_the_account_pays(self):
        buf = io.BytesIO()
        Image.new("RGB", (640, 480), (200, 30, 30)).save(buf, "PNG")
        PNG = self.backend.data = buf.getvalue()
        gid = (await (await self.trial_post()).json())["generation_id"]
        await self.settle()
        dl = await self.client.get(f"/api/miniapp/history/{gid}/download?i=0&preview=1")
        marked = await dl.read()
        self.assertEqual((dl.status, dl.headers["Content-Type"]), (200, "image/png"))
        self.assertNotEqual(marked, PNG)                                  # a watermarked copy ...
        self.assertEqual(Image.open(io.BytesIO(marked)).size, (640, 480))
        stored = self.storage.read(self.db.by_id[gid]["result"]["files"][0]["key"])
        self.assertEqual(stored, PNG)                                     # ... while the original on the server is untouched
        self.db.paid.add(self.uid)
        clean = await self.client.get(f"/api/miniapp/history/{gid}/download?i=0&preview=1")
        self.assertEqual(await clean.read(), PNG)
        item = (await (await self.client.get(f"/api/miniapp/history/{gid}")).json())["item"]
        self.assertFalse(item["watermarked"])


if __name__ == "__main__":
    unittest.main()


class MusicTrialTests(TrialCase):
    """One free Suno generation per real identity: its own slot, independent of the free photo, never for payers or e-mail-only accounts."""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        os.environ["KIE_API_KEY"] = "test-key"
        self.addCleanup(os.environ.pop, "KIE_API_KEY", None)

        async def music(prompt, lyrics, duration, on_request=None, resume=None, **kw):
            self.backend.calls += 1
            if self.backend.error:
                raise self.backend.error
            return SimpleNamespace(data=b"ID3\x04\x00\x00\x00\x00\x00\x00" + b"\x00" * 64, filename="t.mp3", api_usd=None,
                                   title="", lyrics="", cover=None, cover_mime="image/jpeg", extra=())
        self.backend.music = music

    async def music_post(self, **over):
        return await self.post(self.form(model="suno", **over), headers={"X-Real-IP": "203.0.113.5"})

    async def test_free_song_charges_nothing_and_keeps_the_photo_trial(self):
        r = await self.music_post()
        self.assertEqual(r.status, 202)
        await self.settle()
        self.assertEqual((self.db.wallet["paid"], self.db.ledger), (0, []))
        self.assertEqual(self.db.music_trials[self.uid]["status"], "used")
        self.assertEqual(self.db.trials, {})                              # the photo trial is untouched
        self.assertEqual((await self.trial_post(request_id="req-photo-after")).status, 202)

    async def test_second_free_song_is_refused(self):
        self.assertEqual((await self.music_post()).status, 202)
        await self.settle()
        self.assertEqual((await self.music_post(request_id="req-song-again")).status, 402)
        self.assertEqual(self.backend.calls, 1)

    async def test_photo_trial_does_not_use_up_the_song(self):
        self.assertEqual((await self.trial_post()).status, 202)
        await self.settle()
        self.assertEqual((await self.music_post(request_id="req-song-after")).status, 202)

    async def test_email_only_and_paid_accounts_get_no_free_song(self):
        self.db.identities.pop(self.uid)
        self.assertEqual((await self.music_post()).status, 402)
        self.db.identities[self.uid] = "google:g-1"
        self.db.paid.add(self.uid)
        self.assertEqual((await self.music_post(request_id="req-paid-song")).status, 402)
        self.assertEqual((self.backend.calls, self.db.music_trials), (0, {}))

    async def test_ip_cap_blocks_mass_accounts_for_songs(self):
        ip_hash = __import__("hashlib").sha256(b"trial:203.0.113.5").hexdigest()[:40]
        for n in range(database.TRIAL_IP_LIMIT):
            self.db.music_trials[1000 + n] = {"user_id": 1000 + n, "key": f"yandex:{n}", "ip": ip_hash, "status": "used", "job": "j"}
        self.assertEqual((await self.music_post()).status, 429)
        self.assertEqual(self.backend.calls, 0)

    async def test_failed_free_song_is_released_and_can_be_retried(self):
        self.backend.error = __import__("ai_provider").AIError("provider down")
        gid = (await (await self.music_post()).json())["generation_id"]
        await self.settle()
        self.assertEqual(self.db.by_id[gid]["status"], "failed")
        self.assertEqual(self.db.music_trials[self.uid]["status"], "released")
        self.backend.error = None
        self.assertEqual((await self.music_post(request_id="req-song-retry")).status, 202)

    async def test_other_music_models_are_never_free(self):
        for model in ("ace_step", "minimax_music"):
            self.assertIn((await self.post(self.form(model=model), headers={"X-Real-IP": "203.0.113.5"})).status, (402, 409, 503), model)
        self.assertEqual((self.backend.calls, self.db.music_trials), (0, {}))
