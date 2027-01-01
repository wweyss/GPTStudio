"""Видео: слоты качества (480p…4K), соотношение сторон и звук (без сети, без платных вызовов)."""
import unittest
from decimal import Decimal

import ai_provider
import fal_client
import kie_client
import mini_app
import models_catalog as mc

PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 32
FORM = {"action": "generate", "request_id": "r" * 16, "prompt": "кот", "model": "pixverse7_5"}
RATE = {"kling4": {"720p": "0.157", "1080p": "0.235", "4k": "0.549"}, "grok15": {"480p": "0.08", "720p": "0.14", "1080p": "0.25"},
        "groklite": {"480p": "0.02", "720p": "0.03", "1080p": "0.14"}, "kling45p": {"480p": "0.044", "1080p": "0.177"},
        "pixverse7": {"480p": "0.036", "720p": "0.071", "1080p": "0.142", "2K": "0.267"}}


class TierSlotTests(unittest.TestCase):
    def test_every_slot_is_its_verified_rate_times_duration_and_tiers_are_unique(self):
        for group, tiers in RATE.items():
            slots = [s for s in mc.ALL.values() if s.kind == "video" and s.group == group]
            self.assertEqual({s.resolution for s in slots}, set(tiers), group)
            self.assertEqual(len({(s.resolution, s.duration) for s in slots}), len(slots), group)
            for s in slots:
                self.assertAlmostEqual(float(s.fallback_usd), float(Decimal(tiers[s.resolution]) * s.duration), places=2, msg=s.key)

    def test_group_members_share_model_title_and_provider(self):
        for group in RATE:
            slots = [s for s in mc.ALL.values() if s.group == group]
            self.assertEqual(len({(s.model, s.title, s.provider) for s in slots}), 1, group)

    def test_only_pixverse_may_be_muted(self):
        self.assertEqual({s.group for s in mc.ALL.values() if s.audio_toggle}, {"pixverse7", "wan3", "wan", "seedance", "seedanceflash", "seedance26", "seedance26flash", "seedance20mini", "seedance20fast", "happyhorse"})   # free sound only (HappyWan: same per-second price with or without sound; Seedance: OpenRouter video_tokens == video_tokens_without_audio)


class WanVeoSlotTests(unittest.TestCase):
    def test_wan3_kie_tiers_price_is_rate_times_five_seconds(self):
        slots = {s.resolution: s for s in mc.ALL.values() if s.group == "wan3"}
        self.assertEqual({r: s.fallback_usd for r, s in slots.items()}, {"480p": Decimal("0.20"), "720p": Decimal("0.40"), "1080p": Decimal("0.80")})
        self.assertTrue(all(s.provider == "kie" and s.audio_toggle and s.model == "wan/3-0-video" for s in slots.values()))
        self.assertTrue(all(kie_client.KNOWN_KIE_ROUTES[s.key] == "wan/3-0-video" for s in slots.values()))

    def test_veo_every_tier_has_a_sound_twin_priced_by_its_own_rate(self):
        rates = {"veo31": {("1080p", True): "0.40", ("1080p", False): "0.20", ("4K", True): "0.60", ("4K", False): "0.40"},
                 "veo31fast": {("720p", True): "0.10", ("720p", False): "0.08", ("1080p", True): "0.12", ("1080p", False): "0.10", ("4K", True): "0.30", ("4K", False): "0.25"},
                 "veolite": {("720p", True): "0.05", ("720p", False): "0.03", ("1080p", True): "0.08", ("1080p", False): "0.05"}}
        for group, want in rates.items():
            got = {(s.resolution, s.audio): s.fallback_usd / s.duration for s in mc.ALL.values() if s.group == group}
            self.assertEqual(got, {k: Decimal(v) for k, v in want.items()}, group)
            self.assertFalse(any(s.audio_toggle for s in mc.ALL.values() if s.group == group))

    def test_veo_body_asks_for_the_priced_sound_only(self):
        for key, audio in (("veo31_4k_m", False), ("veo31_4k_a", True)):
            s = mc.ALL[key]
            body = ai_provider.video_request_body(s.model, "x", s.duration, s.resolution, None, s.audio)
            self.assertEqual((body["generate_audio"], body["resolution"]), (audio, "4K"))


class StorefrontTests(unittest.IsolatedAsyncioTestCase):
    async def test_catalog_items_expose_tier_and_sound(self):
        items = {i["key"]: i for i in await mc.storefront()}
        self.assertEqual(items["pixverse7_5_2k"]["res"], "2K")
        self.assertEqual((items["pixverse7_5"]["audio"], items["pixverse7_5"]["audio_toggle"]), (True, True))
        self.assertTrue(items["grok_video15"]["audio"])
        self.assertNotIn("audio_toggle", items["grok_video15"])
        self.assertFalse(items["kling4_5"]["audio"])
        self.assertEqual({items[k]["group"] for k in ("kling4_5", "kling4_10_4k")}, {"kling4"})


class RatioTests(unittest.TestCase):
    def test_video_ratio_is_validated_and_kept_with_a_start_frame(self):
        self.assertEqual(mini_app.validate_form({**FORM, "ratio": "9:16"}, [], browser=True)["ratio"], "9:16")
        for bad in ("4:5", "auto", "9:16 "):
            with self.assertRaises(mini_app.FormError):
                mini_app.validate_form({**FORM, "ratio": bad}, [], browser=True)
        framed = mini_app.validate_form({**FORM, "model": "kling4_5", "ratio": "9:16"}, [PNG], browser=True)
        self.assertEqual(framed["ratio"], "9:16")   # a 4:3 photo may still be asked for 9:16
        self.assertNotIn("ratio", mini_app.validate_form({**FORM, "model": "kling4_5"}, [PNG], browser=True))

    def test_payloads_carry_the_ratio_where_the_schema_has_it(self):
        self.assertEqual(kie_client.video_payload("pixverse-v7/text-to-video", "x", 5, "2K", True, "9:16")["aspect_ratio"], "9:16")
        self.assertEqual(kie_client.video_payload("wan/3-0-video", "x", 5, "480p", False, "1:1")["aspect_ratio"], "1:1")
        self.assertEqual(kie_client.video_payload("kling-4.5-preview/text-to-video", "x", 5, "480p", True, "9:16")["aspect_ratio"], "9:16")
        self.assertEqual(kie_client.video_payload("kling-4.5-preview/text-to-video", "x", 5, "480p", True)["aspect_ratio"], "auto")
        self.assertEqual(fal_client.kling4_request("x", 5, "4k", None, "1:1")[1]["aspect_ratio"], "1:1")
        self.assertEqual(fal_client.kling4_request("x", 5, "1080p", None, "bad")[1]["aspect_ratio"], "16:9")
        self.assertNotIn("aspect_ratio", fal_client.kling4_request("x", 5, "1080p", (PNG, "image/png"), "9:16")[1])

    def test_openrouter_gets_a_framing_hint_only_in_the_outbound_prompt(self):
        body = ai_provider.video_request_body("alibaba/happywan", "кот", 5, "480p", None, False, "9:16")
        self.assertEqual((body["prompt"], body["aspect_ratio"]), ("кот", "9:16"))   # listed ratio: native field, no hint
        hint = ai_provider.video_request_body("google/veo-3.1-lite", "кот", 4, "720p", None, False, "1:1")   # not listed: hint only
        self.assertEqual(hint["prompt"], "кот, square 1:1 framing")
        self.assertNotIn("aspect_ratio", hint)
        self.assertEqual(ai_provider.video_request_body("alibaba/happywan", "кот", 5, "480p")["prompt"], "кот")
        self.assertEqual(ai_provider.video_request_body("alibaba/happywan", "кот", 5, "480p", (PNG, "image/png"), False, "9:16")["prompt"], "кот")
        long = "я" * 3995
        self.assertEqual(ai_provider.video_request_body("google/veo-3.1-lite", long, 4, "720p", None, False, "1:1")["prompt"], long)


class AudioTests(unittest.TestCase):
    def test_mute_is_accepted_only_for_free_sound_models(self):
        self.assertIs(mini_app.validate_form({**FORM, "audio": "0"}, [], browser=True)["audio"], False)
        self.assertNotIn("audio", mini_app.validate_form({**FORM, "audio": "1"}, [], browser=True))
        for model in ("grok_video15", "kling45p_5", "veo31", "kling4_5"):
            with self.assertRaises(mini_app.FormError):
                mini_app.validate_form({**FORM, "model": model, "audio": "0"}, [], browser=True)
        for model in ("wan", "seedance"):  # free-sound toggle: mute is accepted
            self.assertIs(mini_app.validate_form({**FORM, "model": model, "audio": "0"}, [], browser=True)["audio"], False)
        with self.assertRaises(mini_app.FormError):
            mini_app.validate_form({**FORM, "audio": "0"}, [], browser=False)

    def test_mute_reaches_the_kie_payload(self):
        self.assertFalse(kie_client.video_payload("pixverse-v7/text-to-video", "x", 5, "720p", False)["generate_audio_switch"])


if __name__ == "__main__":
    unittest.main()
