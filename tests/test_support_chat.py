"""Live support chat: availability, visitor cookie, ownership, merge on login, unread badge, Telegram card routing (no network, no database)."""
import unittest
from datetime import datetime, timezone
from unittest.mock import MagicMock

from aiohttp.test_utils import TestClient, TestServer

import mini_app
import support_chat as sc
import web_auth as wa
from test_sprint6 import ORIGIN, BASE, HttpsJar, PlatformCase, AsyncMock_submit, ROOT


class HelperTests(unittest.TestCase):
    def test_availability_boundaries_in_vladivostok(self):
        at = lambda h, m: datetime(2026, 12, 21, h, m, tzinfo=timezone.utc)   # Vladivostok = UTC+10 -> open 00:00-12:00 UTC
        self.assertFalse(sc.availability(at(23, 59))["online"])    # 09:59 VLAT
        self.assertTrue(sc.availability(at(0, 0))["online"])       # 10:00 VLAT = 03:00 MSK
        self.assertTrue(sc.availability(at(11, 59))["online"])     # 21:59 VLAT
        self.assertFalse(sc.availability(at(12, 0))["online"])     # 22:00 VLAT
        self.assertIn("03:00–15:00 МСК", sc.availability(at(1, 0))["hours"])

    def test_faq_has_four_chips(self):
        self.assertEqual(len(sc.faq_public()), 4)

    def test_visitor_hash_rejects_malformed_and_never_equals_token(self):
        token = sc.new_visitor_token()
        h = sc.visitor_hash(token, "secret")
        self.assertEqual(len(h), 64)
        self.assertNotIn(token, h)
        self.assertIsNone(sc.visitor_hash("short", "secret"))
        self.assertIsNone(sc.visitor_hash("x" * 40 + "!", "secret"))
        self.assertIsNone(sc.visitor_hash(token, ""))
        self.assertNotEqual(h, sc.visitor_hash(token, "other"))

    def test_text_validation(self):
        self.assertIsNone(sc.clean_text("a"))
        self.assertIsNone(sc.clean_text("x" * 1001))
        self.assertIsNone(sc.clean_text(None))
        self.assertEqual(sc.clean_text(" привет \n\x00 мир "), "привет мир")
        self.assertEqual(len(sc.clean_contact("c" * 200)), sc.MAX_CONTACT)


def install_chat(db):
    """In-memory stand-in for the Database chat methods (same contract)."""
    db.threads, db.msgs, db.seq = [], [], [0]

    def owns(t, user_id, vh):
        return t["user_id"] == user_id if user_id is not None else (t["user_id"] is None and t["vh"] == vh)

    async def chat_send(text, *, user_id=None, visitor_hash=None, contact=None):
        mine = [t for t in db.threads if owns(t, user_id, visitor_hash)]
        first = not mine
        if first:
            t = {"id": len(db.threads) + 1, "user_id": user_id, "vh": visitor_hash, "contact": "", "read": 0}
            db.threads.append(t)
        else:
            t = mine[-1]
        if contact:
            t["contact"] = contact
        db.seq[0] += 1
        db.msgs.append({"id": db.seq[0], "rid": t["id"], "author": "user", "text": text, "source": "web", "at": datetime.now(timezone.utc)})
        return t["id"], db.seq[0], first

    def view(user_id, vh):
        ids = {t["id"]: t for t in db.threads if owns(t, user_id, vh)}
        return ids, [m for m in db.msgs if m["rid"] in ids]

    async def chat_messages(*, user_id=None, visitor_hash=None, after=0, limit=100):
        ids, msgs = view(user_id, visitor_hash)
        last = list(ids.values())[-1] if ids else None
        return {"status": "new" if last else None, "contact": last["contact"] if last else "",
                "messages": [{"id": m["id"], "author": "support" if m["author"] == "admin" else m["author"], "text": m["text"], "source": m["source"],
                              "at": m["at"].isoformat()} for m in msgs if m["id"] > after]}

    async def chat_unread(*, user_id=None, visitor_hash=None):
        ids, msgs = view(user_id, visitor_hash)
        return sum(1 for m in msgs if m["author"] in ("admin", "ai") and m["id"] > ids[m["rid"]]["read"])

    async def chat_mark_read(*, user_id=None, visitor_hash=None):
        ids, msgs = view(user_id, visitor_hash)
        for t in ids.values():
            t["read"] = max([m["id"] for m in db.msgs if m["rid"] == t["id"]] or [0])

    async def claim_visitor_chats(vh, user_id):
        n = 0
        for t in db.threads:
            if t["user_id"] is None and t["vh"] == vh:
                t["user_id"], t["vh"] = user_id, None
                n += 1
        return n

    for fn in (chat_send, chat_messages, chat_unread, chat_mark_read, claim_visitor_chats):
        setattr(db, fn.__name__, fn)

    def operator_reply(rid, text, author="admin"):
        db.seq[0] += 1
        db.msgs.append({"id": db.seq[0], "rid": rid, "author": author, "text": text, "source": "telegram", "at": datetime.now(timezone.utc)})
    db.operator_reply = operator_reply


class ChatCase(PlatformCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        install_chat(self.db)
        self.platform.support_route = MagicMock()

    async def other_client(self):
        c = TestClient(TestServer(mini_app.build_web_app("1:T", AsyncMock_submit, root=str(ROOT), platform=self.platform)), cookie_jar=HttpsJar(unsafe=True))
        await c.start_server()
        self.addAsyncCleanup(c.close)
        return c

    async def say(self, text="Привет, нужна помощь", client=None, **extra):
        return await (client or self.client).post("/api/web/support-chat/message", json={"text": text, **extra}, headers=ORIGIN)


class VisitorChatTests(ChatCase):
    async def test_stranger_sees_status_and_faq_but_no_messages(self):
        d = await (await self.client.get("/api/web/support-chat/thread")).json()
        self.assertTrue(d["ok"])
        self.assertEqual((d["messages"], d["unread"], len(d["faq"])), ([], 0, 4))
        self.assertIn("online", d["availability"])
        self.assertEqual((await (await self.client.get("/api/web/support-chat/unread")).json())["unread"], 0)

    async def test_first_guest_message_sets_hashed_cookie_and_routes_to_telegram(self):
        resp = await self.say(contact="@guest")
        self.assertEqual(resp.status, 200)
        cookie = resp.headers["Set-Cookie"]
        for flag in ("HttpOnly", "Secure", "SameSite=Lax", sc.COOKIE):
            self.assertIn(flag, cookie)
        raw = self.client.session.cookie_jar.filter_cookies(self.client.make_url("/"))[sc.COOKIE].value
        self.assertEqual(self.db.threads[0]["vh"], sc.visitor_hash(raw, self.platform.config.session_secret))
        self.assertNotEqual(self.db.threads[0]["vh"], raw)
        self.assertEqual(self.db.threads[0]["contact"], "@guest")
        _, kwargs = self.platform.support_route.call_args
        self.assertEqual((kwargs["source"], kwargs["force"], kwargs["updated"]), ("Чат на сайте", True, False))
        await self.say("Ещё вопрос")
        self.assertTrue(self.platform.support_route.call_args.kwargs["updated"])
        d = await (await self.client.get("/api/web/support-chat/thread")).json()
        self.assertEqual([m["text"] for m in d["messages"]], ["Привет, нужна помощь", "Ещё вопрос"])

    async def test_other_visitor_and_forged_cookie_see_nothing(self):
        await self.say("секрет-гостя")
        other = await self.other_client()
        d = await (await other.get("/api/web/support-chat/thread")).json()
        self.assertEqual(d["messages"], [])
        other.session.cookie_jar.update_cookies({sc.COOKIE: "A" * 43})
        d = await (await other.get("/api/web/support-chat/thread")).json()
        self.assertEqual(d["messages"], [])
        other.session.cookie_jar.update_cookies({sc.COOKIE: "bad token!"})
        self.assertEqual((await other.get("/api/web/support-chat/unread")).status, 200)

    async def test_cross_origin_and_bad_input_are_rejected(self):
        evil = await self.client.post("/api/web/support-chat/message", json={"text": "hello there"}, headers={"Origin": "https://evil.example"})
        self.assertEqual(evil.status, 403)
        self.assertEqual((await self.client.post("/api/web/support-chat/message", json={"text": "hello there"})).status, 403)
        for bad in ("a", "x" * 1001, None, 5):
            self.assertEqual((await self.say(bad)).status, 400)
        self.assertEqual(self.db.threads, [])
        self.platform.support_route.assert_not_called()

    async def test_guest_rate_limit(self):
        codes = [(await self.say(f"сообщение {i}")).status for i in range(14)]
        self.assertEqual(codes[:12], [200] * 12)
        self.assertEqual(set(codes[12:]), {429})

    async def test_operator_reply_shows_unread_then_read_resets(self):
        await self.say()
        self.db.operator_reply(1, "Здравствуйте! Уже проверяем.")
        self.assertEqual((await (await self.client.get("/api/web/support-chat/unread")).json())["unread"], 1)
        d = await (await self.client.get("/api/web/support-chat/thread?after=1")).json()
        self.assertEqual((d["messages"][0]["author"], d["messages"][0]["source"]), ("support", "telegram"))
        self.assertEqual((await self.client.post("/api/web/support-chat/read", json={}, headers=ORIGIN)).status, 200)
        self.assertEqual((await (await self.client.get("/api/web/support-chat/unread")).json())["unread"], 0)


class AccountChatTests(ChatCase):
    async def test_guest_thread_is_merged_into_account_on_login(self):
        await self.say("до входа")
        await self.login()
        uid = next(iter(self.db.sessions.values()))
        d = await (await self.client.get("/api/web/support-chat/thread")).json()
        self.assertTrue(d["authed"])
        self.assertEqual([m["text"] for m in d["messages"]], ["до входа"])
        self.assertEqual((self.db.threads[0]["user_id"], self.db.threads[0]["vh"]), (uid, None))

    async def test_signed_in_write_requires_csrf_and_other_user_is_isolated(self):
        await self.login()
        self.assertEqual((await self.say("без токена")).status, 403)
        token = await self.csrf()
        ok = await self.client.post("/api/web/support-chat/message", json={"text": "с токеном"}, headers={**ORIGIN, "X-CSRF-Token": token})
        self.assertEqual(ok.status, 200)
        other = await self.other_client()
        await other.post("/api/auth/email/send-code", json={"email": "b@example.com"}, headers=ORIGIN)
        await other.post("/api/auth/email/verify-code", json={"email": "b@example.com", "code": self.sent[-1][1]}, headers=ORIGIN)
        d = await (await other.get("/api/web/support-chat/thread")).json()
        self.assertEqual(d["messages"], [])


class WiringTests(unittest.TestCase):
    def test_assets_are_served_and_card_handles_guests(self):
        self.assertIn("/gs-support.js", mini_app.STATIC_FILES)
        self.assertIn("/gs-support.css", mini_app.STATIC_FILES)
        import bot_support
        text = bot_support.card_text({"id": 7, "user_id": None, "text": "hi", "contact_hint": "@guest\x00"}, "Чат на сайте")
        self.assertIn("Гость сайта", text)
        self.assertIn("@guest", text)
        self.assertNotIn("\x00", text)


if __name__ == "__main__":
    unittest.main()
