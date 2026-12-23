import unittest
from ai_provider import video_request_body

VID = ("ref_video", "https://example.com/in.mp4")
IMG = ("ref_image", (b"\x89PNG\r\n\x1a\n" + b"0" * 64, "image/png"))


class SeedanceRefDuration(unittest.TestCase):
    def test_ref_video_sends_auto_duration(self):
        for m in ("bytedance/seedance-2.5", "bytedance/seedance-2.6", "bytedance/seedance-2.6-flash"):
            self.assertEqual(video_request_body(m, "go", 15, references=[VID])["duration"], -1, m)

    def test_without_ref_video_keeps_duration(self):
        for m in ("bytedance/seedance-2.5", "bytedance/seedance-2.6", "bytedance/seedance-2.6-flash"):
            self.assertEqual(video_request_body(m, "go", 10)["duration"], 10, m)
            self.assertEqual(video_request_body(m, "go", 10, references=[IMG])["duration"], 10, m)

    def test_other_models_unchanged(self):
        self.assertEqual(video_request_body("alibaba/wan-2.1", "go", 5, references=[VID])["duration"], 5)


if __name__ == "__main__":
    unittest.main()
