"""Reasoning modes (none / toggleable / always_on), answer-length ceilings and the live price coefficients (no network, no paid calls)."""
import re
import unittest
from decimal import Decimal
from types import SimpleNamespace

import ai_provider
import mini_app
import models_catalog as mc
import pricing

CFG = SimpleNamespace(providers=())
RATES = (Decimal("0.0000025"), Decimal("0.00001"))


class ReasoningModeTests(unittest.TestCase):
    def test_every_text_model_has_one_of_three_modes(self):
        modes = {s.key: s.reasoning for s in mc.TEXT}
        self.assertTrue(set(modes.values()) <= {"none", "toggleable", "always_on"})
        self.assertEqual(modes["r1"], "always_on")
        self.assertEqual(modes["sonnet56"], "toggleable")
        for key in ("gpt4o", "primary", "qwen_max", "sonar_web", "sonar_pro_web"):
            self.assertEqual(modes[key], "none", key)

    def test_thinking_is_off_by_default_and_always_on_for_r1(self):
        sonnet, r1, gpt = mc.ALL["sonnet56"], mc.ALL["r1"], mc.ALL["gpt4o"]
        self.assertFalse(mc.thinking_on(sonnet))
        self.assertTrue(mc.thinking_on(sonnet, True))
        self.assertTrue(mc.thinking_on(r1) and mc.thinking_on(r1, False))
        self.assertFalse(mc.thinking_on(gpt, True))  # a model without reasoning never thinks, whatever the request says

    def test_request_body_follows_the_mode(self):
        body = lambda mode, on: ai_provider.request_body(CFG, "anthropic/claude-sonnet-5.6", "fast", [], "hi", reasoning=on, reasoning_mode=mode)
        self.assertEqual(body("toggleable", False)["reasoning"], {"effort": "low", "exclude": True})  # off: no hidden thinking tokens are paid for
        self.assertEqual(body("toggleable", True)["reasoning"], {"effort": "low"})
        self.assertNotIn("reasoning", body("always_on", True))   # cannot be configured
        self.assertNotIn("reasoning", body("none", True))        # never sent to a model without the parameter

    def test_length_adds_a_soft_style_hint_only_for_short_and_long(self):
        sys_of = lambda length: ai_provider.request_body(CFG, "a/b", "fast", [], "hi", length=length)["messages"][0]["content"]
        self.assertIn("1–2 абзаца", sys_of("short"))
        self.assertIn("подробный", sys_of("long"))
        self.assertEqual(sys_of("medium"), sys_of(None))

    def test_the_web_form_accepts_reasoning_for_browsers_only(self):
        base = {"request_id": "req-12345678", "action": "text_request", "prompt": "hi", "model": "sonnet56"}
        self.assertTrue(mini_app.validate_form({**base, "reasoning": "1"}, [], browser=True)["reasoning"])
        self.assertFalse(mini_app.validate_form({**base, "reasoning": "0"}, [], browser=True)["reasoning"])
        self.assertFalse(mini_app.validate_form({**base, "model": "gpt4o", "reasoning": "1"}, [], browser=True)["reasoning"])  # no switch on this model
        for bad in ("2", "true", ""):
            with self.assertRaises(mini_app.FormError):
                mini_app.validate_form({**base, "reasoning": bad}, [], browser=True)
        with self.assertRaises(mini_app.FormError):
            mini_app.validate_form({**base, "reasoning": "1"}, [], browser=False)
        with self.assertRaises(mini_app.FormError):
            mini_app.validate_form({**base, "action": "generate", "model": "flux", "reasoning": "1"}, [], browser=True)


class LengthCeilingTests(unittest.TestCase):
    def price(self, length, thinking=False, tokens_in=1512, share=1):
        return pricing.length_price(RATES, 0, Decimal(90), "flagship_text", tokens_in, length, thinking, share)

    def test_ceilings_grow_with_length_input_and_thinking(self):
        short, medium, long = (self.price(x) for x in ("short", "medium", "long"))
        self.assertEqual((short, medium, long), (45, 108, 244))  # margin 0.75; the length floors are 20 / 30 / 40 credits
        self.assertEqual([self.price(x, True) for x in ("short", "medium", "long")], [81, 221, 470])
        self.assertGreater(self.price("medium", tokens_in=20000), medium)  # a growing dialogue / attached document costs more
        self.assertLess(self.price("long", share=0.5), long)

    def test_output_token_budget_per_length(self):
        self.assertEqual([pricing.length_out_tokens(x) for x in ("short", "medium", "long")], [600, 2000, 5000])
        self.assertGreater(pricing.length_out_tokens("short", True), 400)
        self.assertEqual(pricing.length_out_tokens("unknown"), 2000)

    def test_the_browser_coefficients_reproduce_the_server_price(self):
        k = [pricing.credit_coefficient(RATES[0], Decimal(90), "flagship_text"), pricing.credit_coefficient(RATES[1], Decimal(90), "flagship_text")]
        for length in ("short", "medium", "long"):
            for thinking in (False, True):
                tin, out = 1512, pricing.length_out_tokens(length, thinking)
                self.assertEqual(max(pricing.LENGTH_MIN[length], -(-int(round((k[0] * tin + k[1] * out) * 1e6)) // 10 ** 6)), self.price(length, thinking), (length, thinking))

    def test_storefront_exposes_modes_and_coefficients_for_text_only(self):
        import asyncio
        from unittest import mock
        import openrouter_pricing
        with mock.patch.object(openrouter_pricing, "get_catalog", mock.AsyncMock(return_value=None)), \
             mock.patch.object(openrouter_pricing, "get_media_catalog", mock.AsyncMock(return_value=None)), \
             mock.patch.object(mc, "get_usd_rub", mock.AsyncMock(return_value=Decimal(90))):
            items = {i["key"]: i for i in asyncio.run(mc.storefront())}
        self.assertEqual(items["r1"]["reasoning"], "always_on")
        self.assertEqual(items["sonnet56"]["reasoning"], "toggleable")
        self.assertEqual(len(items["gpt4o"]["k"]), 3)
        self.assertNotIn("k", items["flux"])


class JobWiringTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_job_passes_reasoning_and_length_to_the_text_backend(self):
        import web_jobs
        seen = {}

        class Backend:
            async def text(self, uid, spec, q, prompt, reasoning=False, length=None, budget=None):
                seen.update(reasoning=reasoning, length=length, budget=budget)
                return "ok", Decimal("0.001"), False, 1, {}

        jobs = web_jobs.WebJobs.__new__(web_jobs.WebJobs)
        jobs.backend = Backend()
        spec = mc.ALL["sonnet56"]
        q = mc.Quote(spec, spec.model, Decimal("0.001"), 2, RATES, True, True, Decimal(0), 200000, ceiling=40)
        job = {"user_id": 1, "prompt": "hi"}
        await jobs._provide_text(job, spec, q, {"reasoning": True, "length": "long", "quote": {"ceiling": 20}})
        self.assertEqual(seen, {"reasoning": "low", "length": "long", "budget": 20})
        await jobs._provide_text(job, spec, q, {"quote": {"ceiling": 20}})
        self.assertEqual((seen["reasoning"], seen["length"]), (False, None))  # off by default

    def test_reasoning_changes_the_request_fingerprint(self):
        import web_jobs
        form = {"action": "text_request", "model": "sonnet56", "prompt": "hi", "length": "medium"}
        self.assertNotEqual(web_jobs.fingerprint(form), web_jobs.fingerprint({**form, "reasoning": True}))


class FrontendWiringTests(unittest.TestCase):
    with open("app.html", encoding="utf-8") as fh:
        html = fh.read()

    def test_default_length_is_medium_and_prices_are_clean(self):
        self.assertIn("function lenOf(d){return LEN_MAX[d.len]?d.len:'medium'}", self.html)
        self.assertNotIn("' · до '+m.ceil", self.html)  # the model list shows «от N 🪙» only
        for caption in ("Для быстрых ответов и справок (1–2 абзаца)", "Стандартный ответ (списки на 5–10 пунктов, письма, код)",
                        "Большие статьи, таблицы и списки на 20–30 пунктов"):
            self.assertIn(caption, self.html)
        self.assertRegex(self.html, r"\.pp2\.plen \.mppanel,\.pp2\.thinkpp \.mppanel\{z-index:9999!important;background:rgba\(12,14,20,\.96\)")

    def test_thinking_control_and_live_price_are_wired(self):
        for needle in ("🧠 Размышления", "🧠 Всегда думает", "Стоимость ответа: ", "Спишем по факту: неиспользованный резерв (заморожено до", "fd.append('reasoning'"):
            self.assertIn(needle, self.html, needle)

    def test_length_limits_match_the_server(self):
        import anti_abuse as aa
        m = re.search(r"LEN_MAX=\{short:(\d+),medium:(\d+),long:(\d+)\}", self.html)
        self.assertEqual(tuple(map(int, m.groups())), tuple(aa.TEXT_LENGTH_LIMITS[x] for x in ("short", "medium", "long")))
        out = re.search(r"LEN_OUT=\{short:\[(\d+),(\d+)\],medium:\[(\d+),(\d+)\],long:\[(\d+),(\d+)\]\}", self.html)
        self.assertEqual(tuple(map(int, out.groups())), tuple(v for x in ("short", "medium", "long") for v in pricing.LENGTH_TOKENS[x]))
        self.assertEqual(aa.DEFAULT_TEXT_LENGTH, "medium")


if __name__ == "__main__":
    unittest.main()
