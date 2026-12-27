import unittest
from types import SimpleNamespace
from main import checked_enhancement, AIError


class EnhancementCompletion(unittest.TestCase):
    def test_finish(self):
        for reason in ("length", "content_filter", "error"):
            with self.assertRaises(AIError):
                checked_enhancement(SimpleNamespace(text="partial", finish_reason=reason))
        checked_enhancement(SimpleNamespace(text="ok", finish_reason="stop"))
        with self.assertRaises(AIError):
            checked_enhancement(SimpleNamespace(text="😀" * 501, finish_reason="stop"))
