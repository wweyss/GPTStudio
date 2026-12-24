import base64
import os
import unittest
from unittest.mock import patch

import models_catalog as mc
from ai_provider import (AIConfig, AIError, edit_request_body, image_request_body, model_id, parse_image, proxy_url,
                         request_body, video_request_body)

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 16


def data_url(raw, mime="image/png"):
    return f"data:{mime};base64," + base64.b64encode(raw).decode()


class OpenRouterTests(unittest.TestCase):
    def config(self, **overrides):
        env = {"OPENROUTER_API_KEY": "test-not-a-real-key"}
        env.update(overrides)
        with patch.dict(os.environ, env, clear=True):
            return AIConfig.from_env()

    def test_no_key_means_no_ai(self):
        self.assertIsNone(self.config(OPENROUTER_API_KEY=""))

    def test_text_registry_rules(self):
        by = {s.key: s for s in mc.TEXT}
        self.assertEqual(set(by), {"primary", "haiku", "r1", "gpt4o", "astra", "qwen3", "qwen_max",
                          "deepseek_flash", "sonnet56", "sonnet5_5", "fable52", "opus56", "opus5_5", "sol62", "gemini4", "qwen4_max", "qwen4_fast", "grok43", "grok47", "codex", "sonar_web", "sonar_pro_web"})
        self.assertEqual(by["sonnet56"].model, "anthropic/claude-sonnet-5.6")
        self.assertNotIn("claude", by)                       # Sonnet 4.6 is gone: one Sonnet in the catalog
        self.assertEqual([s.key for s in mc.TEXT if "sonnet" in s.model], ["sonnet56", "sonnet5_5"])
        self.assertEqual(mc.text_spec("claude").key, "sonnet56")   # a stored legacy slot follows its successor
        self.assertEqual((mc.text_spec("sonnet55").key, mc.text_spec("opus55").key), ("sonnet56", "opus56"))
        self.assertTrue(by["sonnet56"].paid_only and by["gpt4o"].paid_only)
        for key in ("primary", "haiku"):
            self.assertFalse(by[key].paid_only)
            self.assertEqual(by[key].category, "mass_text")
        self.assertTrue(by["r1"].paid_only)   # DeepSeek R1 is a flagship-text (68%) model since V2.1
        self.assertEqual(by["r1"].category, "flagship_text")

    def test_text_body(self):
        body = request_body(self.config(), "deepseek/deepseek-chat", "fast", [], "hi")
        self.assertEqual(body["model"], "deepseek/deepseek-chat")
        self.assertEqual(body["usage"], {"include": True})
        self.assertNotIn("provider", body)
        self.assertEqual(body["messages"][-1], {"role": "user", "content": "hi"})

    def test_providers_restrict_routing(self):
        body = request_body(self.config(OPENROUTER_PROVIDERS="anthropic"), mc.TEXT_BY_KEY["sonnet56"].model, "fast", [], "hi")
        self.assertEqual(body["provider"], {"only": ["anthropic"], "allow_fallbacks": False})

    def test_model_id_validation(self):
        self.assertEqual(model_id(" a/b "), "a/b")
        with self.assertRaises(ValueError):
            model_id("not a model")

    def test_proxy_from_env(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertIsNone(proxy_url())
        with patch.dict(os.environ, {"HTTPS_PROXY": "http://xray-client:1081"}, clear=True):
            self.assertEqual(proxy_url(), "http://xray-client:1081")
        with patch.dict(os.environ, {"HTTPS_PROXY": "ftp://x"}, clear=True):
            with self.assertRaises(ValueError):
                proxy_url()

    def test_image_body(self):
        body = image_request_body("google/gemini-2.5-flash-image", " cat ", "16:9")
        self.assertEqual(body["modalities"], ["image", "text"])
        self.assertEqual(body["image_config"], {"aspect_ratio": "16:9"})
        self.assertEqual(body["messages"][0]["content"], "cat")
        self.assertEqual(image_request_body("black-forest-labs/flux.1-schnell", "cat")["modalities"], ["image"])
        with self.assertRaises(AIError):
            image_request_body("a/b", "")
        with self.assertRaises(AIError):
            image_request_body("a/b", "cat", "7:3")

    def test_edit_body_carries_photo_and_hidden_prompt(self):
        body = edit_request_body("google/gemini-2.5-flash-image", "SYSTEM", PNG, "image/png")
        parts = body["messages"][0]["content"]
        self.assertEqual(parts[0], {"type": "text", "text": "SYSTEM"})
        self.assertTrue(parts[1]["image_url"]["url"].startswith("data:image/png;base64,"))
        with self.assertRaises(AIError):
            edit_request_body("a/b", "x", b"", "image/png")
        with self.assertRaises(AIError):
            edit_request_body("a/b", "x", PNG, "image/gif")

    def test_video_body(self):
        self.assertEqual(video_request_body("alibaba/wan-2.1", " sea ", 5),
                         {"model": "alibaba/wan-2.1", "prompt": "sea", "duration": 5, "generate_audio": False})
        self.assertEqual(video_request_body("alibaba/wan-2.1", "sea", 5, "480p")["resolution"], "480p")
        with self.assertRaises(AIError):
            video_request_body("alibaba/wan-2.1", "")

    def test_video_body_first_frame(self):
        body = video_request_body("alibaba/wan-2.1", "sea", 5, "", (PNG, "image/png"))
        frame = body["frame_images"][0]
        self.assertEqual(frame["frame_type"], "first_frame")
        self.assertEqual(frame["image_url"]["url"], data_url(PNG))
        self.assertNotIn("frame_images", video_request_body("alibaba/wan-2.1", "sea", 5))

    def test_parse_image(self):
        payload = {"choices": [{"message": {"images": [{"image_url": {"url": data_url(PNG)}}]}}]}
        self.assertEqual(parse_image(payload).data, PNG)
        for bad in ({}, {"error": {"message": "x"}}, {"choices": [{"message": {"content": "no image"}}]},
                    {"choices": [{"message": {"images": [{"image_url": {"url": "https://evil/x.png"}}]}}]},
                    {"choices": [{"message": {"images": [{"image_url": {"url": data_url(b"not an image")}}]}}]}):
            with self.assertRaises(AIError):
                parse_image(bad)


if __name__ == "__main__":
    unittest.main()
