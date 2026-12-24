"""Legacy 1000-character limit removed, reasoning keeps room for the visible answer, shared context across models,
needs_review one-click refund (no network, no paid calls)."""
import unittest
from decimal import Decimal
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import ai_provider
import fal_client
import main
import models_catalog as mc
import pricing
import web_platform

CFG = SimpleNamespace(providers=())
LONG = "котик " * 400  # 2400 characters, stripped length 2399


class PromptLimitTests(unittest.TestCase):
    def test_a_2500_character_prompt_is_accepted_for_every_media_request(self):
        prompt = ("а" * 2499) + "я"
        self.assertEqual(len(prompt), 2500)
        self.assertIn("messages", ai_provider.image_request_body("google/gemini-2.5-flash-image", prompt))
        self.assertIn("prompt", ai_provider.video_request_body("google/veo-3.1", prompt))
        self.assertEqual(fal_client.flux_request(prompt)[1]["prompt"], prompt)
        self.assertEqual(fal_client.kling_request(prompt, 5)[1]["prompt"], prompt)

    def test_the_limit_is_4000_and_the_message_says_so(self):
        for call in (lambda: ai_provider.image_request_body("a/b", "x" * 4001), lambda: ai_provider.video_request_body("a/b", "x" * 4001),
                     lambda: fal_client.flux_request("x" * 4001), lambda: fal_client.kling_request("x" * 4001, 5)):
            with self.assertRaises(ai_provider.AIError) as ctx:
                call()
            self.assertIn("4000", str(ctx.exception))

    def test_referer_is_the_real_domain(self):
        self.assertEqual(ai_provider.HTTP_REFERER, "https://gptstudioai.ru")


class ReasoningBudgetTests(unittest.TestCase):
    def test_visible_answer_budget_is_reserved_above_the_thinking_limit(self):
        for level in ("low", "medium", "high"):
            body = ai_provider.request_body(CFG, "anthropic/claude-sonnet-5.6", "fast", [], "hi", max_tokens=8000, reasoning=True,
                                            reasoning_mode="toggleable", reasoning_effort=level)
            think = body["reasoning"]["max_tokens"]
            self.assertGreaterEqual(body["max_tokens"] - think, ai_provider.VISIBLE_RESERVE)
            self.assertLess(think, body["max_tokens"])
        low = ai_provider.reasoning_param("google/gemini-2.5-pro", 8000, "low")["max_tokens"]
        high = ai_provider.reasoning_param("google/gemini-2.5-pro", 8000, "high")["max_tokens"]
        self.assertLess(low, high)

    def test_small_budgets_and_effort_only_families_fall_back_to_effort(self):
        self.assertEqual(ai_provider.reasoning_param("anthropic/claude-sonnet-5.6", 1000, "medium"), {"effort": "medium"})
        self.assertEqual(ai_provider.reasoning_param("openai/gpt-5.1", 9000, "high"), {"effort": "high"})

    def test_off_means_effort_none_and_deeper_levels_cost_more_to_reserve(self):
        off = ai_provider.request_body(CFG, "anthropic/claude-sonnet-5.6", "fast", [], "hi", reasoning=False, reasoning_mode="toggleable")
        self.assertEqual(off["reasoning"], {"effort": "low", "exclude": True})   # Claude 5.6: thinking is mandatory, "none" is not supported
        self.assertNotIn("temperature", ai_provider.request_body(CFG, "anthropic/claude-sonnet-5.6", "fast", [], "hi", temperature=0.9))
        self.assertEqual(ai_provider.request_body(CFG, "openai/gpt-6.2-sol", "fast", [], "hi", reasoning_mode="toggleable")["reasoning"], {"effort": "none"})
        self.assertEqual(__import__("models_catalog").text_spec("anthropic/claude-opus-5.6").key, "opus56")
        rates = (Decimal("0.000003"), Decimal("0.000015"))
        prices = [pricing.length_price(rates, 0, Decimal(90), "flagship_text", 500, "medium", lv) for lv in (False, "low", "medium", "high")]
        self.assertEqual(prices, sorted(prices))
        self.assertLess(prices[0], prices[-1])

    def test_thinking_level_is_normalised(self):
        spec = mc.TEXT_BY_KEY["sonnet56"]
        self.assertEqual(mc.thinking_on(spec, "high"), "high")
        self.assertEqual(mc.thinking_on(spec, True), "low")
        self.assertEqual(mc.thinking_on(spec, "bogus"), "low")
        self.assertFalse(mc.thinking_on(spec, False))
        self.assertTrue(mc.thinking_on(mc.TEXT_BY_KEY[next(k for k, s in mc.TEXT_BY_KEY.items() if s.reasoning == "always_on")], False))


class _Resp:
    def __init__(self, data):
        self.status, self._data = 200, data

    async def json(self):
        return self._data

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False


class EmptyContentTests(unittest.IsolatedAsyncioTestCase):
    async def run_with(self, message):
        data = {"choices": [{"message": message, "finish_reason": "length"}], "usage": {}}
        session = MagicMock()
        session.post = MagicMock(return_value=_Resp(data))
        session.__aenter__ = AsyncMock(return_value=session)
        session.__aexit__ = AsyncMock(return_value=False)
        with patch.object(ai_provider, "client_session", return_value=session), patch.object(ai_provider, "proxy_url", return_value=None):
            return await ai_provider._generate_once(SimpleNamespace(api_key="k", providers=()), "anthropic/claude-sonnet-5.6", "fast", [], "hi")

    async def test_empty_content_with_reasoning_is_an_error_so_the_reserve_is_refunded(self):
        for message in ({"content": "", "reasoning": "Шаг 1. Разбираю задачу."}, {"content": None, "reasoning_details": [{"text": "детали рассуждения"}]}):
            with self.assertRaises(ai_provider.AIError) as caught:
                await self.run_with(message)
            self.assertIn("reasoning only", caught.exception.raw)

    async def test_empty_content_without_reasoning_is_still_rejected(self):
        with self.assertRaises(ai_provider.AIError):
            await self.run_with({"content": "", "reasoning": ""})


class SharedContextTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_switched_model_receives_the_whole_dialog(self):
        now = datetime.now(timezone.utc)
        rows = [{"role": "user", "content": "Первый вопрос", "created_at": now}, {"role": "assistant", "content": "Ответ другой модели", "created_at": now}]
        db = MagicMock()
        db.mode = AsyncMock(return_value="fast")
        db.ai_history = AsyncMock(return_value=rows)
        db.new_dialog = AsyncMock()
        spec = mc.TEXT_BY_KEY["sonnet56"]
        q = SimpleNamespace(model="anthropic/claude-sonnet-5.6", rates=None, extra_usd=0, window=200000, live_rates=False)
        seen = {}

        async def fake_generate(config, model, mode, context, prompt, **opts):
            seen["context"], seen["opts"] = context, opts
            return ai_provider.TextResult("продолжаю", {}, "", "stop")

        with patch.object(main, "db", db, create=True), patch.object(main, "ai_config", SimpleNamespace(api_key="k", providers=())), \
                patch.object(main, "generate_with_usage", fake_generate), patch.object(main, "get_usd_rub", AsyncMock(return_value=90)), \
                patch.object(main, "api_cost", return_value=(Decimal("0.001"), False)), \
                patch.object(main, "text_price", return_value=3):
            await main.WebBackend().text(7, spec, q, "Продолжай", reasoning="medium")
        db.ai_history.assert_awaited_once_with(7)  # no per-model filter
        self.assertEqual([m["role"] for m in seen["context"]], ["user", "assistant"])
        self.assertIn("Ответ другой модели", seen["context"][1]["content"])
        self.assertEqual(seen["opts"]["reasoning_effort"], "medium")


class NeedsReviewRefundTests(unittest.IsolatedAsyncioTestCase):
    JOB = "44444444-4444-4444-8444-444444444444"

    def platform(self, job, outcome="refunded", admin=True):
        plat = web_platform.WebPlatform.__new__(web_platform.WebPlatform)
        plat.db = MagicMock()
        plat.db.job_by_id = AsyncMock(return_value=job)
        plat.db.resolve_reconciliation = AsyncMock(return_value=outcome)
        plat.admin_gate = AsyncMock(return_value=((5, None) if admin else (None, "denied")))
        return plat

    def request(self, jid):
        return SimpleNamespace(match_info={"jid": jid})

    async def test_refund_uses_resolve_reconciliation_once(self):
        plat = self.platform({"status": "reconciliation", "error": "needs_review"})
        response = await plat.admin_review_refund(self.request(self.JOB))
        self.assertEqual(response.status, 200)
        plat.db.resolve_reconciliation.assert_awaited_once()
        args = plat.db.resolve_reconciliation.await_args.args
        self.assertEqual(args[:3], (5, self.JOB, "refund"))

    async def test_negative_cases_never_touch_balances(self):
        for job, jid, admin in (({"status": "reconciliation", "error": "needs_review"}, "not-a-uuid", True), (None, self.JOB, True),
                                ({"status": "succeeded", "error": None}, self.JOB, True), ({"status": "reconciliation", "error": "refund pending"}, self.JOB, True),
                                ({"status": "reconciliation", "error": "needs_review"}, self.JOB, False)):
            plat = self.platform(job, admin=admin)
            response = await plat.admin_review_refund(self.request(jid))
            self.assertNotEqual(getattr(response, "status", None), 200)
            plat.db.resolve_reconciliation.assert_not_awaited()

    async def test_already_settled_job_is_a_conflict(self):
        plat = self.platform({"status": "reconciliation", "error": "needs_review"}, outcome="noop")
        self.assertEqual((await plat.admin_review_refund(self.request(self.JOB))).status, 409)


if __name__ == "__main__":
    unittest.main()
