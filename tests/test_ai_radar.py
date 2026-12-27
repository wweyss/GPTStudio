from unittest import mock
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
        self.assertIn("$1.00 in / $2.00 out", text)
        self.assertIn("https://openrouter.ai/v/foo", text)
        self.assertIn(r.STUDIO_URL, text)
        self.assertIn("📡 <b>Новая модель:</b> v/foo", text)
        self.assertEqual((text.count("<code>"), text.count("</code>")), (1, 1))
        self.assertNotIn("Draft", text)
        self.assertNotIn("(≤150)", text)
        evil = r.format_alert(dict(it, title="a <b> & </code>", url="https://x/?a=1&b=<2>"))
        self.assertEqual(evil.count("</code>"), 1)
        self.assertIn("a &lt;b&gt; &amp;", evil)
        self.assertIn("a=1&amp;b=&lt;2&gt;", evil)

    def test_model_slugs_normalise(self):
        keys = lambda t: [k for k, _ in r.model_mentions(t)]
        for text in ("claude-sonnet-5-6", "sonnet 5.6", "Sonnet 5.6", "Introducing Claude Sonnet 5.6 today", "Claude 5.6 Sonnet"):
            self.assertEqual(keys(text), ["claude|5.6|sonnet"], text)
        self.assertEqual(keys("claude-sonnet-5-6-20261201"), ["claude|5.6|sonnet"])
        self.assertNotEqual(keys("GPT-5.6 mini"), keys("GPT-5.6"))
        self.assertNotEqual(keys("Sonnet 5.6"), keys("Sonnet 5.5"))
        self.assertEqual(keys("Company picnic"), [])

    def test_cross_source_dedup_48h(self):
        from unittest import mock
        sent, batches = [], []

        async def notify(t):
            sent.append(t)

        async def fetch(session, st):
            return batches.pop(0)

        post = lambda n: {"key": f"url:{n}", "title": "Introducing Claude Sonnet 5.6", "url": f"https://x/{n}", "badge": "RSS", "specs": ""}
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "s.json")
            r.save_state({"models": models("a"), "seen": ["url:old"]}, path)
            run = lambda: asyncio.run(r.run_once(notify, session=object(), path=path, fetch=fetch))
            batches += [([post(1)], models("a")),
                        ([], models("a", "anthropic/claude-sonnet-5.6")),
                        ([post(2)], models("a"))]
            with mock.patch.object(r.time, "time", return_value=1000.0):
                self.assertEqual(run(), 1)
            with mock.patch.object(r.time, "time", return_value=1000.0 + 3600):
                self.assertEqual(run(), 0)  # OpenRouter adds it an hour later
            with mock.patch.object(r.time, "time", return_value=1000.0 + r.DEDUP_WINDOW + 1):
                self.assertEqual(run(), 1)  # window expired
        self.assertEqual(len(sent), 2)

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

    def test_old_items_marked_seen_silently(self):
        from email.utils import format_datetime
        from datetime import datetime, timedelta, timezone
        now = datetime.now(timezone.utc)
        old, new = now - timedelta(days=r.MAX_AGE_DAYS + 1), now - timedelta(days=1)
        rss = ("<rss><channel>"
               f"<item><title>Old model released</title><link>https://x/old</link><pubDate>{format_datetime(old)}</pubDate></item>"
               f"<item><title>New model released</title><link>https://x/new</link><pubDate>{format_datetime(new)}</pubDate></item>"
               "</channel></rss>")
        atom = ("<feed xmlns='http://www.w3.org/2005/Atom'>"
                f"<entry><title>Old atom released</title><link href='https://x/oa'/><updated>{old.isoformat()}</updated></entry>"
                f"<entry><title>New atom released</title><link href='https://x/na'/><published>{new.isoformat().replace('+00:00', 'Z')}</published></entry></feed>")
        tg = (f'<div data-post="c/1"><time datetime="{old.isoformat()}"></time><div class="tgme_widget_message_text">Old tg released</div></div>'
              f'<div data-post="c/2"><time datetime="{new.isoformat()}"></time><div class="tgme_widget_message_text">New tg released</div></div>')
        items = r.parse_rss(rss, "x") + r.parse_rss(atom, "x") + r.parse_tg_preview(tg, "c")
        self.assertEqual([i["title"] for i in items if r.is_old(i)], ["Old model released", "Old atom released", "Old tg released"])
        sent = []

        async def notify(t):
            sent.append(t)

        async def fetch(session, st):
            return items, {}

        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "s.json")
            r.save_state({"models": {}, "seen": ["url:base"]}, path)
            n = asyncio.run(r.run_once(notify, session=object(), path=path, fetch=fetch))
            seen = r.load_state(path)["seen"]
        self.assertEqual(n, 3)
        self.assertTrue(all("Old" not in t for t in sent))
        for k in ("url:https://x/old", "url:https://x/oa", "url:https://t.me/c/1"):
            self.assertIn(k, seen)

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

    def test_destination_topics_and_fallback(self):
        base = {"ADMIN_CHAT_ID": "5", "ADMIN_FORUM_CHAT_ID": "", "AD_AGENT_TOPIC_ID": "18", "POST_AGENT_TOPIC_ID": "19", "RADAR_TOPIC_ID": "20"}
        with mock.patch.dict(os.environ, base):
            self.assertEqual(r.destination("ad"), (5, {}))   # no forum chat: private chat, topics ignored
            os.environ["ADMIN_FORUM_CHAT_ID"] = "-1005653648001"
            self.assertEqual(r.destination("ad"), (-1005653648001, {"message_thread_id": 18}))
            self.assertEqual(r.destination("post"), (-1005653648001, {"message_thread_id": 19}))
            self.assertEqual(r.destination("radar"), (-1005653648001, {"message_thread_id": 20}))
            os.environ["RADAR_TOPIC_ID"] = "1"   # General: no thread id
            self.assertEqual(r.destination("radar"), (-1005653648001, {}))
            os.environ["ADMIN_CHAT_ID"] = ""
            os.environ["AI_RADAR_ENABLED"] = "true"
            self.assertTrue(r.enabled())   # the forum chat alone is enough


if __name__ == "__main__":
    unittest.main()
