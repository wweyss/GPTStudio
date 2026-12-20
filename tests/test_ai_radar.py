import asyncio
import os
import tempfile
import unittest

import ai_radar as r

RSS = """<rss><channel><item><title>Introducing Foo 2 video model</title><link>https://x.io/a</link></item>
<item><title>Company picnic</title><link>https://x.io/b</link></item></channel></rss>"""


def models(*ids):
    return {i: {"kind": "text", "name": i, "context": 1000, "pricing": {"prompt": "0.000001", "completion": "0.000002"}} for i in ids}


class RadarTests(unittest.TestCase):
    def test_diff(self):
        self.assertEqual(r.diff_models({}, models("a")), [])
        self.assertEqual(r.diff_models(models("a"), models("a", "b")), ["b"])

    def test_keywords_and_dedup(self):
        items = r.parse_rss(RSS, "x")
        self.assertEqual([i["title"] for i in r.pick(items, [])], ["Introducing Foo 2 video model"])
        self.assertEqual(r.pick(items, ["url:https://x.io/a"]), [])
        self.assertEqual(len(r.pick(items + items, [])), 1)

    def test_format_free_template(self):
        it = r.model_item("v/foo", models("v/foo")["v/foo"])
        text = r.format_alert(it)
        self.assertIn("[OpenRouter]", text)
        self.assertIn("$1.00 in / $2.00 out", text)
        self.assertIn("https://openrouter.ai/v/foo", text)
        self.assertIn(r.STUDIO_URL, text)
        ad = text.split("(≤150) —\n")[1]
        self.assertLessEqual(len(ad), 150)
        long = r.format_alert(dict(it, title="x" * 200)).split("(≤150) —\n")[1]
        self.assertLessEqual(len(long), 150)

    def test_tg_preview(self):
        page = '<div data-post="chan/5"><div class="tgme_widget_message_text">New model <b>released</b></div></div>'
        got = r.parse_tg_preview(page, "chan")
        self.assertEqual(got[0]["url"], "https://t.me/chan/5")
        self.assertEqual(got[0]["title"], "New model released")

    def test_run_once_seed_then_alert_once(self):
        sent = []

        async def notify(t):
            sent.append(t)

        state = {"n": 0}

        async def fetch(session, st):
            state["n"] += 1
            ms = models("a") if state["n"] == 1 else models("a", "b")
            return r.parse_rss(RSS, "x"), ms

        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "s.json")
            run = lambda: asyncio.run(r.run_once(notify, session=object(), path=path, fetch=fetch))
            self.assertEqual(run(), 0)   # baseline only
            self.assertEqual(run(), 1)   # new model b; RSS already seen
            self.assertEqual(run(), 0)   # no repeats
        self.assertEqual(len(sent), 1)

    def test_cap_throttle_and_retry_after(self):
        from unittest import mock
        sent, sleeps = [], []

        class RetryAfter(Exception):
            retry_after = 3
        RetryAfter.__name__ = "TelegramRetryAfter"
        flaked = []

        async def notify(t):
            if not flaked:
                flaked.append(1)
                raise RetryAfter()
            sent.append(t)

        async def fake_sleep(s):
            sleeps.append(s)

        items = [{"key": f"url:{i}", "title": f"Model {i} released", "url": f"https://x/{i}", "badge": "RSS"} for i in range(10)]

        async def fetch(session, st):
            return items, {}

        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "s.json")
            r.save_state({"models": {}, "seen": ["url:old"]}, path)
            with mock.patch.object(r.asyncio, "sleep", fake_sleep):
                n = asyncio.run(r.run_once(notify, session=object(), path=path, fetch=fetch))
                again = asyncio.run(r.run_once(notify, session=object(), path=path, fetch=fetch))
        self.assertEqual(n, r.MAX_ALERTS)
        self.assertEqual(len(sent), r.MAX_ALERTS)
        self.assertEqual(again, 0)  # backlog beyond the cap was marked seen
        self.assertEqual(sleeps.count(r.SEND_DELAY), r.MAX_ALERTS - 1)
        self.assertIn(3.5, sleeps)  # retry-after honoured once

    def test_enabled_flag(self):
        old = dict(os.environ)
        try:
            os.environ.pop("AI_RADAR_ENABLED", None)
            os.environ["ADMIN_CHAT_ID"] = "1"
            self.assertFalse(r.enabled())
            os.environ["AI_RADAR_ENABLED"] = "true"
            self.assertTrue(r.enabled())
            os.environ["ADMIN_CHAT_ID"] = ""
            self.assertFalse(r.enabled())
        finally:
            os.environ.clear(); os.environ.update(old)


if __name__ == "__main__":
    unittest.main()
