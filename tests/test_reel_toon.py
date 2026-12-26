import json
import os
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import make_reel_demo_manifest as mk  # noqa: E402


class ToonSetTests(unittest.TestCase):
    def test_manifest_has_separate_toon_set(self):
        with tempfile.TemporaryDirectory() as d:
            for n in ("f1.webp", "f2.webp", "f3.webp", "t_f1.webp", "t_f2.webp", "t_f3.webp", "t_cut.webp", "t_cut.mp4"):
                open(os.path.join(d, n), "wb").write(b"x")
            json.dump({"toon": {"idea": "Мульт", "cut": {"subtitle": "Ура", "meta": "17 сек"}}}, open(os.path.join(d, "index.json"), "w", encoding="utf-8"), ensure_ascii=False)
            manifest, problems = mk.build_manifest(d)
        self.assertEqual(problems, [])
        self.assertEqual(manifest["frames"], ["f1.webp", "f2.webp", "f3.webp"])
        self.assertEqual(manifest["toon"]["frames"], ["t_f1.webp", "t_f2.webp", "t_f3.webp"])
        self.assertEqual(manifest["toon"]["cut"], {"poster": "t_cut.webp", "video": "t_cut.mp4", "subtitle": "Ура", "meta": "17 сек"})
        self.assertEqual(manifest["toon"]["idea"], "Мульт")

    def test_partial_toon_frames_are_reported(self):
        with tempfile.TemporaryDirectory() as d:
            open(os.path.join(d, "t_f1.webp"), "wb").write(b"x")
            manifest, problems = mk.build_manifest(d)
        self.assertNotIn("toon", manifest)
        self.assertTrue(any("t_f1" in p for p in problems))

    def test_generator_dry_run_has_no_spend(self):
        for name, usd in (("cine", "4.32"), ("toon", "2.07")):
            out = subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "generate_reel_demo_assets.py"), "--dry-run", "--stage", "all", "--set", name],
                                 capture_output=True, text=True, encoding="utf-8", env={**os.environ, "PYTHONIOENCODING": "utf-8"}, check=True).stdout
            self.assertIn(usd, out)
            self.assertIn("ничего не отправлено", out)


if __name__ == "__main__":
    unittest.main()
