import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

import make_reel_demo_manifest as mk  # noqa: E402
from mini_app import build_web_app  # noqa: E402


def touch(directory, name, size=10):
    with open(os.path.join(directory, name), "wb") as f:
        f.write(b"x" * size)


class ReelDemoRouteTests(unittest.IsolatedAsyncioTestCase):
    async def test_serves_only_valid_names(self):
        from aiohttp.test_utils import TestClient, TestServer
        with tempfile.TemporaryDirectory() as root:
            demo = os.path.join(root, "static", "reel-demos")
            os.makedirs(demo)
            touch(demo, "cut.mp4")
            touch(demo, "f1.webp")
            touch(demo, "notes.txt")
            with open(os.path.join(demo, "index.json"), "w") as f:
                f.write("{}")
            async with TestClient(TestServer(build_web_app("1:test", None, root=root))) as client:
                r = await client.get("/static/reel-demos/cut.mp4")
                self.assertEqual((r.status, r.headers["Content-Type"]), (200, "video/mp4"))
                self.assertEqual(r.headers["X-Content-Type-Options"], "nosniff")
                self.assertEqual((await client.get("/static/reel-demos/f1.webp")).headers["Content-Type"], "image/webp")
                self.assertEqual((await client.get("/static/reel-demos/index.json")).status, 200)
                for bad in ("notes.txt", "missing.mp4", "F1.webp", "..%2Fsecret.mp4", "a.b.mp4"):
                    self.assertEqual((await client.get("/static/reel-demos/" + bad)).status, 404, bad)


class ManifestTests(unittest.TestCase):
    def test_empty_folder_gives_empty_manifest(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(mk.build_manifest(d), ({}, []))

    def test_full_set(self):
        with tempfile.TemporaryDirectory() as d:
            for n in ("f1.webp", "f2.jpg", "f3.png", "motion.mp4", "motion.webp", "cut.mp4", "cut.png"):
                touch(d, n)
            m, problems = mk.build_manifest(d)
            self.assertEqual(problems, [])
            self.assertEqual(m["frames"], ["f1.webp", "f2.jpg", "f3.png"])
            self.assertEqual(m["motion"], {"poster": "motion.webp", "video": "motion.mp4"})
            self.assertEqual(m["cut"], {"poster": "cut.png", "video": "cut.mp4"})

    def test_big_mp4_bad_name_and_partial_frames_are_reported(self):
        with tempfile.TemporaryDirectory() as d:
            touch(d, "cut.mp4", mk.MAX_MP4 + 1)
            touch(d, "Bad Name.mp4")
            touch(d, "f1.webp")
            m, problems = mk.build_manifest(d)
            text = " ".join(problems)
            self.assertIn("cut.mp4", text)
            self.assertIn("Bad Name.mp4", text)
            self.assertIn("f1, f2, f3", text)
            self.assertNotIn("frames", m)

    def test_keeps_texts_and_main_writes_file(self):
        with tempfile.TemporaryDirectory() as d:
            touch(d, "cut.mp4")
            touch(d, "cut.webp")
            with open(os.path.join(d, "index.json"), "w", encoding="utf-8") as f:
                json.dump({"idea": "Идея", "cut": {"subtitle": "Привет"}}, f, ensure_ascii=False)
            self.assertEqual(mk.main(["--dir", d, "--dry-run"]), 0)
            self.assertEqual(mk.main(["--dir", d]), 0)
            out = json.load(open(os.path.join(d, "index.json"), encoding="utf-8"))
            self.assertEqual((out["idea"], out["cut"]["subtitle"], out["cut"]["video"]), ("Идея", "Привет", "cut.mp4"))

    def test_problems_block_writing(self):
        with tempfile.TemporaryDirectory() as d:
            touch(d, "cut.mp4", mk.MAX_MP4 + 1)
            self.assertEqual(mk.main(["--dir", d]), 1)
            self.assertFalse(os.path.exists(os.path.join(d, "index.json")))


if __name__ == "__main__":
    unittest.main()
