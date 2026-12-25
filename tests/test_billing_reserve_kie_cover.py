"""Text reserve = the whole ceiling, chat persistence split, cohort price test, Kie image payloads and Suno Upload & Cover."""
import asyncio
import io
import os
import sys
import unittest
import wave
from decimal import Decimal
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.dirname(__file__))

import kie_client
import mini_app
import models_catalog as mc
import music_provider
import price_experiments as px
import pricing
import provider_prices
import signed_input
import web_jobs
from ai_provider import AIError
from test_sprint6_jobs import Backend, JobCase


def wav(seconds, rate=8000):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(b"\x00\x00" * int(rate * seconds))
    return buf.getvalue()


def mp3(seconds, kbps=128):
    frame = bytes([0xFF, 0xFB, 0x90, 0x00])   # MPEG-1 Layer III, 128 kbit/s
    return frame + b"\x00" * int(seconds * kbps * 1000 / 8)


class PricingPolicyTests(unittest.TestCase):
    def test_flagship_margin_floors_and_presets(self):
        self.assertEqual(pricing.MARGINS["flagship_text"], Decimal("0.75"))
        self.assertEqual(pricing.LENGTH_MIN, {"short": 20, "medium": 30, "long": 40})
        self.assertEqual({k: v[0] for k, v in pricing.LENGTH_TOKENS.items()}, {"short": 600, "medium": 2000, "long": 5000})
        self.assertEqual([pricing.text_price(0, 90, "flagship_text", x) for x in ("short", "medium", "long")], [20, 30, 40])
        self.assertEqual(pricing.text_price(0, 90, "mass_text", "long"), 10)

    def test_thinking_off_adds_no_thinking_tokens_to_the_ceiling(self):
        off, on = pricing.length_out_tokens("medium", False), pricing.length_out_tokens("medium", "low")
        self.assertEqual(off, 2000)
        self.assertEqual(on, 2000 + 2500)

    def test_off_stays_off_even_when_the_model_rejected_effort_none(self):
        import reasoning_caps
        spec = mc.TEXT_BY_KEY["sonnet56"]
        reasoning_caps.observe_support({spec.model: True})
        reasoning_caps.learn_off_rejected(spec.model)
        try:
            self.assertFalse(mc.thinking_on(spec, False))
        finally:
            reasoning_caps._CAPS.pop(spec.model, None)


class ReserveTests(JobCase):
    async def test_text_reserves_the_whole_ceiling_not_the_start_price(self):
        spec = mc.TEXT_BY_KEY["sonnet56"]
        rates = (Decimal("0.000002"), Decimal("0.00001"))

        async def quote(spec_, uid=None):
            return SimpleNamespace(available=True, credits=20, model=spec_.model, api_usd=Decimal("0.005"), live_rates=True, rates=rates,
                                   extra_usd=Decimal(0), window=200000, ceiling=500, spec=spec_, exp=None, arm=None)
        self.backend.quote = quote
        self.db.wallet["paid"] = 1000
        with mock.patch.object(mc, "get_usd_rub", mock.AsyncMock(return_value=Decimal(90))):
            response = await self.post(self.form(action="text_request", model=spec.key, length="medium"))
        self.assertEqual(response.status, 202)
        expected = pricing.length_price(rates, 0, Decimal(90), "flagship_text", cc_in(), "medium")
        job = next(iter(self.db.by_id.values()))
        reserved = job["params"]["quote"]["ceiling"]
        self.assertGreater(reserved, 20)
        self.assertEqual(self.db.ledger[0], -reserved)            # the whole ceiling left the balance at once
        self.assertEqual(reserved, job["reserved_paid"])
        self.assertGreaterEqual(expected, 30)

    async def test_the_question_is_committed_on_receipt_and_the_answer_joins_it(self):
        response = await self.post(self.form(action="text_request", model="primary"))
        job_id = (await response.json())["generation_id"]
        self.assertIn((__import__("uuid").UUID(job_id), "user"), self.db.chat)   # saved before any answer exists
        await self.settle()
        self.assertEqual(self.db.chat[(__import__("uuid").UUID(job_id), "assistant")], "Ответ")


def cc_in():
    import chat_context as cc
    return cc.SYSTEM_TOKENS + cc.estimate_tokens("кот")


class SaveAnswerRetryTests(unittest.IsolatedAsyncioTestCase):
    def jobs(self, failures):
        calls = []

        class DB:
            async def save_assistant_message(self, *a, **k):
                calls.append(1)
                if len(calls) <= failures:
                    raise RuntimeError("db down")
        jobs = web_jobs.WebJobs.__new__(web_jobs.WebJobs)
        jobs.db = DB()
        return jobs, calls

    async def test_a_transient_failure_is_retried(self):
        jobs, calls = self.jobs(2)
        with mock.patch.object(web_jobs.asyncio, "sleep", mock.AsyncMock()):
            await jobs._save_answer({"user_id": 1, "id": "j", "prompt": "q", "model_slot": "primary"}, {"text": "a"})
        self.assertEqual(len(calls), 3)

    async def test_a_lasting_failure_reaches_settlement_so_reconciliation_retries(self):
        jobs, calls = self.jobs(99)
        with mock.patch.object(web_jobs.asyncio, "sleep", mock.AsyncMock()), self.assertRaises(RuntimeError):
            await jobs._save_answer({"user_id": 1, "id": "j", "prompt": "q", "model_slot": "primary"}, {"text": "a"})
        self.assertEqual(len(calls), 3)


class PriceExperimentTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.exp = px.parse({"id": "t1", "active": True, "keys": ["gpt_image"], "arms": px.DEFAULT_ARMS})
        px.set_state(self.exp)
        self.addCleanup(px.set_state, None)

    def test_validation(self):
        for bad in (None, {}, {"id": "x y", "keys": ["a"]}, {"id": "t", "keys": []}, {"id": "t", "keys": ["a"], "arms": {"A": "0.1", "B": "0.7", "C": "0.8"}},
                    {"id": "t", "keys": ["a"], "arms": {"A": "0.7", "B": "0.7"}}, {"id": "t", "keys": ["a"], "arms": {"A": "x", "B": "0.7", "C": "0.8"}}):
            with self.assertRaises(ValueError, msg=bad):
                px.parse(bad)

    def test_arms_are_deterministic_and_roughly_even(self):
        self.assertEqual([px.arm_of("t1", 42)] * 3, [px.arm_of("t1", 42) for _ in range(3)])
        counts = {a: 0 for a in px.ARMS}
        for uid in range(3000):
            counts[px.arm_of("t1", uid)] += 1
        self.assertTrue(all(800 < n < 1200 for n in counts.values()), counts)
        self.assertNotEqual([px.arm_of("t1", u) for u in range(50)], [px.arm_of("t2", u) for u in range(50)])

    async def test_only_kie_served_listed_models_get_an_arm_price(self):
        spec = mc.ALL["gpt_image"]
        users = {px.arm_of("t1", u): u for u in range(60)}
        self.assertEqual(set(users), set("ABC"))
        with mock.patch.object(provider_prices, "primary_provider", return_value="kie"):
            prices = {}
            for arm, uid in users.items():
                q = await mc.quote(spec, catalog={}, cbr=Decimal(90), media={}, uid=uid)
                self.assertEqual((q.exp, q.arm), ("t1", arm))
                prices[arm] = q.credits
            usd = prices and (await mc.quote(spec, catalog={}, cbr=Decimal(90), media={})).api_usd
        self.assertEqual(prices, {a: pricing.price_at_margin(usd, 90, spec.category, Decimal(m)) for a, m in px.DEFAULT_ARMS.items()})
        self.assertTrue(prices["A"] < prices["B"] < prices["C"], prices)
        with mock.patch.object(provider_prices, "primary_provider", return_value="openrouter"):   # not served by Kie: the normal price, no arm
            q = await mc.quote(spec, catalog={}, cbr=Decimal(90), media={}, uid=7)
            self.assertIsNone(q.exp)
        with mock.patch.object(provider_prices, "primary_provider", return_value="kie"):
            other = await mc.quote(mc.ALL["flux"], catalog={}, cbr=Decimal(90), media={}, uid=7)   # not in the experiment
            self.assertIsNone(other.exp)
            self.assertIsNone((await mc.quote(spec, catalog={}, cbr=Decimal(90), media={})).exp)    # no user: no arm

    async def test_inactive_experiment_changes_nothing(self):
        px.set_state({**self.exp, "active": False})
        with mock.patch.object(provider_prices, "primary_provider", return_value="kie"):
            self.assertIsNone((await mc.quote(mc.ALL["gpt_image"], catalog={}, cbr=Decimal(90), media={}, uid=7)).exp)


class KieImageTests(unittest.TestCase):
    def test_confirmed_ids_are_defaults_and_operator_routes_win(self):
        self.assertEqual({k: kie_client.KNOWN_IMAGE_ROUTES[k] for k in ("gpt_image", "grok_image", "banana3")},
                         {"banana3": "nano-banana-3", "gpt_image": "gpt-image-2-text-to-image", "grok_image": "grok-imagine-image-2-0/text-to-image"})
        self.assertEqual(kie_client.KNOWN_IMAGE_ROUTES["gemini_image"], "nano-banana-2")   # the slot IS Nano Banana 2 (7750e29): its Kie twin is a confirmed default
        with mock.patch.dict(os.environ, {"KIE_MEDIA_MODELS": '{"gpt_image":"custom/id"}', "KIE_API_KEY": "k"}):
            self.assertEqual(kie_client.media_route("gpt_image"), "custom/id")
            self.assertEqual(kie_client.media_route("grok_image"), "grok-imagine-image-2-0/text-to-image")
            self.assertEqual(kie_client.configured_routes(), {"gpt_image": "custom/id"})
        with mock.patch.dict(os.environ, {"KIE_API_KEY": ""}, clear=False):
            self.assertIsNone(kie_client.media_route("grok_image"))   # no Kie key: nothing is routed there

    def test_from_prices_are_not_flat_and_verified_costs_win(self):
        import provider_prices
        page = "<table><tr><td>Suno</td><td>from $0.002 per request</td></tr><tr><td>x</td><td>from $0.03 per request</td></tr></table>"
        self.assertEqual(provider_prices.parse_kie_pricing(page), {})   # "from" is a floor, never a flat price
        from models_catalog import ALL
        with mock.patch.dict(os.environ, {"KIE_API_KEY": "k", "KIE_MEDIA_MODELS": ""}):
            name, usd = provider_prices.kie_row(ALL["banana3"], {"nano banana 3": "0.5"})
            self.assertEqual((name, usd), ("verified:nano-banana-3", Decimal("0.02")))
        with mock.patch.dict(os.environ, {"KIE_API_KEY": "k", "KIE_MEDIA_MODELS": '{"banana3":"custom/id"}'}):
            self.assertNotEqual(provider_prices.kie_row(ALL["banana3"], {})[0], "verified:custom/id")

    def test_payloads_follow_each_documented_schema(self):
        # live /schema 2026-12-18: aspect_ratio is required (no 4:5), the default size is the dearer 2K -> the priced 1.5K tier is always sent
        self.assertEqual(kie_client.image_payload("seedream/5-5-text-to-image", "кот", "4:5", "2K"), {"prompt": "кот", "aspect_ratio": "3:4", "size": "1.5K", "output_format": "png"})
        self.assertEqual(kie_client.image_payload("nano-banana-2", "кот", "16:9", "2K"),
                         {"prompt": "кот", "output_format": "png", "resolution": "2K", "aspect_ratio": "16:9"})
        self.assertEqual(kie_client.image_payload("gpt-image-2-text-to-image", "кот", "auto"), {"prompt": "кот", "aspect_ratio": "auto", "resolution": "1K"})
        self.assertEqual(kie_client.image_payload("gpt-image-2-text-to-image", "кот", "4:5", "2K")["aspect_ratio"], "4:5")
        self.assertEqual(kie_client.image_payload("grok-imagine-image-2-0/text-to-image", "кот", "auto"), {"prompt": "кот", "aspect_ratio": "1:1"})
        self.assertEqual(kie_client.image_payload("grok-imagine-image-2-0/text-to-image", "кот", "4:5")["aspect_ratio"], "2:3")


class PhotoEditSettingTests(unittest.TestCase):
    def tearDown(self):
        import models_catalog as mc
        mc.set_edit_conf({})

    def test_admin_setting_limits_tiers_and_default(self):
        import models_catalog as mc
        self.assertTrue(all(mc.edit_tier_enabled(t) for t in mc.EDIT_TIERS))
        mc.set_edit_conf({"enabled": ["banana3", "quality", "bogus"], "default": "banana3"})
        self.assertFalse(mc.edit_tier_enabled("speed"))
        self.assertEqual((mc.default_edit_tier(), mc.edit_conf()["enabled"]), ("banana3", ["banana3", "quality"]))
        mc.set_edit_conf({"enabled": ["quality"], "default": "speed"})   # a default outside the enabled list is ignored
        self.assertEqual(mc.default_edit_tier(), "quality")
        mc.set_edit_conf({"enabled": []})   # an empty list never switches the editor off
        self.assertTrue(mc.edit_tier_enabled("speed"))


class CoverTests(unittest.TestCase):
    def test_sample_limits(self):
        self.assertEqual(mini_app.check_cover_sample(wav(10))[1], "audio/wav")
        self.assertEqual(mini_app.check_cover_sample(mp3(60))[1], "audio/mpeg")
        for bad, why in ((wav(150), "too long"), (wav(1), "too short"), (mp3(200), "too long mp3"), (b"RIFFxxxxWAVE" + b"\x00" * 40000, "broken wav"),
                         (b"not audio" * 5000, "not audio"), (b"\x00" * 100, "tiny")):
            with self.assertRaises(mini_app.FormError, msg=why):
                mini_app.check_cover_sample(bad)
        with self.assertRaises(mini_app.FormError):
            mini_app.check_cover_sample(b"ID3\x04\x00\x00\x00\x00\x00\x00" + b"\x00" * 21 * 1024 * 1024)   # over 20 MB

    def test_the_clone_limit_stays_5_mb(self):
        with self.assertRaises(mini_app.FormError):
            mini_app.check_voice_sample(b"RIFF" + b"\x00" * 4 + b"WAVE" + b"\x00" * (6 * 1024 * 1024))

    def form(self, **over):
        return {"action": "generate", "model": "suno", "request_id": "req-12345678", "prompt": "поп, женский вокал", **over}

    def test_form_accepts_one_recording_for_suno_only(self):
        out = mini_app.validate_form(self.form(), [], browser=True, samples=[wav(10)])
        self.assertEqual(out["sample"][1], "audio/wav")
        for bad in (dict(samples=[wav(10), wav(10)]), dict(samples=[wav(200)]), dict(samples=[wav(10)], fields={"voice": "x"})):
            with self.assertRaises(mini_app.FormError):
                mini_app.validate_form(self.form(**bad.get("fields", {})), [], browser=True, samples=bad["samples"])
        with self.assertRaises(mini_app.FormError):   # not Suno / not the browser
            mini_app.validate_form(self.form(model="ace_step"), [], browser=True, samples=[wav(10)])
        with self.assertRaises(mini_app.FormError):
            mini_app.validate_form(self.form(), [], browser=False, samples=[wav(10)])
        self.assertNotIn("sample", mini_app.validate_form(self.form(), [], browser=True))

    def test_cover_body_and_only_suno_takes_it(self):
        body = music_provider.suno_cover_body("поп", "", "https://gptstudioai.ru/api/public/job-input/x")
        self.assertEqual((body["customMode"], body["instrumental"], body["uploadUrl"].startswith("https://")), (False, False, True))
        custom = music_provider.suno_cover_body("поп", "Куплет 1", "https://gptstudioai.ru/x")
        self.assertEqual((custom["customMode"], custom["prompt"], custom["style"], bool(custom["title"])), (True, "Куплет 1", "поп", True))
        with self.assertRaises(AIError):
            music_provider.suno_cover_body("поп", "", "http://insecure/x")
        with self.assertRaises(AIError):
            asyncio.run(music_provider.generate_music("поп", "", "ace_step", cover_url="https://x/y"))

    def test_signed_links(self):
        with mock.patch.dict(os.environ, {"WEB_SESSION_SECRET": "s" * 40, "WEB_BASE_URL": "https://example.test/"}):
            token = signed_input.sign("a/b.bin", now=1000)
            self.assertEqual(signed_input.verify(token, now=1100), "a/b.bin")
            self.assertIsNone(signed_input.verify(token, now=1000 + signed_input.TTL_SECONDS + 1))   # expired
            head, key, mac = token.split(".")
            for forged in (f"{head}.{key}.{'0' * len(mac)}", f"{int(head) + 999}.{key}.{mac}", f"{head}.{key}x.{mac}", "junk", ""):
                self.assertIsNone(signed_input.verify(forged, now=1100), forged)
            self.assertTrue(signed_input.url("a/b.bin").startswith("https://example.test/api/public/job-input/"))
        with mock.patch.dict(os.environ, {"WEB_SESSION_SECRET": "short"}):   # no usable secret: no links at all
            self.assertIsNone(signed_input.sign("a"))
            self.assertIsNone(signed_input.url("a"))


class CoverJobTests(JobCase):
    async def test_cover_job_passes_a_signed_link_and_deletes_the_recording(self):
        seen = {}

        async def music(prompt, lyrics, duration=None, model="suno", cover_url=None, on_request=None, resume=None, to_disk=False):
            seen["cover_url"] = cover_url
            return SimpleNamespace(data=b"ID3" + b"\x00" * 64, filename="t.mp3", api_usd=None, title="", lyrics="", cover=None, extra=())
        self.backend.music = music
        self.backend.quote = lambda spec, **kw: _q(spec)
        import aiohttp
        fd = self.form(model="suno", prompt="поп")
        fd.add_field("sample", wav(10), filename="v.wav", content_type="audio/wav")
        with mock.patch.dict(os.environ, {"WEB_SESSION_SECRET": "s" * 40, "KIE_API_KEY": "k"}):
            response = await self.post(fd)
            self.assertEqual(response.status, 202, await response.text())
            await self.settle()
        self.assertTrue(seen["cover_url"].startswith("https://"))
        self.assertIn("/api/public/job-input/", seen["cover_url"])
        stored_inputs = [f for _, _, files in os.walk(self.tmp.name) for f in files]
        self.assertEqual(len(stored_inputs), 1)   # only the result track remains: the uploaded recording was deleted
        self.assertTrue(all(j["status"] == "succeeded" for j in self.db.by_id.values()))


async def _q(spec):
    return SimpleNamespace(available=True, credits=7, model=spec.model, api_usd=Decimal("0.01"), live_rates=False)


if __name__ == "__main__":
    unittest.main()
