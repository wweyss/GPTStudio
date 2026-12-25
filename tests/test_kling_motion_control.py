"""Kling 2.6 Motion Control (Kie `kling-2.6/motion-control`): catalog slots and price per driving-clip second, form validation, Kie payload, backend
routing (no fallback, links only) and the job round-trip. No network, no paid calls."""
import asyncio
import os
import sys
import unittest
from decimal import Decimal
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.dirname(__file__))

import ai_provider
import kie_client
import main
import mini_app
import models_catalog as mc
from test_video_references import PNG, GIF, mp4, spec as cat_spec
from test_sprint6_jobs import JobCase
from test_video_references import playable_mp4

LINK = "https://gptstudioai.ru/api/public/job-input/token"


class Catalog(unittest.TestCase):
    def test_two_kie_only_slots_with_exactly_photo_and_clip(self):
        for key, res, rate in (("kling26mc_720", "720p", "0.06"), ("kling26mc_1080", "1080p", "0.09")):
            s = cat_spec(key)
            self.assertEqual((s.model, s.provider, s.resolution, s.group), ("kling-2.6/motion-control", "kie", res, "kling26mc"))
            self.assertEqual(s.inputs, ("ref_image", "ref_video"))   # no frames, no audio tile
            self.assertEqual(s.fallback_usd / s.duration, Decimal(rate))   # the verified per-second rate
            self.assertEqual(kie_client.KNOWN_KIE_ROUTES[key], "kling-2.6/motion-control")

    def test_no_other_model_gets_the_motion_inputs(self):
        for s in mc.CATALOG:
            if s.model not in (mc.MOTION_MODEL, mc.OMNI_MODEL) and s.provider != "vmodel":   # VModel face swap legitimately takes photo + clip too   # Omni Reference takes the same two slots, both optional
                self.assertNotEqual(s.inputs, mc.MOTION_INPUTS, s.key)


class Pricing(unittest.IsolatedAsyncioTestCase):
    async def usd(self, key, seconds):
        q = await mc.quote(cat_spec(key), catalog={}, cbr=Decimal(90), media={}, ref_seconds=seconds)
        return q.api_usd

    async def test_price_is_the_clip_length_times_the_rate(self):
        self.assertEqual(await self.usd("kling26mc_720", 10), Decimal("0.60"))
        self.assertEqual(await self.usd("kling26mc_1080", 10), Decimal("0.90"))
        self.assertEqual(await self.usd("kling26mc_720", 4.2), Decimal("0.30"))   # 4.2 s is billed as 5 s

    async def test_minimum_and_maximum_clip(self):
        self.assertEqual(await self.usd("kling26mc_720", 0), Decimal("0.18"))   # the catalog / «from» price = the 3 s minimum
        self.assertEqual(await self.usd("kling26mc_720", 99), Decimal("1.80"))   # never above 30 s

    async def test_longer_clips_cost_more_and_1080p_costs_more(self):
        a = (await mc.quote(cat_spec("kling26mc_720"), catalog={}, cbr=Decimal(90), media={}, ref_seconds=5)).credits
        b = (await mc.quote(cat_spec("kling26mc_720"), catalog={}, cbr=Decimal(90), media={}, ref_seconds=20)).credits
        c = (await mc.quote(cat_spec("kling26mc_1080"), catalog={}, cbr=Decimal(90), media={}, ref_seconds=5)).credits
        self.assertTrue(a < b and a < c)

    async def test_web_backend_quote_takes_ref_seconds(self):
        # the real backend behind web_jobs (not a mock): without ref_seconds in its signature the job failed with a 500 TypeError
        s = cat_spec("kling26mc_720")
        q = await main.WebBackend().quote(s, ref_seconds=11, uid=1)
        self.assertEqual(q.credits, (await mc.quote(s, uid=1, ref_seconds=11)).credits)
        self.assertGreater(q.credits, (await main.WebBackend().quote(s, ref_seconds=None)).credits)


def fields(model="kling26mc_720", **extra):
    return {"action": "generate", "model": model, "prompt": "p", "request_id": "req-12345678", **extra}


class Form(unittest.TestCase):
    def ok(self, refs, model="kling26mc_720", **extra):
        return mini_app.validate_form(fields(model, **extra), [], browser=True, refs=refs)

    def test_valid_request_uses_the_3_to_30_second_window(self):
        out = self.ok({"ref_image": PNG, "ref_video": mp4(25)})
        self.assertEqual(sorted(out["refs"]), ["ref_image", "ref_video"])
        self.assertAlmostEqual(out["refs"]["ref_video"][2], 25)

    def test_clip_length_limits(self):
        for seconds in (2, 31):
            with self.assertRaises(mini_app.FormError):
                self.ok({"ref_image": PNG, "ref_video": mp4(seconds)})

    def test_both_files_are_required(self):
        for refs in ({}, {"ref_image": PNG}, {"ref_video": mp4(5)}, {"ref_image": PNG, "ref_video": mp4(5), "ref_audio": b"x"}):
            with self.assertRaises(mini_app.FormError, msg=refs):
                self.ok(refs)

    def test_bad_files_and_frames_rejected(self):
        with self.assertRaises(mini_app.FormError):
            self.ok({"ref_image": GIF, "ref_video": mp4(5)})
        with self.assertRaises(mini_app.FormError):
            self.ok({"ref_image": PNG, "ref_video": b"\x00" * 64})
        with self.assertRaises(mini_app.FormError):
            mini_app.validate_form(fields(), [PNG], browser=True, refs={"ref_image": PNG, "ref_video": mp4(5)})
        with self.assertRaises(mini_app.FormError):
            mini_app.validate_form(fields(), [PNG], browser=True)   # a start frame without references

    def test_duration_field_and_telegram_rejected(self):
        with self.assertRaises(mini_app.FormError):
            self.ok({"ref_image": PNG, "ref_video": mp4(5)}, duration="10")
        with self.assertRaises(mini_app.FormError):
            mini_app.validate_form(fields(), [], browser=False, refs={"ref_image": PNG, "ref_video": mp4(5)})

    def test_other_models_keep_the_2_to_30_second_window(self):
        with self.assertRaises(mini_app.FormError):
            mini_app.validate_form(fields("seedance_flash"), [], browser=True, refs={"ref_video": mp4(31)})
        self.assertIn("ref_video", mini_app.validate_form(fields("seedance_flash"), [], browser=True, refs={"ref_video": mp4(10)})["refs"])


class Payload(unittest.TestCase):
    def test_shape(self):
        self.assertEqual(kie_client.motion_payload("walk", "1080p", LINK + "1", LINK + "2"),
                         {"input_urls": [LINK + "1"], "video_urls": [LINK + "2"], "character_orientation": "video", "mode": "1080p", "prompt": "walk"})

    def test_prompt_optional_and_mode_default(self):
        out = kie_client.motion_payload("", "480p", LINK, LINK)
        self.assertNotIn("prompt", out)
        self.assertEqual(out["mode"], "720p")

    def test_links_are_required_and_must_be_https(self):
        for a, b in ((None, LINK), (LINK, None), ("http://x/y", LINK), ((b"x", "image/png"), LINK)):
            with self.assertRaises(ai_provider.AIError):
                kie_client.motion_payload("p", "720p", a, b)


class BackendRouting(unittest.IsolatedAsyncioTestCase):
    def backend(self):
        b = main.WebBackend.__new__(main.WebBackend)
        return b

    async def run_video(self, **kw):
        sent = {}

        async def run_media(slot, payload, label, **k):
            sent.update(slot=slot, payload=payload)
            return b"video"
        with mock.patch.object(kie_client, "run_media", run_media), mock.patch.object(kie_client, "enabled", lambda: True), mock.patch.object(main, "note_provider", lambda *a: None):
            out = await self.backend().video("kling-2.6/motion-control", "go", 5, "1080p", **kw)
        return out, sent

    async def test_slot_and_payload_go_to_kie_only(self):
        out, sent = await self.run_video(references=[("ref_image", LINK + "i"), ("ref_video", LINK + "v")])
        self.assertEqual(sent["slot"], "kling26mc_1080")
        self.assertEqual(sent["payload"]["input_urls"], [LINK + "i"])
        self.assertEqual(sent["payload"]["video_urls"], [LINK + "v"])
        self.assertEqual(sent["payload"]["mode"], "1080p")

    async def test_missing_or_wrong_inputs_fail_without_a_provider_call(self):
        for kw in ({}, {"references": [("ref_video", LINK)]}, {"first_frame": (b"x", "image/png"), "references": [("ref_image", LINK), ("ref_video", LINK)]},
                   {"references": [("ref_image", (b"x", "image/png")), ("ref_video", LINK)]}):
            with self.assertRaises(ai_provider.AIError, msg=kw):
                await self.run_video(**kw)


class Jobs(JobCase):
    def setUp(self):
        self.env = mock.patch.dict(os.environ, {"WEB_SESSION_SECRET": "s" * 40, "WEB_BASE_URL": "https://example.test"})
        self.env.start()
        self.addCleanup(self.env.stop)

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.seen, self.quotes = {}, []

        async def video(model, prompt, duration, resolution, first_frame=None, last_frame=None, references=None, **kw):
            self.seen.update(references=references, first_frame=first_frame, resolution=resolution)
            return SimpleNamespace(data=b"\x00\x00\x00\x18ftypisom" + b"\x00" * 32, filename="v.mp4", api_usd=None)

        async def quote(spec, **kw):
            self.quotes.append(kw)
            return SimpleNamespace(available=True, credits=5 + 2 * kw.get("ref_seconds", 0), model=spec.model, api_usd=Decimal("0.01"), live_rates=False)
        self.backend.video, self.backend.quote = video, quote

    def motion_form(self, **parts):
        fd = self.form(model="kling26mc_720", prompt="танец")
        for name, (data, ctype) in parts.items():
            fd.add_field(name, data, filename="f", content_type=ctype)
        return fd

    async def test_photo_and_clip_reach_the_provider_as_signed_links_and_are_deleted(self):
        response = await self.post(self.motion_form(ref_image=(PNG, "image/png"), ref_video=(playable_mp4(12.4), "video/mp4")))
        self.assertEqual(response.status, 202, await response.text())
        await self.settle()
        self.assertEqual([r for r, _ in self.seen["references"]], ["ref_image", "ref_video"])
        self.assertTrue(all(isinstance(v, str) and "/api/public/job-input/" in v for _, v in self.seen["references"]))
        self.assertEqual(self.quotes[0]["ref_seconds"], 13)   # 12.4 s -> 13 s billed at acceptance and at execution
        self.assertEqual(self.quotes[-1]["ref_seconds"], 13)
        self.assertEqual(len([f for _, _, files in os.walk(self.tmp.name) for f in files]), 2)   # the result + the private copy of the reference clip kept for «Использовать со своим фото» (inputs themselves are deleted)

    async def test_incomplete_or_out_of_range_is_400_and_nothing_is_billed(self):
        before = len(self.db.by_id)
        for parts in ({"ref_image": (PNG, "image/png")}, {"ref_video": (mp4(5), "video/mp4")}, {},
                      {"ref_image": (PNG, "image/png"), "ref_video": (mp4(2), "video/mp4")}, {"ref_image": (PNG, "image/png"), "ref_video": (mp4(31), "video/mp4")}):
            self.assertEqual((await self.post(self.motion_form(**parts))).status, 400, parts)
        self.assertEqual(len(self.db.by_id), before)
        self.assertEqual(self.quotes, [])

    async def test_provider_failure_refunds_and_deletes_files(self):
        async def broken(*a, **kw):
            raise ai_provider.AIError("boom")
        self.backend.video = broken
        response = await self.post(self.motion_form(ref_image=(PNG, "image/png"), ref_video=(mp4(5), "video/mp4")))
        self.assertEqual(response.status, 202)
        await self.settle()
        self.assertTrue(all(j["status"] == "failed" for j in self.db.by_id.values()))
        self.assertEqual([f for _, _, files in os.walk(self.tmp.name) for f in files], [])


if __name__ == "__main__":
    unittest.main()


class MarginFloor(unittest.IsolatedAsyncioTestCase):
    async def test_long_clip_covers_observed_kie_cost_with_margin(self):
        """Production 2026-12-25: a run cost Kie $1.0143; the quote must cover it with >= 45% gross margin."""
        import pricing
        for key, seconds in (("kling26mc_720", 17), ("kling26mc_720", 30), ("kling26mc_1080", 17)):
            q = await mc.quote(cat_spec(key), catalog={}, cbr=Decimal(82), media={}, ref_seconds=seconds)
            real = Decimal("1.0143") * seconds / 17 if key.endswith("720") and seconds == 17 else q.api_usd
            nominal = Decimal(q.credits) * pricing.NET_RUB_PER_CREDIT
            gross = (nominal - real * Decimal(82)) / nominal
            self.assertGreater(q.api_usd, Decimal("1.0") if seconds == 17 and key.endswith("720") else 0)
            self.assertGreaterEqual(gross, Decimal("0.45"), (key, seconds))
