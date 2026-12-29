import asyncio
import json
import os
import tempfile
import unittest
from unittest import mock

import ad_agent as a

GOOD = json.dumps([{"title": "Кот", "hook": "Смотри", "idea": "Кот летит", "genre": "pixar", "post": "Пост"},
                   {"title": "Без поста", "idea": "x", "genre": "cinema"}, "мусор",
                   {"title": "Жанр", "hook": "", "idea": "y", "genre": "nope", "post": "p"}], ensure_ascii=False)


class FakeBot:
    def __init__(self):
        self.sent = []

    async def send_message(self, chat, text, **kw):
        self.sent.append((chat, text))

    async def send_video(self, chat, video, **kw):
        self.sent.append((chat, kw.get("caption")))


class AdAgentTests(unittest.TestCase):
    def agent(self, llm=None):
        path = os.path.join(tempfile.mkdtemp(), "state.json")
        return a.AdAgent(FakeBot(), None, None, llm or (lambda s, p: asyncio.sleep(0, GOOD)), lambda: {1}, path=path)

    def test_parse_is_strict(self):
        ideas = a.parse_ideas("текст " + GOOD + " хвост")
        self.assertEqual([i["title"] for i in ideas], ["Кот", "Жанр"])
        self.assertEqual(ideas[1]["genre"], "cinema")
        self.assertEqual(a.parse_ideas("не json"), [])

    def test_enabled_needs_all_settings(self):
        env = {"AD_AGENT_ENABLED": "true", "ADMIN_CHAT_ID": "5", "AD_AGENT_TELEGRAM_ID": "7"}
        with mock.patch.dict(os.environ, env):
            self.assertTrue(a.enabled())
        for key in ("AD_AGENT_ENABLED", "ADMIN_CHAT_ID", "AD_AGENT_TELEGRAM_ID"):
            with mock.patch.dict(os.environ, {**env, key: ""}):
                self.assertFalse(a.enabled())

    def test_propose_sends_cards_and_remembers(self):
        with mock.patch.dict(os.environ, {"ADMIN_CHAT_ID": "5"}):
            ag = self.agent()
            self.assertEqual(asyncio.run(ag.propose()), 2)
        self.assertEqual(len(ag.bot.sent), 2)
        self.assertEqual(len(ag.state["ideas"]), 2)
        self.assertEqual(ag.state["recent"], ["Кот", "Жанр"])

    def test_failed_batch_is_retried_then_given_up(self):
        async def empty(system, prompt):
            raise RuntimeError("empty")
        with mock.patch.dict(os.environ, {"ADMIN_CHAT_ID": "5"}):
            ag = self.agent(empty)
            for _ in range(a.MAX_TRIES - 1):
                asyncio.run(ag._attempt("2026-12-28"))
                self.assertEqual(ag.state["day"], "")   # the day stays open for the next tick
            asyncio.run(ag._attempt("2026-12-28"))
        self.assertEqual(ag.state["day"], "2026-12-28")
        self.assertEqual(len(ag.bot.sent), 1)   # one warning to the admins

    def test_success_closes_the_day(self):
        with mock.patch.dict(os.environ, {"ADMIN_CHAT_ID": "5"}):
            ag = self.agent()
            asyncio.run(ag._attempt("x"))
        self.assertNotEqual(ag.state["day"], "")

    def test_skip_and_unknown_and_double_press(self):
        with mock.patch.dict(os.environ, {"ADMIN_CHAT_ID": "5"}):
            ag = self.agent()
            asyncio.run(ag.propose())
            iid = next(iter(ag.state["ideas"]))
            self.assertEqual(asyncio.run(ag.press("no", iid))[0], "Пропущено")
            self.assertEqual(asyncio.run(ag.press("no", iid))[0], "Уже обработано")
            self.assertEqual(asyncio.run(ag.press("go", iid))[0], "Уже запущено или обработано")
            self.assertEqual(asyncio.run(ag.press("go", "zzzzzzzz"))[0], "Идея не найдена")

    def test_publish_requires_ready_video_and_channel(self):
        with mock.patch.dict(os.environ, {"ADMIN_CHAT_ID": "5", "AD_CHANNEL_ID": ""}):
            ag = self.agent()
            asyncio.run(ag.propose())
            iid = next(iter(ag.state["ideas"]))
            self.assertIn("Канал", asyncio.run(ag.press("pub", iid))[0])
        with mock.patch.dict(os.environ, {"AD_CHANNEL_ID": "-100"}):
            self.assertIn("не готов", asyncio.run(ag.press("pub", iid))[0])

    def test_daily_run_limit(self):
        async def run():
            ag = self.agent()
            ag.make = mock.AsyncMock()
            await ag.propose()
            ids = list(ag.state["ideas"])
            with mock.patch.dict(os.environ, {"ADMIN_CHAT_ID": "5", "AD_AGENT_MAX_RUNS_PER_DAY": "1"}):
                first = await ag.press("go", ids[0])
                second = await ag.press("go", ids[1])
            return first[0], second[0]
        with mock.patch.dict(os.environ, {"ADMIN_CHAT_ID": "5"}):
            self.assertEqual(asyncio.run(run()), ("Запускаю генерацию…", "Суточный лимит запусков исчерпан"))

    def test_restart_marks_running_interrupted(self):
        with mock.patch.dict(os.environ, {"ADMIN_CHAT_ID": "5"}):
            ag = self.agent()
            asyncio.run(ag.propose())
            iid = next(iter(ag.state["ideas"]))
            ag.state["ideas"][iid]["status"] = "running"
            ag._save()
            again = a.AdAgent(FakeBot(), None, None, None, lambda: {1}, path=ag.path)
        self.assertEqual(again.state["ideas"][iid]["status"], "interrupted")


if __name__ == "__main__":
    unittest.main()
