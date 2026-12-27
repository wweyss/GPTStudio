import asyncio
import json
import os
import tempfile
import unittest
from unittest import mock

import post_agent as p

TOPICS = json.dumps([{"title": "Промпт недели", "angle": "Как описать кадр"}, {"title": "", "angle": "x"}, "мусор",
                     {"title": "Лайфхак", "angle": "Короче и точнее"}], ensure_ascii=False)


class FakeBot:
    def __init__(self):
        self.sent, self.n = [], 100

    async def send_message(self, chat, text, **kw):
        self.n += 1
        self.sent.append((chat, text))
        return mock.Mock(message_id=self.n)


def make(answers):
    answers = list(answers)
    path = os.path.join(tempfile.mkdtemp(), "s.json")

    async def llm(system, prompt):
        return answers.pop(0)
    return p.PostAgent(FakeBot(), llm, path=path)


class PostAgentTests(unittest.TestCase):
    def test_flow_confirm_draft_edit_publish(self):
        env = {"ADMIN_CHAT_ID": "5", "AD_CHANNEL_ID": "-100"}
        async def run():
            ag = make([TOPICS, "Первый текст", "Короче", "Свой текст"])
            self.assertEqual(await ag.propose(), 2)
            iid = next(iter(ag.state["ideas"]))
            self.assertEqual((await ag.press("go", iid))[0], "Пишу пост…")
            await asyncio.sleep(0.05)
            self.assertEqual(ag.state["ideas"][iid]["text"], "Первый текст")
            draft_msg = next(int(m) for m, i in ag.state["msgs"].items() if i == iid)
            self.assertTrue(ag.owns(draft_msg))
            self.assertTrue(await ag.edit(draft_msg, "сделай короче"))
            await asyncio.sleep(0.05)
            self.assertEqual(ag.state["ideas"][iid]["text"], "Короче")
            newest = max(int(m) for m, i in ag.state["msgs"].items() if i == iid)
            self.assertTrue(await ag.edit(newest, "=Свой текст"))
            await asyncio.sleep(0.05)
            self.assertEqual(ag.state["ideas"][iid]["text"], "Свой текст")
            self.assertEqual((await ag.press("pub", iid))[0], "Опубликовано ✅")
            self.assertEqual(ag.bot.sent[-1], (-100, "Свой текст"))
            self.assertEqual((await ag.press("pub", iid))[0], "Пост не готов или уже опубликован")
        with mock.patch.dict(os.environ, env):
            asyncio.run(run())

    def test_guards(self):
        async def run():
            ag = make([TOPICS])
            await ag.propose()
            iid = next(iter(ag.state["ideas"]))
            self.assertEqual((await ag.press("pub", iid))[0], "Пост не готов или уже опубликован")
            self.assertEqual((await ag.press("zzz", iid))[0], "Тема не найдена")
            self.assertEqual((await ag.press("no", iid))[0], "Пропущено")
            self.assertEqual((await ag.press("go", iid))[0], "Уже запущено или обработано")
            self.assertFalse(ag.owns(1))
            self.assertFalse(await ag.edit(1, "x"))
        with mock.patch.dict(os.environ, {"ADMIN_CHAT_ID": "5", "AD_CHANNEL_ID": "-100"}):
            asyncio.run(run())

    def test_daily_limit_and_bad_answer(self):
        async def run():
            ag = make([TOPICS, "ок", "x" * 2000])
            await ag.propose()
            a, b = list(ag.state["ideas"])
            self.assertEqual((await ag.press("go", a))[0], "Пишу пост…")
            self.assertEqual((await ag.press("go", b))[0], "Суточный лимит постов исчерпан")
            await asyncio.sleep(0.05)
        with mock.patch.dict(os.environ, {"ADMIN_CHAT_ID": "5", "POST_AGENT_MAX_PER_DAY": "1"}):
            asyncio.run(run())

    def test_too_long_answer_keeps_topic_pickable(self):
        async def run():
            ag = make([TOPICS, "x" * 2000])
            await ag.propose()
            iid = next(iter(ag.state["ideas"]))
            await ag.press("go", iid)
            await asyncio.sleep(0.05)
            self.assertEqual(ag.state["ideas"][iid]["status"], "new")
        with mock.patch.dict(os.environ, {"ADMIN_CHAT_ID": "5"}):
            asyncio.run(run())

    def test_parse(self):
        self.assertEqual([t["title"] for t in p.parse_topics(TOPICS)], ["Промпт недели", "Лайфхак"])
        self.assertEqual(p.parse_topics("нет"), [])


if __name__ == "__main__":
    unittest.main()
