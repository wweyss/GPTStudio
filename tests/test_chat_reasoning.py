"""Chat «Ход мыслей», 10000-token answers, up to 4 reference photos (no network, no paid calls)."""
import unittest
from types import SimpleNamespace

import ai_provider
import anti_abuse as aa
import mini_app
import models_catalog as mc

PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 32
CFG = SimpleNamespace(providers=())


class ReasoningRequestTests(unittest.TestCase):
    def test_reasoning_is_requested_only_for_supporting_families_and_only_on_demand(self):
        for model in ("deepseek/deepseek-r1", "anthropic/claude-sonnet-5.6", "anthropic/claude-opus-4", "openai/o3-mini",
                      "openai/gpt-5.1", "google/gemini-2.5-pro", "qwen/qwen3-235b-a22b"):
            self.assertTrue(ai_provider.supports_reasoning(model), model)
            self.assertIn("reasoning", ai_provider.request_body(CFG, model, "fast", [], "hi", reasoning=True))
            self.assertNotIn("reasoning", ai_provider.request_body(CFG, model, "fast", [], "hi"))
        for model in ("anthropic/claude-haiku-5.5", "openai/gpt-4o", "google/gemini-2.5-flash", "qwen/qwen-max"):
            self.assertNotIn("reasoning", ai_provider.request_body(CFG, model, "fast", [], "hi", reasoning=True), model)

    def test_reasoning_is_extracted_from_text_or_details(self):
        self.assertEqual(ai_provider.extract_reasoning({"reasoning": "  думаю  "}), "думаю")
        details = {"reasoning": None, "reasoning_details": [{"type": "reasoning.text", "text": "шаг 1"}, {"summary": "шаг 2"}, {"data": "x"}, "junk"]}
        self.assertEqual(ai_provider.extract_reasoning(details), "шаг 1\n\nшаг 2")
        self.assertEqual(ai_provider.extract_reasoning({"content": "x"}), "")
        self.assertEqual(ai_provider.extract_reasoning(None), "")
        self.assertLessEqual(len(ai_provider.extract_reasoning({"reasoning": "я" * 50000})), 20000)


class LongAnswerCeilingTests(unittest.TestCase):
    def test_ceilings_agree_at_10000_tokens(self):
        self.assertEqual(aa.TEXT_MAX_TOKENS, 10000)
        self.assertEqual(mc.TEXT_CEILING_COMPLETION_TOKENS, aa.TEXT_MAX_TOKENS)
        self.assertEqual(ai_provider.request_body(CFG, "a/b", "fast", [], "hi", max_tokens=aa.TEXT_MAX_TOKENS)["max_tokens"], 10000)
        self.assertEqual(ai_provider.request_body(CFG, "a/b", "fast", [], "hi", max_tokens=10 ** 6)["max_tokens"], ai_provider.MAX_TOKENS_CEILING)

    def test_price_ceiling_grows_with_the_completion_allowance(self):
        from decimal import Decimal
        from pricing import text_price, tokens_cost_usd
        rates = (Decimal("0.000002"), Decimal("0.00001"))
        old = text_price(tokens_cost_usd(rates, mc.TEXT_CEILING_PROMPT_TOKENS, 2000), Decimal(90), "flagship_text")
        new = text_price(tokens_cost_usd(rates, mc.TEXT_CEILING_PROMPT_TOKENS, mc.TEXT_CEILING_COMPLETION_TOKENS), Decimal(90), "flagship_text")
        self.assertGreater(new, old)


class ReferencePhotoLimitTests(unittest.TestCase):
    form = {"action": "generate", "request_id": "r" * 16, "prompt": "cat", "model": "banana3"}

    def test_up_to_four_references_for_images_two_for_the_editor(self):
        self.assertEqual(ai_provider.MAX_REF_IMAGES, 4)
        for n in (1, 2, 3, 4):
            self.assertEqual(len(mini_app.validate_form(self.form, [PNG] * n, browser=True)["images"]), n)
        with self.assertRaises(mini_app.FormError):
            mini_app.validate_form(self.form, [PNG] * 5, browser=True)
        edit = {"action": "photo_edit", "request_id": "r" * 16, "prompt": "", "edit_tier": "speed", "edit_preset": next(iter(mc.EDIT_ACTIONS))}
        with self.assertRaises(mini_app.FormError):
            mini_app.validate_form(edit, [PNG] * 3, browser=True)

    def test_provider_body_takes_four_references_and_rejects_five(self):
        body = ai_provider.image_request_body("a/b", "cat", "1:1", [(PNG, "image/png")] * 4)
        self.assertEqual(len(body["messages"][0]["content"]), 5)
        with self.assertRaises(ai_provider.AIError):
            ai_provider.image_request_body("a/b", "cat", "1:1", [(PNG, "image/png")] * 5)


class ContinueFlagTests(unittest.TestCase):
    form = {"action": "text_request", "request_id": "r" * 16, "prompt": "go", "model": "primary"}

    def test_continue_is_browser_only_and_strict(self):
        self.assertTrue(mini_app.validate_form({**self.form, "continue": "1"}, [], browser=True)["continue"])
        self.assertNotIn("continue", mini_app.validate_form(self.form, [], browser=True))
        for bad in ("0", "true", ""):
            with self.assertRaises(mini_app.FormError):
                mini_app.validate_form({**self.form, "continue": bad}, [], browser=True)
        with self.assertRaises(mini_app.FormError):
            mini_app.validate_form({**self.form, "continue": "1"}, [], browser=False)


if __name__ == "__main__":
    unittest.main()
