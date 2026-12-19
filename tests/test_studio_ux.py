import os
import re
import unittest
from unittest.mock import AsyncMock, MagicMock

import ai_provider
import main
import mini_app
import models_catalog as mc

PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 32
ROOT = os.path.join(os.path.dirname(__file__), "..")


def fields(**kw):
    base = {"action": "generate", "request_id": "r" * 16, "prompt": "cat", "model": "banana3"}
    base.update(kw)
    return base


class RatioAndReferenceTests(unittest.TestCase):
    def test_auto_ratio_sends_no_aspect(self):
        self.assertNotIn("image_config", ai_provider.image_request_body("a/b", "cat", "auto"))
        self.assertEqual(ai_provider.image_request_body("a/b", "cat", "4:5")["image_config"], {"aspect_ratio": "4:5"})
        with self.assertRaises(ai_provider.AIError):
            ai_provider.image_request_body("a/b", "cat", "7:3")

    def test_reference_photos_go_as_data_urls(self):
        body = ai_provider.image_request_body("a/b", "cat", "1:1", [(PNG, "image/png")])
        content = body["messages"][0]["content"]
        self.assertEqual(content[0], {"type": "text", "text": "cat"})
        self.assertTrue(content[1]["image_url"]["url"].startswith("data:image/png;base64,"))
        with self.assertRaises(ai_provider.AIError):
            ai_provider.image_request_body("a/b", "cat", "1:1", [(PNG, "image/gif")])

    def test_only_reference_models_accept_photos(self):
        for browser in (True, False):
            with self.subTest(browser=browser):
                out = mini_app.validate_form(fields(ratio="auto"), [PNG], browser=browser)
                self.assertEqual(out["ratio"], "auto")
                self.assertEqual(out["images"], [(PNG, "image/png")])
                for model in ("banana_pro", "gpt_image", "seedream"):
                    self.assertTrue(mini_app.validate_form(fields(model=model), [PNG], browser=browser)["images"])
                for model in ("flux", "gemini_image"):
                    with self.assertRaises(mini_app.FormError):
                        mini_app.validate_form(fields(model=model), [PNG], browser=browser)
                with self.assertRaises(mini_app.FormError):
                    mini_app.validate_form(fields(), [PNG] * 5, browser=browser)
                limit = 4 if browser else mc.ref_limit(mc.ALL["banana3"])
                self.assertEqual(len(mini_app.validate_form(fields(), [PNG] * limit, browser=browser)["images"]), limit)
                with self.assertRaises(mini_app.FormError):
                    mini_app.validate_form(fields(), [PNG] * (limit + 1), browser=browser)
                with self.assertRaises(mini_app.FormError):
                    mini_app.validate_form(fields(), [b"not an image"], browser=browser)

    def test_miniapp_text_attachments_require_a_complete_delivery_path(self):
        # Until the Telegram text handler forwards attachments and accounts for
        # their cost, reject them rather than silently sending a text-only job.
        model = next(s.key for s in mc.TEXT_BY_KEY.values() if s.vision)
        request = fields(action="text_request", model=model)
        for images, docs in (([PNG], []), ([], [("notes.txt", b"hello")])):
            with self.subTest(images=bool(images), docs=bool(docs)):
                with self.assertRaises(mini_app.FormError):
                    mini_app.validate_form(request, images, browser=False, docs=docs)
                out = mini_app.validate_form(request, images, browser=True, docs=docs)
                self.assertTrue(out.get("images") or out.get("docs"))

    def test_qwen_is_priced_and_listed(self):
        for key in ("qwen3", "qwen_max"):
            self.assertEqual(mc.ALL[key].brand, "qwen")
            self.assertIsNotNone(mc.ALL[key].fallback_rates)


class InterruptedNoticeTests(unittest.IsolatedAsyncioTestCase):
    async def test_user_is_told_about_an_interrupted_request(self):
        bot = MagicMock()
        bot.send_message = AsyncMock()
        await main.notify_interrupted(bot, [{"user_id": 7, "label": "Фото", "credits": 12}])
        self.assertEqual(bot.send_message.await_args.args[0], 7)
        self.assertIn("возвращены", bot.send_message.await_args.args[1])

    async def test_undeliverable_notice_does_not_break_startup(self):
        bot = MagicMock()
        bot.send_message = AsyncMock(side_effect=RuntimeError("blocked"))
        await main.notify_interrupted(bot, [{"user_id": 7, "label": "", "credits": 1}])


class StaticPageTests(unittest.TestCase):
    def read(self, name):
        with open(os.path.join(ROOT, name), encoding="utf-8") as handle:
            return handle.read()

    def test_composer_bar_class_is_not_adblock_bait(self):
        html = self.read("app.html")
        self.assertIsNone(re.search(r"\bubar\b", html))
        self.assertIn("ucomp-bar", html)

    def test_adblock_notice_is_dismissible_and_remembered(self):
        for name in ("app.html", "landing.html"):
            html = self.read(name)
            self.assertIn("На нашем сайте нет рекламы", html)
            self.assertIn("gs_adblock_hint_closed", html)

    def test_pages_stay_identical(self):
        self.assertEqual(self.read("index.html"), self.read("docs/index.html"))


if __name__ == "__main__":
    unittest.main()
