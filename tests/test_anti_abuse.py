"""Anti-abuse: enhancer refunds, concurrency cap, hourly spend cap, global circuit breaker, input limits, photo checks.
In-memory DB and mocked providers only (paid APIs are never called)."""
import asyncio
import io
import unittest
from decimal import Decimal
from unittest import mock

import aiohttp
from PIL import Image

import anti_abuse as aa
import database
import mini_app
import web_auth as wa
from ai_provider import AIError
from test_prompt_enhance import EnhanceCase
from test_sprint6_jobs import JobCase, REAL_PNG


def png(width, height):
    out = io.BytesIO()
    Image.new("RGB", (width, height), (10, 120, 200)).save(out, "PNG")
    return out.getvalue()


class EnhanceRefundTests(EnhanceCase):
    GOOD = {"prompt": "кот на крыше", "mode": "fast", "kind": "image"}

    async def run_enhance(self, enhancer):
        await self.login()
        self.platform.enhancer = enhancer
        with mock.patch("moderation.is_allowed", mock.AsyncMock(return_value=True)):
            return await self.post(self.GOOD)

    def assertRefunded(self, response):
        self.assertEqual(self.db.balance, 5)  # nothing was charged
        self.assertEqual([c[0] for c in self.db.calls], ["reserve", "refund"])

    async def test_provider_http_error_releases_reservation(self):
        async def enhancer(mode, kind, prompt):
            raise AIError("HTTP 502")
        r = await self.run_enhance(enhancer)
        self.assertEqual(r.status, 502)
        self.assertRefunded(r)

    async def test_empty_text_releases_reservation(self):
        async def enhancer(mode, kind, prompt):
            return "   ", "0", False, "m"
        r = await self.run_enhance(enhancer)
        self.assertEqual(r.status, 502)
        self.assertRefunded(r)

    async def test_timeout_releases_reservation(self):
        async def enhancer(mode, kind, prompt):
            await asyncio.sleep(10)
        self.platform.ENHANCE_TIMEOUT = 0.05
        r = await self.run_enhance(enhancer)
        self.assertEqual(r.status, 502)
        self.assertRefunded(r)

    async def test_failed_capture_releases_reservation(self):
        async def boom(*a, **k):
            raise RuntimeError("db down")
        self.db.capture_credits = boom
        r = await self.run_enhance(lambda m, k, p: self._ok())
        self.assertEqual(r.status, 502)
        self.assertRefunded(r)

    async def _ok(self):
        return "готово", "0.001", False, "m"

    async def test_success_still_captures_once(self):
        r = await self.run_enhance(lambda m, k, p: self._ok())
        self.assertEqual(r.status, 200)
        self.assertEqual([c[0] for c in self.db.calls], ["reserve", "capture"])

    async def test_hourly_cap_blocks_enhance_without_reserving(self):
        from database import BudgetExceeded

        async def refuse(*a, **kw):
            raise BudgetExceeded("limit")  # the atomic check inside the reserving transaction refused
        self.db.reserve_credits = refuse
        self.platform.guard = aa.AbuseGuard(self.db, user_cr_per_hour=300)
        r = await self.run_enhance(lambda m, k, p: self._ok())
        self.assertEqual(r.status, 429)
        self.assertEqual(self.db.calls, [])

    async def test_enhance_input_limit_is_4000(self):
        await self.login()
        self.assertEqual((await self.post({**self.GOOD, "prompt": "x" * 4001})).status, 400)


class GuardedJobCase(JobCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.spent, self.usd, self.alerts = 0, Decimal("0"), []

        async def spent(uid):
            return self.spent

        async def usd():
            return self.usd

        async def notify(text):
            self.alerts.append(text)
        self.db.user_spend_last_hour, self.db.global_api_usd_last_hour = spent, usd
        self.now = [0.0]
        self.guard = aa.AbuseGuard(self.db, user_cr_per_hour=300, global_usd_per_hour=10.0, notify=notify, clock=lambda: self.now[0])
        self.jobs.guard = self.platform.guard = self.guard


class ConcurrencyTests(GuardedJobCase):
    async def test_limit_is_four_and_fifth_start_gets_429(self):
        self.assertEqual(database.Database.MAX_ACTIVE_JOBS, 4)
        self.workers[0].cancel()  # nothing runs: jobs stay queued
        self.assertEqual([(await self.post(self.form())).status for _ in range(4)], [202] * 4)
        fifth = await self.post(self.form())
        self.assertEqual(fifth.status, 429)
        self.assertEqual((await fifth.json())["error"], "Дождитесь завершения текущих генераций.")
        self.assertEqual(self.db.wallet["paid"], 100 - 28)  # the refused start reserved nothing


class SpendLimitTests(GuardedJobCase):
    async def test_hourly_cap_blocks_with_429_and_reserves_nothing(self):
        self.spent = 294  # 294 + 7 > 300
        r = await self.post(self.form())
        body = await r.json()
        self.assertEqual(r.status, 429)
        self.assertIn("300", body["error"])
        self.assertEqual((self.db.wallet["paid"], len(self.db.by_id)), (100, 0))

    async def test_exactly_at_the_cap_is_allowed(self):
        self.spent = 293
        self.assertEqual((await self.post(self.form())).status, 202)

    async def test_cap_can_be_disabled(self):
        self.guard.user_cr_per_hour, self.spent = 0, 10 ** 6
        self.assertEqual((await self.post(self.form())).status, 202)


class CircuitBreakerTests(GuardedJobCase):
    async def test_trips_pauses_heavy_jobs_and_alerts_once(self):
        self.usd = Decimal("10.01")
        for _ in range(3):
            r = await self.post(self.form())  # image
            self.assertEqual(r.status, 503)
            self.assertEqual((await r.json())["error"], "Высокая нагрузка на серверы нейросетей, попробуйте через пару минут.")
        self.assertEqual((await self.post(self.form(model="wan"))).status, 503)  # video
        self.assertEqual(len(self.alerts), 1)
        self.assertEqual((self.db.wallet["paid"], len(self.db.by_id)), (100, 0))

    async def test_text_is_not_paused(self):
        self.usd = Decimal("50")
        self.assertEqual((await self.post(self.form(action="text_request", model="primary"))).status, 202)

    async def test_recovers_and_can_alert_again(self):
        self.usd = Decimal("11")
        self.assertEqual((await self.post(self.form())).status, 503)
        self.usd, self.now[0] = Decimal("1"), 100.0  # cache (30 s) expired, spend dropped
        self.assertEqual((await self.post(self.form())).status, 202)
        self.usd, self.now[0] = Decimal("12"), 200.0
        self.assertEqual((await self.post(self.form(model="wan"))).status, 503)
        self.assertEqual(len(self.alerts), 2)

    async def test_unverifiable_budget_blocks_expensive_operations(self):
        async def boom():
            raise RuntimeError("db")
        self.db.global_api_usd_last_hour = boom
        # fail closed: an expensive operation never starts when the budget cannot be verified
        self.assertEqual((await self.post(self.form())).status, 503)

    async def test_broken_notifier_does_not_break_the_breaker(self):
        async def bad(text):
            raise RuntimeError("telegram down")
        self.guard.notify, self.usd = bad, Decimal("99")
        self.assertEqual((await self.post(self.form())).status, 503)


class IpLimitTests(GuardedJobCase):
    async def test_ip_window(self):
        self.guard.ip_limit = 2
        self.assertEqual([(await self.post(self.form())).status for _ in range(3)][-1], 429)
        self.now[0] += self.guard.ip_window + 1
        self.assertTrue(self.guard.ip_allowed("1.2.3.4"))


class InputLimitTests(GuardedJobCase):
    def check(self, fields, images=(), browser=True):
        return mini_app.validate_form(fields, list(images), browser=browser)

    def base(self, **over):
        return {"request_id": "req-12345678", **over}

    def test_text_limit_follows_the_answer_length(self):
        text = lambda n, **extra: self.base(action="text_request", model="primary", prompt="я" * n, **extra)
        for length, limit in (("short", 2000), ("medium", 6000), ("long", 12000)):
            self.assertEqual(len(self.check(text(limit, length=length))["prompt"]), limit)
            self.assertEqual(self.check(text(limit, length=length))["length"], length)
            with self.assertRaises(mini_app.FormError):
                self.check(text(limit + 1, length=length))
        self.assertEqual(len(self.check(text(6000))["prompt"]), 6000)  # no length field = Средний (the default)
        with self.assertRaises(mini_app.FormError):
            self.check(text(6001))
        with self.assertRaises(mini_app.FormError):
            self.check(text(10, length="huge"))
        with self.assertRaises(mini_app.FormError):  # the Telegram Mini App has no answer length
            self.check(text(10, length="long"), browser=False)
        self.assertEqual(len(self.check(text(4000), browser=False)["prompt"]), 4000)

    def test_hint_to_switch_the_length_when_the_text_is_long(self):
        with self.assertRaises(mini_app.FormError) as caught:
            self.check(self.base(action="text_request", model="primary", prompt="я" * 3000, length="short"))
        self.assertIn("Средний", str(caught.exception))

    def test_length_is_for_text_requests_only(self):
        with self.assertRaises(mini_app.FormError):
            self.check(self.base(action="generate", model="flux", prompt="sea", length="long"))

    def test_media_limit_4000_for_image_video_and_photo(self):
        self.assertEqual(len(self.check(self.base(action="generate", model="flux", prompt="a" * 4000))["prompt"]), 4000)
        self.assertEqual(len(self.check(self.base(action="photo_edit", edit_tier="speed", edit_preset="hd", prompt="a" * 4000), [REAL_PNG])["prompt"]), 4000)
        for fields, images in ((self.base(action="generate", model="flux", prompt="a" * 4001), ()),
                               (self.base(action="generate", model="wan", prompt="a" * 4001), ()),
                               (self.base(action="photo_edit", edit_tier="speed", edit_preset="hd", prompt="a" * 4001), [REAL_PNG])):
            with self.assertRaises(mini_app.FormError):
                self.check(fields, images)
        self.assertEqual(aa.prompt_limit("generate"), 4000)
        self.assertEqual([aa.prompt_limit("text_request", x) for x in ("short", "medium", "long", None)], [2000, 6000, 12000, 6000])

    def test_video_start_frame_rules(self):
        video = self.base(action="generate", model="wan", prompt="sea")
        self.assertEqual(self.check(video, [REAL_PNG])["images"][0][1], "image/png")
        self.assertNotIn("images", self.check(video))
        for fields, images, browser in ((video, [REAL_PNG], False), (self.base(action="generate", model="runway45", prompt="sea"), [REAL_PNG, REAL_PNG], True),   # no end_frame slot on this model
                                        (video, [REAL_PNG, REAL_PNG, REAL_PNG], True),
                                        (video, [b"GIF89a" + b"0" * 50], True),
                                        (self.base(action="generate", model="flux", prompt="a"), [REAL_PNG], True)):
            with self.assertRaises(mini_app.FormError):
                self.check(fields, images, browser=browser)

    def test_photo_signature_is_checked(self):
        fields = self.base(action="photo_edit", edit_tier="speed", edit_preset="anime", prompt="")
        self.assertEqual(self.check(fields, [REAL_PNG])["images"][0][1], "image/png")
        for bad in (b"GIF89a" + b"0" * 50, b"%PDF-1.4" + b"0" * 50, b"MZ" + b"0" * 50, b"x" * 100):
            with self.assertRaises(mini_app.FormError):
                self.check(fields, [bad])

    async def test_oversized_photo_is_refused_while_reading(self):
        class Part:
            name = "images[]"

            def __init__(self):
                self.left = 12  # 11 MiB
            async def read_chunk(self, size):
                self.left -= 1
                return b"0" * 1024 * 1024 if self.left else b""

        class Reader:
            def __init__(self):
                self.parts = [Part()]
            async def next(self):
                return self.parts.pop() if self.parts else None
        with self.assertRaises(mini_app.FormError):
            await mini_app.read_form(Reader())

    async def test_submit_rechecks_length(self):
        r = await self.jobs.submit(7, {"action": "generate", "model": "flux", "prompt": "a" * 4001, "request_id": "req-12345678"})
        self.assertEqual(r[0], 400)
        r = await self.jobs.submit(7, {"action": "text_request", "model": "primary", "prompt": "a" * 2001, "length": "short", "request_id": "req-12345679"})
        self.assertEqual(r[0], 400)
        self.assertIn("Средний", r[1]["error"])
        r = await self.jobs.submit(7, {"action": "text_request", "model": "primary", "prompt": "a", "length": "huge", "request_id": "req-1234567a"})
        self.assertEqual(r[0], 400)


class PhotoTests(unittest.TestCase):
    def test_signature_and_size(self):
        self.assertEqual(aa.sniff_image(REAL_PNG), "image/png")
        self.assertEqual(aa.sniff_image(b"\xff\xd8\xff\xe0" + b"0" * 10), "image/jpeg")
        self.assertEqual(aa.sniff_image(b"RIFF\x00\x00\x00\x00WEBPVP8 "), "image/webp")
        self.assertIsNone(aa.sniff_image(b"GIF89a"))
        with self.assertRaises(aa.ImageRejected):
            aa.shrink_image(b"\x89PNG\r\n\x1a\n" + b"0" * (aa.MAX_PHOTO_BYTES + 1))
        with self.assertRaises(aa.ImageRejected):
            aa.shrink_image(b"")

    def test_corrupt_image_with_valid_signature_is_rejected(self):
        with self.assertRaises(aa.ImageRejected):
            aa.shrink_image(b"\x89PNG\r\n\x1a\n" + b"0" * 64)

    def test_small_photo_is_unchanged(self):
        data = png(300, 200)
        self.assertEqual(aa.shrink_image(data), (data, "image/png"))

    def test_large_photo_is_downscaled_keeping_format_and_ratio(self):
        for fmt, mime in (("PNG", "image/png"), ("JPEG", "image/jpeg"), ("WEBP", "image/webp")):
            out = io.BytesIO()
            Image.new("RGB", (4096, 1024), (1, 2, 3)).save(out, fmt)
            data, got = aa.shrink_image(out.getvalue())
            self.assertEqual(got, mime)
            with Image.open(io.BytesIO(data)) as image:
                self.assertEqual(image.size, (2048, 512))
                self.assertEqual(image.format, fmt)

    def test_pixel_bomb_is_rejected_before_decoding(self):
        with mock.patch.object(aa, "MAX_PHOTO_PIXELS", 1000):
            with self.assertRaises(aa.ImageRejected):
                aa.shrink_image(png(100, 100))


class SubmitPhotoTests(GuardedJobCase):
    async def test_big_photo_reaches_provider_downscaled(self):
        seen = []

        async def edit(model, system, photos):
            seen.extend(photos)
            return type("Out", (), {"data": REAL_PNG, "filename": "x.png", "api_usd": None})()
        self.backend.edit = edit
        fd = self.form(action="photo_edit", model=None, edit_tier="speed", edit_preset="anime", prompt="")
        fd.add_field("images[]", png(3000, 1500), filename="a.png", content_type="image/png")
        self.assertEqual((await self.post(fd)).status, 202)
        await self.settle()
        with Image.open(io.BytesIO(seen[0][0])) as image:
            self.assertEqual(image.size, (2048, 1024))

    async def test_corrupt_photo_is_400_and_nothing_is_reserved(self):
        fd = self.form(action="photo_edit", model=None, edit_tier="speed", edit_preset="anime", prompt="")
        fd.add_field("images[]", b"\x89PNG\r\n\x1a\n" + b"0" * 64, filename="a.png", content_type="image/png")
        self.assertEqual((await self.post(fd)).status, 400)
        self.assertEqual((self.db.wallet["paid"], len(self.db.by_id)), (100, 0))


class TimeoutRefundTests(GuardedJobCase):
    async def test_provider_timeout_goes_to_manual_review_without_a_refund(self):
        async def hang(*a):
            await asyncio.sleep(30)
        self.backend.image = hang
        with mock.patch.dict(web_jobs_timeouts(), {"image": 0.05}):
            gid = (await (await self.post(self.form())).json())["generation_id"]
            await self.settle()
        row = self.db.by_id[gid]
        # the provider may still finish and bill: no automatic refund, the job waits for a manual check
        self.assertEqual((row["status"], row["refunded"]), ("reconciliation", False))
        import web_jobs
        user, raw = web_jobs.split_error(row["error"])   # the technical reason is kept after the user-facing code
        self.assertEqual(user, "needs_review")
        self.assertIn("TimeoutError", raw)
        self.assertEqual(web_jobs_timeouts()["image"], 1800)


def web_jobs_timeouts():
    import web_jobs
    return web_jobs.JOB_TIMEOUTS


class ConfigAndTokenTests(unittest.TestCase):
    def test_env_defaults_and_overrides(self):
        cfg = wa.WebConfig({})
        self.assertEqual((cfg.max_user_cr_per_hour, cfg.max_global_api_usd_per_hour), (5000, 10.0))
        cfg = wa.WebConfig({"MAX_USER_CR_PER_HOUR": "50", "MAX_GLOBAL_API_USD_PER_HOUR": "2.5"})
        self.assertEqual((cfg.max_user_cr_per_hour, cfg.max_global_api_usd_per_hour), (50, 2.5))
        cfg = wa.WebConfig({"MAX_USER_CR_PER_HOUR": "oops", "MAX_GLOBAL_API_USD_PER_HOUR": "x"})
        self.assertEqual((cfg.max_user_cr_per_hour, cfg.max_global_api_usd_per_hour), (5000, 10.0))

    def test_max_tokens_has_a_hard_ceiling(self):
        import ai_provider
        self.assertEqual(ai_provider.MAX_TOKENS_CEILING, 10000)
        from types import SimpleNamespace
        cfg = SimpleNamespace(providers=())
        self.assertEqual(ai_provider.request_body(cfg, "a/b", "fast", [], "hi", max_tokens=10 ** 6)["max_tokens"], 10000)
        self.assertEqual(ai_provider.request_body(cfg, "a/b", "fast", [], "hi", max_tokens=500)["max_tokens"], 500)
        self.assertLessEqual(aa.TEXT_MAX_TOKENS, ai_provider.MAX_TOKENS_CEILING)


if __name__ == "__main__":
    unittest.main()
