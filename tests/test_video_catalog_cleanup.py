import unittest
from decimal import Decimal

import fal_client
import kie_client
import models_catalog as mc
import web_jobs


class VideoCatalogCleanup(unittest.TestCase):
    def test_badges_and_hidden_slots(self):
        for s in mc.CATALOG:
            if s.kind == "video":
                self.assertEqual((s.recommended, s.is_new), (s.title in mc.VIDEO_HIT, s.title in mc.VIDEO_NEW), s.key)
        self.assertTrue(mc.ALL["kling_5"].hidden and mc.ALL["kling_10"].hidden)

    def test_omni_price_counts_input_video(self):
        s = mc.ALL["kling4omni_5"]
        self.assertEqual(mc.omni_usd(s, 0), Decimal("0.7125"))
        self.assertEqual(mc.omni_usd(s, 2), Decimal("0.085") * 10)    # never less than 2 x output
        self.assertEqual(mc.omni_usd(s, 15), Decimal("0.085") * 20)   # input + output

    def test_omni_payload_mentions_materials(self):
        body = kie_client.omni_payload("dance", 5, "720p", "https://a/i.png", "https://a/v.mp4")
        self.assertEqual(body["prompt"], "dance @image_1 @video_1")
        self.assertEqual((body["image_urls"], body["video_urls"]), (["https://a/i.png"], ["https://a/v.mp4"]))
        self.assertNotIn("image_urls", kie_client.omni_payload("x", 5, "720p"))

    def test_flux31_tolerance_and_checker_message(self):
        _, body = fal_client.image_request("blackforestlabs/flux-3.1/text-to-image", "GPT poster")
        self.assertEqual(body["safety_tolerance"], 4)
        error = fal_client._raw_error("x", "fal submit HTTP 422: flagged by a content checker", 422)
        self.assertEqual(web_jobs.classify_error(error)[0], web_jobs.ERROR_CONTENT_CHECKER)


if __name__ == "__main__":
    unittest.main()
