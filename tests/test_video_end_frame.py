"""Video start / end frame: capability flags, per-slot form validation and provider payloads (no network, no paid calls)."""
import base64
import io
import unittest

import ai_provider
import fal_client
import mini_app
import models_catalog as mc

PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==")
GIF = b"GIF89a" + b"\x00" * 20


def spec(key):
    return next(s for s in mc.CATALOG if s.key == key)


class Capabilities(unittest.TestCase):
    def test_flags(self):
        self.assertEqual(spec("seedance_flash").inputs, ("start_frame", "end_frame", *mc.REF_MEDIA_SLOTS))   # + reference media: see test_video_references
        self.assertEqual(spec("kling4_5").inputs, ("start_frame", "end_frame"))
        self.assertEqual(spec("runway45").inputs, ("start_frame",))
        self.assertEqual(spec("grok_video_lite").inputs, ("start_frame",))
        self.assertEqual(spec("kling_5").inputs, ("start_frame",))
        self.assertEqual(spec("wan3").inputs, ())   # Kie: text-to-video only
        self.assertEqual(spec("flux_dev").inputs if any(s.key == "flux_dev" for s in mc.CATALOG) else (), ())


class FormValidation(unittest.TestCase):
    def form(self, model, images, **extra):
        return mini_app.validate_form({"action": "generate", "model": model, "prompt": "p", "request_id": "req-12345678", **extra}, images, browser=True)

    def test_two_frames_ok(self):
        out = self.form("seedance_flash", [PNG, PNG])
        self.assertEqual(len(out["images"]), 2)

    def test_unsupported_slot(self):
        with self.assertRaisesRegex(mini_app.FormError, "последний кадр"):
            self.form("runway45", [PNG, PNG])

    def test_wrong_mime(self):
        with self.assertRaisesRegex(mini_app.FormError, "JPG, PNG"):
            self.form("seedance_flash", [PNG, GIF])

    def test_three_images_rejected(self):
        with self.assertRaisesRegex(mini_app.FormError, "Фото принимает"):
            self.form("seedance_flash", [PNG, PNG, PNG])


class Payloads(unittest.TestCase):
    def test_openrouter_frames(self):
        body = ai_provider.video_request_body("bytedance/seedance-2.5", "p", 5, "480p", (PNG, "image/png"), last_frame=(PNG, "image/png"))
        self.assertEqual([f["frame_type"] for f in body["frame_images"]], ["first_frame", "last_frame"])

    def test_end_frame_needs_start(self):
        with self.assertRaises(ai_provider.AIError):
            ai_provider.video_request_body("bytedance/seedance-2.5", "p", 5, "480p", None, last_frame=(PNG, "image/png"))
        with self.assertRaises(ai_provider.AIError):
            fal_client.kling4_request("p", 5, "720p", None, "16:9", (PNG, "image/png"))

    def test_oversize_end_frame(self):
        with self.assertRaises(ai_provider.AIError):
            ai_provider.video_request_body("bytedance/seedance-2.5", "p", 5, "480p", (PNG, "image/png"), last_frame=(b"x" * (ai_provider.MAX_IMAGE + 1), "image/png"))

    def test_fal_end_image(self):
        endpoint, body = fal_client.kling4_request("p", 5, "720p", (PNG, "image/png"), "16:9", (PNG, "image/png"))
        self.assertIn("end_image_url", body)
        self.assertEqual(endpoint, fal_client.KLING4_I2V)


if __name__ == "__main__":
    unittest.main()
