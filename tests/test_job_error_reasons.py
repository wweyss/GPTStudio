import asyncio
import unittest

import web_jobs as wj
import web_platform as wp
from ai_provider import AIError, TransientError


class ErrorReasonTests(unittest.TestCase):
    def test_mapping(self):
        safety = AIError("x"); safety.raw = "fal FAILED: content_policy_violation"
        ref = AIError("Фото слишком большое или в неподдерживаемом формате.")
        cases = [(safety, wj.ERROR_SAFETY), (ref, wj.ERROR_REFERENCE), (TransientError("Сервис генерации перегружен."), wj.ERROR_OVERLOAD),
                 (asyncio.TimeoutError(), wj.ERROR_OVERLOAD), (AIError("Не удалось выполнить генерацию."), wj.SAFE_ERROR)]
        for exc, expected in cases:
            user, raw = wj.classify_error(exc)
            self.assertEqual(user, expected)
            self.assertNotIn("Кредит", user)
            self.assertIn("монетки", user)
            self.assertTrue(raw)

    def test_empty_image_reply_is_not_blamed_on_the_photo(self):
        empty = AIError("Сервис не вернул изображение. Попробуй позже."); empty.empty = True
        empty.raw = "HTTP 200: provider returned no image"
        user, raw = wj.classify_error(empty)
        self.assertEqual(user, wj.ERROR_EMPTY_IMAGE)
        self.assertNotEqual(user, wj.ERROR_REFERENCE)
        self.assertIn("монетки", user)
        self.assertIn("no image", raw)

    def test_video_content_filter(self):
        for reason in ("content may have been filtered", "Video generation completed with no output"):
            exc = AIError("x"); exc.raw = reason
            self.assertEqual(wj.classify_error(exc)[0], wj.ERROR_SAFETY, reason)

    def test_raw_stays_server_side(self):
        safety = AIError("x"); safety.raw = "nsfw secret-ish provider detail"
        stored = wj.pack_error(*wj.classify_error(safety))
        self.assertIn("secret-ish provider detail", wj.split_error(stored)[1])
        self.assertEqual(wp._public_error(stored), wj.ERROR_SAFETY)

    def test_legacy_text_replaced(self):
        self.assertEqual(wp._public_error("Не удалось выполнить запрос. Кредиты возвращены."), wj.SAFE_ERROR)
        self.assertEqual(wp._public_error(None), wj.SAFE_ERROR)


if __name__ == "__main__":
    unittest.main()
