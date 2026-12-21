"""New Year seed script: offline plan/build (no network, no paid calls) and the importer accepting a video-model card with an MP4."""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))
import seed_newyear_trends as seed
import trend_import as ti
from test_admin_trends_refs import PNG

MP4 = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 64


class SeedNewYear(unittest.TestCase):
    def test_plan_and_build(self):
        with tempfile.TemporaryDirectory() as tmp:
            seed.ASSETS = tmp
            todo = seed.jobs(7)
            self.assertEqual(len(todo), 21)
            self.assertEqual(len({j["id"] for j in todo}), 21)
            self.assertGreater(seed.plan(todo, 85), 0)
            for job in todo:
                for f in job["files"]:
                    open(os.path.join(tmp, f), "wb").write(MP4 if f.endswith(".mp4") else PNG)
            self.assertEqual(seed.cost(todo[0]), 0)   # existing files are never paid for twice
            blob, items, skipped = seed.build(todo)
            self.assertEqual((len(items), skipped), (21, []))
            parsed, errors = ti.parse_items(ti.Package(blob, "x.zip"))
            self.assertEqual(errors, [])
            self.assertEqual(sorted({p["kind"] for p in parsed}), ["before_after", "image", "video"])
            self.assertFalse([p for p in parsed if p["disabled_reason"]])
            self.assertEqual(len([p for p in parsed if p["before"]]), 7)

    def test_video_model_still_blocked_without_mp4(self):
        self.assertTrue(ti.model_problem("wan", 0))
        self.assertEqual(ti.model_problem("wan", 0, allow_video=True), "")
        self.assertTrue(ti.model_problem("wan", 1, allow_video=True))


if __name__ == "__main__":
    unittest.main()
