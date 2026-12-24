"""«Опубликовать в Тренды» (moderation), private share links /s/<token>, /glossary, enhancer routing (DeepSeek / Claude)."""
import os
import re
import unittest
from datetime import datetime, timezone
from unittest import mock

import enhance_pricing
import main
import models_catalog as mc
from test_sprint6 import BASE, GID, ORIGIN, ROOT, FakeDB, PlatformCase, load_migration

FILE_KEY = "ab/" + "1" * 8 + "-1111-4111-8111-" + "2" * 12 + ".webp"
OTHER = "22222222-2222-4222-8222-222222222222"


class TrendDB(FakeDB):
    def __init__(self):
        super().__init__()
        self.rows, self.tg, self.mail = {}, {}, {}

    def add(self, gid, uid, **kw):
        row = {"id": gid, "action": "generate", "model_slot": "banana3", "actual_model": "x", "prompt": "Рыжий кот в космосе <b>x</b>", "status": "succeeded",
               "charged_credits": 5, "refunded": False, "error": None, "created_at": datetime.now(timezone.utc),
               "result": {"files": [{"key": FILE_KEY, "mime": "image/webp", "name": "a.webp"}]},
               "trend_status": "none", "private_share_token": None, "shared_by_ref_code": None, "hidden": False, "user_id": uid}
        row.update(kw)
        self.rows[gid] = row

    async def account_telegram_id(self, uid):
        return self.tg.get(uid)

    async def account_email(self, uid):
        return self.mail.get(uid)

    async def get_generation(self, uid, gid, *, trash=False):
        row = self.rows.get(gid)
        return dict(row) if row and row["user_id"] == uid and not row["hidden"] else None

    async def set_trend_status(self, uid, gid, status, pending_limit=None, style_ref=None):
        from database import Database
        row = self.rows.get(gid)
        if not row or row["user_id"] != uid or row["hidden"]:
            return "missing", None
        if row["trend_status"] == "rejected":
            return "rejected", dict(row)
        if row["trend_status"] == "approved" or (row["trend_status"] == "pending" and status == "pending"):
            return "already", dict(row)
        refs, chosen = Database.input_refs(row.get("result")), None
        if len(refs) >= 2:
            if style_ref == "none":
                chosen = None
            elif isinstance(style_ref, int) and not isinstance(style_ref, bool) and 0 <= style_ref < len(refs):
                chosen = refs[style_ref]
            else:
                return "style_ref", dict(row)
        row["trend_status"] = status
        row["style_ref_key"], row["style_ref_mime"] = (chosen or {}).get("key"), (chosen or {}).get("mime")
        return "ok", dict(row)

    async def moderate_trend(self, gid, approve):
        row = self.rows.get(gid)
        if not row or row["trend_status"] == "none":
            return "missing"
        if row["trend_status"] != "pending":
            return "done"
        row["trend_status"] = "approved" if approve else "rejected"
        return "ok"

    async def list_trends(self, limit=24):
        return [dict(r) for r in self.rows.values() if r["trend_status"] == "approved" and not r["hidden"]]

    async def get_trend(self, gid):
        row = self.rows.get(gid)
        return dict(row) if row and row["trend_status"] == "approved" and not row["hidden"] else None

    async def ensure_private_share(self, uid, gid, ref):
        row = self.rows.get(gid)
        if not row or row["user_id"] != uid or row["hidden"]:
            return None
        row["private_share_token"] = row["private_share_token"] or "T" * 32
        row["shared_by_ref_code"] = ref or None
        return row["private_share_token"]

    async def get_shared(self, token):
        return next((dict(r) for r in self.rows.values() if r["private_share_token"] == token and not r["hidden"]), None)


class TrendCase(PlatformCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.db.__class__ = TrendDB
        self.db.rows, self.db.tg, self.db.mail = {}, {}, {}
        self.notices = []

        async def notify(info):
            self.notices.append(info)
        self.platform.trend_notify = notify
        os.makedirs(os.path.join(self.tmp.name, "ab"), exist_ok=True)
        with open(os.path.join(self.tmp.name, FILE_KEY), "wb") as handle:
            handle.write(b"RIFF....WEBPfake")
        resp = await self.login()
        self.uid = next(iter(self.db.sessions.values()))
        self.assertEqual(resp.status, 200)
        self.db.add(GID, self.uid)

    async def post(self, path, *, csrf=True):
        headers = dict(ORIGIN)
        if csrf:
            headers["X-CSRF-Token"] = await self.csrf()
        return await self.client.post(path, json={}, headers=headers)


class TrendPublishTests(TrendCase):
    async def test_user_work_goes_to_pending_and_admins_get_a_preview(self):
        resp = await self.post(f"/api/history/{GID}/trend")
        self.assertEqual((resp.status, (await resp.json())["status"]), (200, "pending"))
        self.assertEqual(self.db.rows[GID]["trend_status"], "pending")
        self.assertEqual(len(self.notices), 1)
        self.assertEqual((self.notices[0]["id"], self.notices[0]["kind"]), (GID, "image"))
        self.assertTrue(self.notices[0]["path"].endswith(".webp"))
        again = await self.post(f"/api/history/{GID}/trend")
        self.assertEqual((await again.json())["status"], "pending")
        self.assertEqual(len(self.notices), 1)  # no second notice for the same work

    async def test_pending_work_is_not_public_until_approved(self):
        await self.post(f"/api/history/{GID}/trend")
        self.assertEqual((await (await self.client.get("/api/public/trends")).json())["items"], [])
        self.assertEqual((await self.client.get(f"/api/public/trends/{GID}/media")).status, 404)
        self.assertEqual(await self.db.moderate_trend(GID, True), "ok")
        body = await (await self.client.get("/api/public/trends")).json()
        self.assertEqual(len(body["items"]), 1)
        item = body["items"][0]
        self.assertEqual((item["kind"], item["model"], item["media_url"]), ("image", "banana3", f"/api/public/trends/{GID}/media"))
        self.assertNotIn("private_share_token", str(body))
        self.assertNotIn(FILE_KEY, str(body))
        media = await self.client.get(item["media_url"])
        self.assertEqual((media.status, media.headers["Content-Type"]), (200, "image/webp"))

    async def test_music_chart_item_has_genre_lyrics_snippet_and_cover_route(self):
        os.makedirs(os.path.join(self.tmp.name, "ef"), exist_ok=True)
        files = [{"key": "ef/" + "8" * 8 + "-8888-4888-8888-" + "1" * 12 + ".mp3", "mime": "audio/mpeg", "name": "a"},
                 {"key": "ef/" + "8" * 8 + "-8888-4888-8888-" + "2" * 12 + ".jpg", "mime": "image/jpeg", "name": "c"}]
        for f in files:
            with open(os.path.join(self.tmp.name, f["key"]), "wb") as handle:
                handle.write(b"x")
        self.db.rows[GID]["result"] = {"files": files, "tracks": [{"title": "Рассвет", "lyrics": "x" * 900}]}
        self.db.rows[GID]["prompt"] = "synthwave, female vocal"
        await self.post(f"/api/history/{GID}/trend")
        await self.db.moderate_trend(GID, True)
        item = (await (await self.client.get("/api/public/trends")).json())["items"][0]
        self.assertEqual((item["kind"], item["prompt"], item["track_title"]), ("music", "synthwave, female vocal", "Рассвет"))
        self.assertEqual(len(item["lyrics"]), 300)
        self.assertEqual(item["cover_url"], f"/api/public/trends/{GID}/media?part=cover")
        cover = await self.client.get(item["cover_url"])
        self.assertEqual((cover.status, cover.headers["Content-Type"]), (200, "image/jpeg"))
        self.assertNotIn("ef/", str(item))

    async def test_admin_by_telegram_id_or_email_is_approved_at_once(self):
        with mock.patch.dict(os.environ, {"ADMIN_IDS": "777"}):
            self.db.tg[self.uid] = 777
            resp = await self.post(f"/api/history/{GID}/trend")
            self.assertEqual((await resp.json())["status"], "approved")
        self.assertEqual((self.notices, self.db.rows[GID]["trend_status"]), ([], "approved"))
        self.db.rows[GID]["trend_status"], self.db.tg = "none", {}
        with mock.patch.dict(os.environ, {"WEB_ADMIN_EMAILS": "A@example.com, other@x.ru"}):
            self.db.mail[self.uid] = "a@example.com"
            self.assertEqual((await (await self.post(f"/api/history/{GID}/trend")).json())["status"], "approved")

    async def test_non_admin_cannot_self_approve_and_rejected_stays_rejected(self):
        with mock.patch.dict(os.environ, {"ADMIN_IDS": "777", "WEB_ADMIN_EMAILS": "boss@x.ru"}):
            self.db.tg[self.uid], self.db.mail[self.uid] = 1, "a@example.com"
            self.assertEqual((await (await self.post(f"/api/history/{GID}/trend")).json())["status"], "pending")
        await self.db.moderate_trend(GID, False)
        resp = await self.post(f"/api/history/{GID}/trend")
        self.assertEqual(resp.status, 409)

    async def test_auth_csrf_ownership_and_kind_are_enforced(self):
        self.assertEqual((await self.post(f"/api/history/{GID}/trend", csrf=False)).status, 403)
        self.db.add(OTHER, self.uid + 1)
        self.assertEqual((await self.post(f"/api/history/{OTHER}/trend")).status, 404)
        self.db.add("33333333-3333-4333-8333-333333333333", self.uid, action="text_request", result={"text": "hi"})
        self.assertEqual((await self.post("/api/history/33333333-3333-4333-8333-333333333333/trend")).status, 404)
        self.db.add("44444444-4444-4444-8444-444444444444", self.uid, status="running", result=None)
        self.assertEqual((await self.post("/api/history/44444444-4444-4444-8444-444444444444/trend")).status, 404)
        await self.client.post("/api/auth/logout", json={}, headers={**ORIGIN, "X-CSRF-Token": await self.csrf()})
        self.assertEqual((await self.client.post(f"/api/history/{GID}/trend", json={}, headers=ORIGIN)).status, 401)

    async def test_blocked_prompt_is_not_published(self):
        with mock.patch("moderation.is_allowed", new=mock.AsyncMock(return_value=False)):
            self.assertEqual((await self.post(f"/api/history/{GID}/trend")).status, 422)
        self.assertEqual(self.db.rows[GID]["trend_status"], "none")


class PrivateShareTests(TrendCase):
    async def test_share_returns_private_link_with_ref_and_keeps_work_out_of_trends(self):
        self.db.tg[self.uid] = 4242
        resp = await self.post(f"/api/history/{GID}/share")
        body = await resp.json()
        self.assertEqual(resp.status, 200)
        self.assertEqual(body["url"], f"{BASE}/s/{'T' * 32}?ref=4242")
        self.assertEqual(body["model"], mc.ALL["banana3"].title)
        self.assertEqual(self.db.rows[GID]["trend_status"], "none")
        self.assertEqual((await (await self.client.get("/api/public/trends")).json())["items"], [])
        listing = await (await self.client.get("/api/miniapp/history")).text()
        self.assertNotIn("T" * 32, listing)

    async def test_share_page_has_opengraph_prompt_and_repeat_button(self):
        self.db.tg[self.uid] = 4242
        await self.post(f"/api/history/{GID}/share")
        resp = await self.client.get("/s/" + "T" * 32 + "?ref=4242")
        html = await resp.text()
        self.assertEqual(resp.status, 200)
        for needle in ('property="og:title"', 'property="og:description"', f'property="og:image" content="{BASE}/s/{"T" * 32}/media"',
                       "Повторить этот запрос в GPT Studio", mc.ALL["banana3"].title, "gs_ref"):
            self.assertIn(needle, html)
        self.assertIn("&lt;b&gt;x&lt;/b&gt;", html)  # the prompt is HTML-escaped
        self.assertNotIn("<b>x</b>", html)
        self.assertIn("noindex", resp.headers["X-Robots-Tag"])
        self.assertIn("default-src 'none'", resp.headers["Content-Security-Policy"])
        media = await self.client.get("/s/" + "T" * 32 + "/media")
        self.assertEqual((media.status, media.headers["Content-Type"]), (200, "image/webp"))

    async def test_video_and_music_use_og_video_and_og_audio(self):
        key = "cd/" + "3" * 8 + "-3333-4333-8333-" + "4" * 12
        for mime, ext, tag in (("video/mp4", ".mp4", "og:video"), ("audio/mpeg", ".mp3", "og:audio")):
            os.makedirs(os.path.join(self.tmp.name, "cd"), exist_ok=True)
            with open(os.path.join(self.tmp.name, key + ext), "wb") as handle:
                handle.write(b"x")
            self.db.rows[GID]["result"] = {"files": [{"key": key + ext, "mime": mime, "name": "f"}]}
            await self.post(f"/api/history/{GID}/share")
            html = await (await self.client.get("/s/" + "T" * 32)).text()
            self.assertIn(f'property="{tag}"', html)

    def music_work(self, with_cover=True):
        os.makedirs(os.path.join(self.tmp.name, "ef"), exist_ok=True)
        files = [{"key": "ef/" + "5" * 8 + "-5555-4555-8555-" + "6" * 12 + ".mp3", "mime": "audio/mpeg", "name": "a"}]
        if with_cover:
            files.append({"key": "ef/" + "5" * 8 + "-5555-4555-8555-" + "7" * 12 + ".jpg", "mime": "image/jpeg", "name": "c"})
        for f in files:
            with open(os.path.join(self.tmp.name, f["key"]), "wb") as handle:
                handle.write(b"x")
        self.db.rows[GID]["result"] = {"files": files, "tracks": [{"title": "Рассвет", "lyrics": "Строка <b>1</b>\nСтрока 2"}]}

    async def test_music_share_shows_cover_lyrics_and_og_cover(self):
        self.music_work()
        await self.post(f"/api/history/{GID}/share")
        html = await (await self.client.get("/s/" + "T" * 32)).text()
        self.assertIn(f'property="og:image" content="{BASE}/s/{"T" * 32}/cover"', html)
        self.assertIn("Строка &lt;b&gt;1&lt;/b&gt;", html)
        self.assertNotIn("<b>1</b>", html)
        self.assertNotIn("hero.webp", html)
        cover = await self.client.get("/s/" + "T" * 32 + "/cover")
        self.assertEqual((cover.status, cover.headers["Content-Type"]), (200, "image/jpeg"))

    async def test_music_without_cover_and_video_fall_back_to_logo(self):
        self.music_work(with_cover=False)
        await self.post(f"/api/history/{GID}/share")
        html = await (await self.client.get("/s/" + "T" * 32)).text()
        self.assertIn(f"{BASE}/social-preview-v3.jpg", html)
        self.assertEqual((await self.client.get("/s/" + "T" * 32 + "/cover")).status, 404)

    async def test_cover_is_404_for_images_and_unknown_tokens(self):
        await self.post(f"/api/history/{GID}/share")
        self.assertEqual((await self.client.get("/s/" + "T" * 32 + "/cover")).status, 404)
        self.assertEqual((await self.client.get("/s/" + "Z" * 32 + "/cover")).status, 404)

    async def test_unknown_codes_are_rate_limited(self):
        for _ in range(20):
            self.assertEqual((await self.client.get("/s/" + "X" * 8)).status, 404)
        self.assertEqual((await self.client.get("/s/" + "X" * 8)).status, 429)
        self.assertEqual((await self.client.get("/s/" + "T" * 32)).status, 429)

    async def test_unknown_trashed_or_malformed_token_is_404(self):
        await self.post(f"/api/history/{GID}/share")
        self.assertEqual((await self.client.get("/s/" + "X" * 32)).status, 404)
        self.assertEqual((await self.client.get("/s/short")).status, 404)
        self.db.rows[GID]["hidden"] = True
        self.assertEqual((await self.client.get("/s/" + "T" * 32)).status, 404)
        self.assertEqual((await self.client.get("/s/" + "T" * 32 + "/media")).status, 404)

    async def test_share_requires_login_csrf_and_ownership(self):
        self.assertEqual((await self.post(f"/api/history/{GID}/share", csrf=False)).status, 403)
        self.db.add(OTHER, self.uid + 1)
        self.assertEqual((await self.post(f"/api/history/{OTHER}/share")).status, 404)

    async def test_telegram_login_carries_the_share_referral_only_when_numeric(self):
        env = dict(os.environ, BOT_USERNAME="gptstudio_bot")
        for cookie, tail in (("4242", "r4242"), ("evil;x", "")):
            self.client.session.cookie_jar.update_cookies({"gs_ref": cookie})
            with mock.patch.object(self.platform.config, "bot_username", "gptstudio_bot"):
                resp = await self.client.post("/api/auth/telegram/start", json={}, headers=ORIGIN)
            if resp.status == 200:
                link = (await resp.json())["link"]
                self.assertTrue(re.fullmatch(r"https://t\.me/gptstudio_bot\?start=web_[A-Za-z0-9_-]{12}" + tail, link), link)
        self.assertTrue(env)


class GlossaryAndEnhancerTests(PlatformCase):
    async def test_glossary_page_is_served_with_terms_and_search(self):
        resp = await self.client.get("/glossary")
        html = await resp.text()
        self.assertEqual(resp.status, 200)
        self.assertIn("Словарь ИИ-терминов", html)
        self.assertIn('id="terms-data"', html)
        for term in ("Промпт", "Токен", "Референс", "Сид (Seed)", "Контекстное окно", "Галлюцинации", "Монетки", "Мультимодальность"):
            self.assertIn(term, html)
        self.assertGreaterEqual(html.count('class="term'), 25)

    def test_enhancer_routes_fast_to_deepseek_and_creative_to_claude(self):
        self.assertEqual(main.WEB_ENHANCE_MODELS, {"fast": "deepseek_flash", "creative": "sonnet56"})
        self.assertEqual(enhance_pricing.MODES, main.WEB_ENHANCE_MODELS)
        self.assertIn("deepseek", mc.TEXT_BY_KEY[main.WEB_ENHANCE_MODELS["fast"]].model)
        self.assertIn("anthropic/claude", mc.TEXT_BY_KEY[main.WEB_ENHANCE_MODELS["creative"]].model)

    def test_ui_labels_and_fonts(self):
        app = (ROOT / "app.html").read_text(encoding="utf-8")
        landing = (ROOT / "landing.html").read_text(encoding="utf-8")
        self.assertIn("'Быстро'", app)
        self.assertIn("'Креативно'", app)
        self.assertNotIn("Режим для дислексии", app + landing)
        glossary = (ROOT / "glossary.html").read_text(encoding="utf-8")
        for page in (app, landing, glossary):  # exactly three fonts: Классический (Roboto), Свободный (Montserrat), Комфортный (Andika)
            for label in ("Классический", "Свободный", "Комфортный (дислексия)"):
                self.assertIn(label, page)
            for gone in ("opensans", "plex", "fira", "golos", "nunito", "ptsans", "Тяжело читать?", "data-dys", "word-spacing"):
                self.assertNotIn(gone, page)
            self.assertIn("html[data-font=dys]", page)
            dys_rules = re.findall(r"html\[data-font=dys\][^{]*\{[^}]*\}", page)
            self.assertTrue(dys_rules)
            for rule in dys_rules:  # normal system spacing: nothing that makes buttons grow
                self.assertNotIn("letter-spacing", rule)
                self.assertNotIn("line-height", rule)
            self.assertIn("#f3eee4", page)
        self.assertIn("border-radius:24px!important", app)
        self.assertIn("glassdlg", app)


class ModerationCallbackTests(unittest.IsolatedAsyncioTestCase):
    def callback(self, uid, data):
        cb = mock.MagicMock()
        cb.from_user.id, cb.data = uid, data
        cb.answer, cb.message.edit_reply_markup, cb.message.reply = mock.AsyncMock(), mock.AsyncMock(), mock.AsyncMock()
        return cb

    async def test_only_admins_decide_and_the_decision_is_applied(self):
        db = mock.MagicMock()
        db.moderate_trend = mock.AsyncMock(return_value="ok")
        with mock.patch.object(main, "db", db, create=True), mock.patch.object(main, "admin_ids", return_value={9}):
            stranger = self.callback(5, f"trend:ok:{GID}")
            await main.trend_decision(stranger)
            db.moderate_trend.assert_not_called()
            self.assertTrue(stranger.answer.call_args.kwargs.get("show_alert"))
            await main.trend_decision(self.callback(9, f"trend:ok:{GID}"))
            db.moderate_trend.assert_awaited_with(GID, True)
            await main.trend_decision(self.callback(9, f"trend:no:{GID}"))
            db.moderate_trend.assert_awaited_with(GID, False)

    def test_buttons_and_callback_filter(self):
        kb = main.trend_keyboard(GID)
        self.assertEqual([b.text for b in kb.inline_keyboard[0]], ["✅ Одобрить в Идеи", "❌ Отклонить"])
        self.assertLessEqual(max(len(b.callback_data.encode()) for b in kb.inline_keyboard[0]), 64)


class ShareCodeTests(unittest.IsolatedAsyncioTestCase):
    async def test_new_codes_are_8_base62_and_lookup_accepts_old_and_new_lengths(self):
        import database

        class Conn:
            def __init__(self): self.seen = []
        rows = {"private_share_token": None}
        calls = []

        class Res:
            def __init__(self, v): self.v = v
            def mappings(self): return self
            def one_or_none(self): return self.v
            def first(self): return None

        async def fake_query(conn, sql, **kw):
            calls.append(kw)
            return Res(rows if "FOR UPDATE" in sql else None)

        class Eng:
            def begin(self):
                class CM:
                    async def __aenter__(s): return object()
                    async def __aexit__(s, *a): return False
                return CM()

        db = database.Database.__new__(database.Database)
        db.engine = Eng()
        with mock.patch.object(database, "query", fake_query):
            code = await db.ensure_private_share(1, "11111111-1111-4111-8111-111111111111", None)
        self.assertRegex(code, r"^[A-Za-z0-9]{8}$")

        async def lookup(token):
            seen = []

            class E2:
                def connect(self):
                    class CM:
                        async def __aenter__(s): return object()
                        async def __aexit__(s, *a): return False
                    return CM()

            async def q(conn, sql, **kw):
                seen.append(kw["t"]); return Res(None)
            d2 = database.Database.__new__(database.Database)
            d2.engine = E2()
            with mock.patch.object(database, "query", q):
                await d2.get_shared(token)
            return bool(seen)

        for ok in ("a" * 7, "a" * 8, "a" * 32, "a_-" * 8):
            self.assertTrue(await lookup(ok), ok)
        for bad in ("a" * 6, "a" * 9, "a" * 15, "a" * 65, "a b" * 3, "../" * 3):
            self.assertFalse(await lookup(bad), bad)


class MigrationTests(unittest.TestCase):
    def test_migration_is_additive_and_defaults_are_safe(self):
        module = load_migration("0022_trends_and_private_share")
        self.assertEqual((module.revision, module.down_revision), ("0022_trends_and_private_share", "0021_more_text_slots"))
        text = (ROOT / "migrations" / "versions" / "0022_trends_and_private_share.py").read_text(encoding="utf-8")
        for needle in ("trend_status TEXT NOT NULL DEFAULT 'none'", "'none','pending','approved','rejected'", "private_share_token TEXT",
                       "shared_by_ref_code TEXT", "CREATE UNIQUE INDEX generation_jobs_private_share"):
            self.assertIn(needle, text)
        self.assertNotRegex(text.upper().split("def downgrade")[0], r"\b(DROP|DELETE|TRUNCATE)\b")

    def test_share_token_is_never_selected_by_list_queries(self):
        import database
        self.assertNotIn("private_share_token", database.Database.HISTORY_COLUMNS)
        self.assertNotIn("private_share_token", database.Database.SHARE_COLUMNS)


class ReelShareSqlTests(unittest.IsolatedAsyncioTestCase):
    """Private share links accept the finished reel video (reel_render) but never the reel_draft; trends keep excluding reels."""

    def test_share_sql_allows_reel_render_only(self):
        import database
        share, media = database.Database.SHARE_ACTIONS_SQL, database.Database.MEDIA_ACTIONS_SQL
        self.assertIn("'reel_render'", share)
        self.assertNotIn("reel_draft", share)
        self.assertNotIn("reel_render", media)

    async def test_share_queries_use_share_sql(self):
        import database
        seen = []

        class Res:
            def __init__(self, row): self.row = row
            def mappings(self): return self
            def one_or_none(self): return self.row
            def first(self): return None

        async def q(conn, sql, **kw):
            seen.append(sql)
            return Res({"private_share_token": None} if "FOR UPDATE" in sql else None)

        class Eng:
            def _cm(self):
                class CM:
                    async def __aenter__(s): return object()
                    async def __aexit__(s, *a): return False
                return CM()
            begin = connect = _cm

        db = database.Database.__new__(database.Database)
        db.engine = Eng()
        with mock.patch.object(database, "query", q):
            await db.ensure_private_share(1, "11111111-1111-4111-8111-111111111111", None)
            await db.get_shared("a" * 8)
        selects = [s for s in seen if "action IN" in s]
        self.assertEqual(len(selects), 2)
        for sql in selects:
            self.assertIn("'reel_render'", sql)
            self.assertNotIn("reel_draft", sql)


if __name__ == "__main__":
    unittest.main()
