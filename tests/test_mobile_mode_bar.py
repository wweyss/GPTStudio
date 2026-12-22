import unittest
from pathlib import Path


class MobileModeBarTest(unittest.TestCase):
    def test_injected_script_does_not_override_mode_bar(self):
        # app.html owns the one-row scrollable mode bar; a runtime !important grid here once broke it
        js = (Path(__file__).parent.parent / "docs/gs-studio.js").read_text(encoding="utf-8")
        self.assertNotIn(".umodes", js)


if __name__ == "__main__":
    unittest.main()
