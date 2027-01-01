"""Notification centre endpoints (history, mark-read, promo consent, staff broadcast), template category change, the eight colour themes
shared by landing.html / app.html / themes.css, the chat's readable provider reasons. In-memory DB; no network, no paid calls."""
import asyncio
import os
import re
import unittest
from unittest import mock

import database
import web_jobs
from ai_provider import AIError
from test_admin_trends_refs import AdminTrendCase
from test_sprint6 import ORIGIN

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NEW_THEMES = ("emerald", "sapphire", "ruby", "orchid", "indigo", "platinum", "titanium", "crimson", "aqua", "amethyst")
ADMIN = {"ADMIN_IDS": "777"}


def read(name):
    with open(os.path.join(ROOT, name), encoding="utf-8") as handle:
        return handle.read()


class NotifyCase(AdminTrendCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        db = self.db
        db.notes, db.consent, db.nid_note, db.prompt_cats, db.broadcasts = [], {}, 0, {1: "chat", 2: "image"}, []

        async def add(uid, kind, title, body="", link="", ref=None):
            db.nid_note += 1
            db.notes.append({"id": db.nid_note, "user_id": uid, "kind": kind, "title": title, "body": body, "link": link, "ref": ref,
                             "created_at": "2026-12-16T10:00:00+00:00", "read": False})
            return True

        async def listing(uid):
            rows = [dict(n) for n in reversed(db.notes) if n["user_id"] == uid]
            return rows, sum(1 for r in rows if not r["read"]), db.consent.get(uid, False)

        async def mark(uid, ids=None):
            for n in db.notes:
                if n["user_id"] == uid and (ids is None or n["id"] in ids):
                    n["read"] = True
            return 1

        async def consent(uid, enabled):
            db.consent[uid] = bool(enabled)

        async def broadcast(title, body="", link=""):
            db.broadcasts.append((title, body, link))
            return sum(1 for v in db.consent.values() if v)

        async def set_cat(uid, pid, category):
            if pid not in db.prompt_cats or uid != self.uid:
                return False
            db.prompt_cats[pid] = category
            return True
        db.add_notification, db.list_notifications, db.mark_notifications_read = add, listing, mark
        db.set_promo_consent, db.broadcast_promo, db.set_saved_prompt_category = consent, broadcast, set_cat


class NotificationEndpointTests(NotifyCase):
    async def test_guest_gets_401_and_user_sees_only_own_history(self):
        await self.db.add_notification(self.uid, "generation_done", "Генерация завершена", "Фото", "#library", ref="job-1")
        await self.db.add_notification(self.uid + 1, "bonus", "чужое")
        d = await (await self.client.get("/api/web/notifications")).json()
        self.assertEqual((d["ok"], d["unread"], d["promos"], [i["title"] for i in d["items"]]), (True, 1, False, ["Генерация завершена"]))
        self.assertEqual(set(d["items"][0]), {"id", "kind", "title", "body", "link", "ref", "at", "read"})
        self.client.session.cookie_jar.clear()
        self.assertEqual((await self.client.get("/api/web/notifications")).status, 401)

    async def test_mark_read_needs_csrf_and_valid_ids(self):
        await self.db.add_notification(self.uid, "bonus", "Начислено 50")
        self.assertEqual((await self.client.post("/api/web/notifications/read", json={}, headers=ORIGIN)).status, 403)
        h = await self.hdr_csrf()
        for bad in ({"ids": "1"}, {"ids": [True]}, {"ids": ["x"]}, {"ids": list(range(101))}):
            self.assertEqual((await self.client.post("/api/web/notifications/read", json=bad, headers=h)).status, 400, bad)
        self.assertEqual((await self.client.post("/api/web/notifications/read", json={}, headers=h)).status, 200)
        self.assertEqual((await (await self.client.get("/api/web/notifications")).json())["unread"], 0)

    async def test_promo_consent_is_opt_in_and_strictly_typed(self):
        h = await self.hdr_csrf()
        self.assertEqual((await self.client.post("/api/web/notifications/settings", json={"promos": "yes"}, headers=h)).status, 400)
        r = await self.client.post("/api/web/notifications/settings", json={"promos": True}, headers=h)
        self.assertEqual((r.status, self.db.consent[self.uid]), (200, True))
        self.assertTrue((await (await self.client.get("/api/web/notifications")).json())["promos"])

    async def test_broadcast_is_staff_only_and_validated(self):
        with mock.patch.dict(os.environ, ADMIN):
            self.db.tg[self.uid] = 5
            h = await self.hdr_csrf()
            body = {"title": "Скидка 20%", "body": "Только сегодня", "link": "#wallet"}
            self.assertEqual((await self.client.post("/api/web/admin/notifications/broadcast", json=body, headers=h)).status, 404)
            self.db.tg[self.uid] = 777
            for bad in ({"title": "x"}, {"title": "ok title", "link": "javascript:alert(1)"}, {"title": "ok title", "body": "z" * 301}):
                self.assertEqual((await self.client.post("/api/admin/notifications/broadcast", json=bad, headers=h)).status, 400, bad)
            self.db.consent[self.uid] = True
            r = await self.client.post("/api/admin/notifications/broadcast", json=body, headers=h)
            self.assertEqual((r.status, (await r.json())["sent"]), (200, 1))
        self.assertEqual(self.db.broadcasts, [("Скидка 20%", "Только сегодня", "#wallet")])


class TemplateCategoryTests(NotifyCase):
    async def test_category_change_validates_owner_and_value(self):
        h = await self.hdr_csrf()
        self.assertEqual((await self.client.post("/api/prompts/saved/1/category", json={"category": "video"}, headers=ORIGIN)).status, 403)
        self.assertEqual((await self.client.post("/api/prompts/saved/1/category", json={"category": "music"}, headers=h)).status, 400)
        self.assertEqual((await self.client.post("/api/prompts/saved/abc/category", json={"category": "video"}, headers=h)).status, 400)
        self.assertEqual((await self.client.post("/api/prompts/saved/99/category", json={"category": "video"}, headers=h)).status, 404)
        r = await self.client.post("/api/prompts/saved/1/category", json={"category": "video"}, headers=h)
        self.assertEqual((r.status, self.db.prompt_cats[1]), (200, "video"))


class ThemeFilesTests(unittest.TestCase):
    def test_twelve_themes_everywhere(self):
        keys = ("default", "burgundy", *NEW_THEMES)
        self.assertEqual(database.THEMES, keys)
        css, landing, app, admin = read("themes.css"), read("landing.html"), read("app.html"), read("admin_panel.js")
        for key in keys[1:]:
            self.assertRegex(css, r"html\[data-theme=%s\]\{" % key)
        for page in (landing, app):
            self.assertRegex(page, r'href="/themes\.css(?:\?v=[0-9]+(?:-[0-9]+)*)?"')
            self.assertIn("['default','burgundy','emerald','sapphire','ruby','orchid','indigo','platinum','titanium','crimson','aqua','amethyst']", page)
            self.assertIn("s==='luxury'", page)  # the retired theme maps to burgundy
            self.assertNotRegex(page, r"html\[data-theme=(indigo|burgundy)\]\{--bg")  # tokens live only in themes.css
        for key in keys:
            self.assertIn(f"['{key}'", admin)
        self.assertEqual(len(re.findall(r'id="thsw"', landing)), 0)  # no theme picker in the landing footer any more
        for page in (landing, app):  # theme A/B (#310): no random pick, ?theme= / gs_theme decide
            self.assertIn("gs_theme", page)
            self.assertNotIn("Math.random()*T.length", page)
            self.assertNotIn("Math.random()*THEMES.length", page)

    def test_palette_tokens_of_the_new_themes(self):
        css = read("themes.css")
        want = {"emerald": ("#060D0B", "#0E1B17", "#142620", "#1E3830", "#10B981", "#6EE7B7", "#059669", "rgba(16,185,129,.32)", "#EAF5F1", "#88A89E"),
                "sapphire": ("#050914", "#0B1226", "#111B38", "#1C2B52", "#4F8CFF", "#7DB2FF", "#2B4BD6", "rgba(79,140,255,.35)", "#E6ECFA", "#8C9AC0"),
                "ruby": ("#0C0507", "#1A0B0F", "#251116", "#3D1A22", "#E8344E", "#FF6B81", "#9B1C31", "rgba(232,52,78,.38)", "#F7E9EB", "#B58E95"),
                "orchid": ("#0D060C", "#1A0D18", "#251325", "#3D1F3A", "#F06BB5", "#FF9AD5", "#B53A9A", "rgba(240,107,181,.35)", "#F8E8F2", "#B58DAB"),
                "titanium": ("#0C1016", "#1A2029", "#526C85", "#A5BCD0", "#E1E7EF"),
                "crimson": ("#0E0E10", "#1C1C20", "#A91D35", "#E63950", "#FF7588", "#F2F2F4"),
                "aqua": ("#091514", "#132523", "#16877D", "#38D6C1", "#7CF2E2", "#DDF5F1"),
                "amethyst": ("#100D17", "#201A2C", "#6946AE", "#A38AEB", "#C8B6FF", "#EAE3FA"),
                "platinum": ("#07090B", "#101417", "#171C20", "#262E34", "#C9D6DF", "#FFFFFF", "#7F95A6", "rgba(170,205,230,.28)", "#EEF2F5", "#8A98A3")}
        for key, tokens in want.items():
            block = re.search(r"html\[data-theme=%s\]\{([^}]*)\}" % key, css).group(1)
            for token in tokens:
                self.assertIn(token, block, f"{key}: {token}")
        self.assertIn("--on-ac:#FFFFFF", re.search(r"html\[data-theme=ruby\]\{([^}]*)\}", css).group(1))
        self.assertIn("#8B5CF6", re.search(r"html\[data-theme=indigo\]\{([^}]*)\}", css).group(1))   # the violet palette is back
        self.assertIn("#A8244B", re.search(r"html\[data-theme=burgundy\]\{([^}]*)\}", css).group(1))

    def test_logo_is_a_glass_cube_vector_with_live_theme_stops(self):
        import subprocess
        import sys
        import xml.etree.ElementTree as ET
        standalone = ET.fromstring(read("brand/gptstudio-logo.svg"))
        self.assertEqual(standalone.attrib["viewBox"], "0 0 800 800")
        ns = {"s": "http://www.w3.org/2000/svg"}
        self.assertFalse(standalone.findall(".//s:image", ns))  # actual vector, not embedded pixels
        self.assertFalse(standalone.findall(".//s:rect", ns))   # transparent source
        for page in ("landing.html", "app.html", "glossary.html", "index.html"):
            html = read(page)
            self.assertIn('class="lgsvg" viewBox="0 0 800 800"', html)
            for tone in ("hi", "mid", "lo"):
                self.assertIn(f'class="gs-brand-{tone}"', html)
            self.assertNotIn('class="lgf1"', html)
        self.assertIn("gs-logo-header-glass", read("app.html"))
        self.assertIn("gs-logo-sidebar-glass", read("app.html"))
        css = read("themes.css")
        for tone in ("hi", "mid", "lo"):
            self.assertIn(f".gs-brand-{tone}{{stop-color:var(--ac-{tone}", css)
        subprocess.run([sys.executable, os.path.join(ROOT, "scripts/sync_gptstudio_logo.py"), "--check"], check=True)
        self.assertNotIn("GPT-Studio", read("landing.html") + read("app.html"))

    def test_static_allowlist_serves_the_shared_assets(self):
        import mini_app
        self.assertIn("/themes.css", mini_app.STATIC_FILES)
        self.assertIn("/favicon.svg", mini_app.STATIC_FILES)
        for icon in ("/favicon.ico", "/favicon-48.png", "/favicon-120.png", "/apple-touch-icon.png"):   # search engines fetch these
            self.assertIn(icon, mini_app.STATIC_FILES)
        for page in ("landing.html", "app.html"):
            html = open(os.path.join(ROOT, page), encoding="utf-8").read()
            for href in ("/favicon.ico", "/favicon-120.png", "/apple-touch-icon.png"):
                self.assertIn(f'href="{href}"', html, page)
        self.assertIn("/gptstudio-logo.svg", mini_app.STATIC_FILES)
        self.assertIn("/social-preview-v3.jpg", mini_app.STATIC_FILES)
        self.assertTrue(all(os.path.isfile(os.path.join(ROOT, n)) for n in mini_app.STATIC_FILES.values()))

    def test_no_raw_native_dialogs_and_null_guards(self):
        app = read("app.html")
        self.assertNotRegex(app, r"\bconfirm\(")
        self.assertIn("filter(x=>x!=null&&x!==false)", app)   # null / undefined children never print as text («nullnull»)


class ChatReasonTests(unittest.TestCase):
    def test_text_reasons_reach_the_chat_instead_of_the_stub(self):
        user, raw = web_jobs.classify_error(AIError("Недостаточно монеток для ответа выбранной длины на такой запрос."))
        self.assertTrue(user.startswith("Недостаточно монеток для ответа выбранной длины"))
        self.assertIn("монетки возвращены", user)
        self.assertTrue(raw)
        self.assertEqual(web_jobs.classify_error(AIError("Не удалось выполнить генерацию."))[0], web_jobs.SAFE_ERROR)   # media errors stay generic

    def test_chat_waitjob_shows_the_server_error_text(self):
        app = read("app.html")
        self.assertIn("typeof j.error==='string'&&j.error.trim()?j.error.trim()", app)


class OpusTests(unittest.TestCase):
    def test_opus_is_a_browser_studio_text_model(self):
        import models_catalog as mc
        spec = mc.TEXT_BY_KEY["opus56"]
        self.assertEqual((spec.model, spec.kind, spec.reasoning, spec.web_only), ("anthropic/claude-opus-5.6", "text", "toggleable", True))
        self.assertNotIn("opus56", mc.static_meta())          # not part of the Telegram Mini App page
        import ai_provider
        self.assertTrue(ai_provider.supports_reasoning(spec.model))

    def test_reasoning_off_sends_effort_none_and_never_a_budget(self):
        import ai_provider
        cfg = ai_provider.AIConfig("k", ()) if hasattr(ai_provider, "AIConfig") else None
        body = ai_provider.request_body(cfg, "anthropic/claude-opus-5.6", "fast", [], "hi", reasoning=False, reasoning_mode="toggleable", max_tokens=800)
        self.assertEqual(body["reasoning"], {"effort": "low", "exclude": True})


if __name__ == "__main__":
    unittest.main()
