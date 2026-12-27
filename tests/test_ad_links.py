import asyncio
import os
import tempfile
import unittest
from contextlib import asynccontextmanager
from unittest import mock

import ad_agent as a
import ad_links as l
import post_agent as p

PID = "0123456789abcdef0123456789abcdef"


class FakeStore:
    def __init__(self):
        self.campaigns_made, self.placements = [], []

    async def campaigns(self, conn):
        return [{"id": "c1", "name": l.CAMPAIGN}] if self.campaigns_made else []

    async def create_campaign(self, conn, actor, name):
        self.campaigns_made.append((actor, name))
        return {"id": "11111111-1111-1111-1111-111111111111", "name": name}

    async def create_placement(self, conn, actor, data):
        self.placements.append((actor, data))
        return {"id": PID}


class FakeEngine:
    @asynccontextmanager
    async def begin(self):
        yield object()


def routes(store):
    return mock.Mock(engine=FakeEngine(), store=store, base_url="https://gptstudioai.ru", coverage_from=None)


class FakeDB:
    async def telegram_account(self, tid):
        return 42


class FakeBot:
    def __init__(self):
        self.sent = []

    async def send_message(self, chat, text, **kw):
        self.sent.append((chat, text))
        return mock.Mock(message_id=len(self.sent))

    async def send_video(self, chat, video, **kw):
        self.sent.append((chat, kw.get("caption")))


class LinksTests(unittest.TestCase):
    def test_make_creates_placement_and_reuses_campaign(self):
        async def run():
            store = FakeStore()
            links = l.Links(FakeDB(), lambda: routes(store))
            url = await links.make(7, platform_name="Telegram-канал", source="telegram", medium="social", content="post-1", creative="Тема")
            await links.make(7, platform_name="Telegram-канал", source="telegram", medium="social", content="post-2", creative="Тема 2")
            return url, store
        url, store = asyncio.run(run())
        self.assertEqual(url, f"https://gptstudioai.ru/r/{PID}/web")
        self.assertEqual(len(store.campaigns_made), 1)
        self.assertEqual(store.placements[0][0], 42)
        self.assertEqual(store.placements[0][1]["utm_content"], "post-1")

    def test_unavailable_marketing_gives_no_link(self):
        links = l.Links(FakeDB(), lambda: None)
        self.assertIsNone(asyncio.run(links.make(7, platform_name="x", source="s", medium="m", content="c", creative="k")))
        self.assertIsNone(asyncio.run(links.digest()))

    def test_digest_ranks_by_payers_then_registrations(self):
        rows = [{"creative_name": "A", "utm_source": "telegram", "eligible_clicks": 90, "new_registrations": 1, "new_paying_users": 0, "complete_coverage": True},
                {"creative_name": "B", "utm_source": "vk", "eligible_clicks": 10, "new_registrations": 1, "new_paying_users": 1, "complete_coverage": False}]
        text = l.format_digest(rows)
        self.assertLess(text.index("B"), text.index("A"))
        self.assertIn("н/д", text)
        self.assertIsNone(l.format_digest([]))


class AgentLinkTests(unittest.TestCase):
    def test_reel_publish_uses_tracked_link_and_kit_button_survives(self):
        env = {"ADMIN_CHAT_ID": "5", "AD_CHANNEL_ID": "-100"}
        async def run():
            store = FakeStore()
            ag = a.AdAgent(FakeBot(), None, mock.Mock(), None, lambda: {1}, path=os.path.join(tempfile.mkdtemp(), "s.json"),
                           links=l.Links(FakeDB(), lambda: routes(store)))
            ag.jobs.storage.path = lambda key: __file__
            ag.state["ideas"]["abcd1234"] = {"title": "Кот", "hook": "", "idea": "x", "genre": "pixar", "post": "Пост", "status": "ready", "file": "k", "created": ""}
            note, markup = await ag.press("pub", "abcd1234", 7)
            return note, markup, ag
        with mock.patch.dict(os.environ, env):
            note, markup, ag = asyncio.run(run())
        self.assertEqual(note, "Опубликовано ✅")
        self.assertIn(f"/r/{PID}/web", ag.bot.sent[-1][1])
        self.assertEqual([b.callback_data for b in markup.inline_keyboard[0]], ["ad:kit:abcd1234"])

    def test_kit_parse_limits(self):
        kit = a.parse_kit('{"titles": ["' + "а" * 50 + '", "б", "в", "г"], "texts": ["т1", "т2", "т3"]}')
        self.assertEqual(len(kit["titles"]), 3)
        self.assertEqual(len(kit["titles"][0]), 35)
        self.assertEqual(len(kit["texts"]), 2)
        self.assertIsNone(a.parse_kit("нет"))
        self.assertIsNone(a.parse_kit('{"titles": [], "texts": ["x"]}'))

    def test_kit_sends_one_tracked_link_per_cabinet(self):
        async def run():
            store = FakeStore()
            async def llm(system, prompt):
                return '{"titles": ["З1", "З2", "З3"], "texts": ["Т1", "Т2"]}'
            ag = a.AdAgent(FakeBot(), None, None, llm, lambda: {1}, path=os.path.join(tempfile.mkdtemp(), "s.json"),
                           links=l.Links(FakeDB(), lambda: routes(store)))
            ag.state["ideas"]["abcd1234"] = {"title": "Кот", "hook": "", "idea": "x", "genre": "pixar", "post": "П", "status": "ready", "file": "k", "created": ""}
            note, markup = await ag.press("kit", "abcd1234", 7)
            await asyncio.sleep(0.05)
            again = await ag.press("kit", "abcd1234", 7)
            return note, again[0], store, ag
        with mock.patch.dict(os.environ, {"ADMIN_CHAT_ID": "5"}):
            note, again, store, ag = asyncio.run(run())
        self.assertEqual(note, "Готовлю пакет…")
        self.assertEqual(again, "Пакет уже сделан или ролик не готов")
        self.assertEqual([x[1]["utm_source"] for x in store.placements], ["yandex", "vk", "dzen"])
        self.assertIn("ERID", ag.bot.sent[-1][1])

    def test_post_publish_tracked_link_and_fallback(self):
        async def run(links):
            ag = p.PostAgent(FakeBot(), None, path=os.path.join(tempfile.mkdtemp(), "s.json"), links=links)
            ag.state["ideas"]["abcd1234"] = {"title": "Т", "angle": "у", "status": "draft", "text": "Текст", "created": ""}
            await ag.press("pub", "abcd1234", 7)
            return ag.bot.sent[-1][1]
        env = {"ADMIN_CHAT_ID": "5", "AD_CHANNEL_ID": "-100", "POST_AGENT_LINK": "https://plain.example/x"}
        with mock.patch.dict(os.environ, env):
            tracked = asyncio.run(run(l.Links(FakeDB(), lambda: routes(FakeStore()))))
            plain = asyncio.run(run(l.Links(FakeDB(), lambda: None)))
        self.assertIn(f"/r/{PID}/web", tracked)
        self.assertTrue(plain.endswith("https://plain.example/x"))


if __name__ == "__main__":
    unittest.main()
