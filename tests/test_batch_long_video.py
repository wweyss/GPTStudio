"""Photo batches (1..4) and long video (20/30/60 s = chained 10 s segments). In-memory DB, mocked providers, mocked ffmpeg."""
import unittest
from decimal import Decimal
from types import SimpleNamespace
from unittest import mock

import mini_app
import models_catalog as mc
import web_jobs
from ai_provider import AIError
from test_sprint6_jobs import MP4, PNG, Backend, JobCase


class ScriptedBackend(Backend):
    """Every call takes the next scripted outcome (True = ok, False = provider error)."""

    def __init__(self, script=()):
        super().__init__()
        self.script, self.frames = list(script), []

    async def _out(self):
        self.calls += 1
        ok = self.script.pop(0) if self.script else True
        if not ok:
            raise AIError("provider down")
        return SimpleNamespace(data=self.data, filename="x.bin", api_usd=None)

    async def video(self, model, prompt, duration, resolution, first_frame=None):
        self.frames.append(first_frame)
        self.data = MP4
        return await self._out()


class BatchTests(JobCase):
    def result(self):
        return next(iter(self.db.by_id.values()))

    async def test_four_photos_are_reserved_and_charged_for_all(self):
        self.jobs.backend = self.backend = ScriptedBackend()
        self.assertEqual((await self.post(self.form(count="4"))).status, 202)
        await self.settle()
        row = self.result()
        self.assertEqual((row["status"], row["charged_credits"], len(row["result"]["files"])), ("succeeded", 28, 4))
        self.assertEqual((self.backend.calls, self.db.wallet["paid"]), (4, 72))

    async def test_partial_failure_charges_only_finished_photos(self):
        self.jobs.backend = self.backend = ScriptedBackend([True, False, True, True])
        self.assertEqual((await self.post(self.form(count="4"))).status, 202)
        await self.settle()
        row = self.result()
        self.assertEqual((row["charged_credits"], len(row["result"]["files"]), self.db.wallet["paid"]), (21, 3, 79))

    async def test_all_photos_failed_refunds_everything(self):
        self.jobs.backend = self.backend = ScriptedBackend([False, False])
        self.assertEqual((await self.post(self.form(count="2"))).status, 202)
        await self.settle()
        self.assertEqual((self.result()["status"], self.db.wallet["paid"]), ("failed", 100))

    async def test_count_is_validated_server_side(self):
        for bad in ("0", "5", "-1", "abc", "2.0", "٢", " "):
            self.assertEqual((await self.post(self.form(count=bad))).status, 400, bad)
        with mock.patch.object(web_jobs.fal_client, "enabled", lambda: True):
            self.assertEqual((await self.post(self.form(model="kling_5", count="2"))).status, 400)  # video has no batch
        self.assertEqual(self.db.wallet["paid"], 100)

    async def test_not_enough_credits_for_the_batch(self):
        self.db.wallet["paid"] = 20
        self.assertEqual((await self.post(self.form(count="4"))).status, 402)
        self.assertEqual(self.db.wallet["paid"], 20)

    async def test_batch_changes_the_idempotency_fingerprint(self):
        a = web_jobs.fingerprint({"action": "generate", "model": "flux", "prompt": "x", "count": 2})
        b = web_jobs.fingerprint({"action": "generate", "model": "flux", "prompt": "x", "count": 4})
        self.assertNotEqual(a, b)


@mock.patch.object(web_jobs.fal_client, "enabled", lambda: True)
@mock.patch.object(web_jobs.video_stitch, "available", lambda: True)
class LongVideoTests(JobCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        async def join(paths, out):
            with open(out, "wb") as handle:
                handle.write(MP4 + b"joined")
        self.stitch = mock.patch.multiple(web_jobs.video_stitch, last_frame_file=mock.AsyncMock(return_value=(b"frame", "image/png")),
                                          concat_files=mock.AsyncMock(side_effect=join),
                                          probe=mock.AsyncMock(return_value={"duration": 10.0, "video": True, "audio": False}))
        self.stitch.start()

    async def asyncTearDown(self):
        self.stitch.stop()
        await super().asyncTearDown()

    def row(self):
        return next(iter(self.db.by_id.values()))

    async def test_thirty_seconds_is_three_chained_segments(self):
        self.jobs.backend = self.backend = ScriptedBackend()
        self.assertEqual((await self.post(self.form(model="kling_10", duration="30"))).status, 202)
        await self.settle()
        row = self.row()
        self.assertEqual(row["reserved_paid"], 21)  # 3 x 7 reserved up front
        self.assertEqual((row["status"], row["charged_credits"], self.backend.calls), ("succeeded", 21, 3))
        self.assertEqual([f is not None for f in self.backend.frames], [False, True, True])  # text -> last frame -> last frame
        self.assertEqual(web_jobs.video_stitch.last_frame_file.await_count, 2)
        self.assertEqual(len(web_jobs.video_stitch.concat_files.await_args.args[0]), 3)
        self.assertEqual(len(row["result"]["files"]), 1)

    async def test_user_start_frame_goes_to_the_first_segment(self):
        self.jobs.backend = self.backend = ScriptedBackend()
        fd = self.form(model="seedance_10", duration="20")
        fd.add_field("images[]", __import__("test_sprint6_jobs").REAL_PNG, filename="f.png", content_type="image/png")
        self.assertEqual((await self.post(fd)).status, 202)
        await self.settle()
        self.assertIsNotNone(self.backend.frames[0])
        self.assertEqual(self.row()["charged_credits"], 14)

    async def test_broken_chain_delivers_finished_part_and_refunds_the_rest(self):
        self.jobs.backend = self.backend = ScriptedBackend([True, True, False, True, True, True])
        self.assertEqual((await self.post(self.form(model="kling_10", duration="60"))).status, 202)
        await self.settle()
        row = self.row()
        self.assertEqual(row["reserved_paid"], 42)  # 6 x 7 reserved up front
        self.assertEqual((row["status"], row["charged_credits"], self.backend.calls), ("succeeded", 14, 3))
        self.assertEqual((self.db.wallet["paid"], len(row["result"]["files"])), (86, 1))
        self.assertEqual(len(web_jobs.video_stitch.concat_files.await_args.args[0]), 2)

    async def test_first_segment_failure_refunds_everything(self):
        self.jobs.backend = self.backend = ScriptedBackend([False])
        self.assertEqual((await self.post(self.form(model="kling_10", duration="20"))).status, 202)
        await self.settle()
        self.assertEqual((self.row()["status"], self.db.wallet["paid"]), ("failed", 100))

    async def test_single_segment_needs_no_ffmpeg(self):
        self.jobs.backend = self.backend = ScriptedBackend()
        self.assertEqual((await self.post(self.form(model="kling_10", duration="10"))).status, 202)
        await self.settle()
        web_jobs.video_stitch.concat_files.assert_not_awaited()
        self.assertEqual(self.row()["charged_credits"], 7)

    async def test_durations_are_checked_against_the_slot(self):
        for model, duration in (("kling_5", "20"), ("kling_5", "10"), ("wan", "30"), ("veo", "20"), ("seedance", "60"),
                                ("kling_10", "5"), ("kling_10", "15"), ("kling_10", "x"), ("flux", "20")):
            self.assertEqual((await self.post(self.form(model=model, duration=duration))).status, 400, (model, duration))
        self.assertEqual(self.db.wallet["paid"], 100)

    async def test_short_video_keeps_its_own_duration(self):
        self.jobs.backend = self.backend = ScriptedBackend()
        self.assertEqual((await self.post(self.form(model="kling_5", duration="5"))).status, 202)
        await self.settle()
        self.assertEqual(self.row()["charged_credits"], 7)

    async def test_long_video_is_refused_without_ffmpeg(self):
        with mock.patch.object(web_jobs.video_stitch, "available", lambda: False):
            self.assertEqual((await self.post(self.form(model="kling_10", duration="20"))).status, 503)
        self.assertEqual(self.db.wallet["paid"], 100)


class CatalogAndFormTests(unittest.TestCase):
    def test_video_units(self):
        spec = mc.ALL
        self.assertEqual([mc.video_units(spec["kling_10"], d) for d in (None, 10, 20, 30, 60)], [1, 1, 2, 3, 6])
        self.assertEqual([mc.video_units(spec["seedance_10"], d) for d in (20, 60)], [2, 6])
        self.assertEqual([mc.video_units(spec["wan_10"], d) for d in (20, 30)], [2, 3])
        for key in ("kling_5", "wan", "seedance", "veo", "hailuo"):
            self.assertIsNone(mc.video_units(spec[key], 20), key)

    def test_long_slots_are_browser_only_and_need_live_confirmation(self):
        for key in ("wan_10", "seedance_10"):
            self.assertTrue(mc.ALL[key].web_only)
            self.assertFalse(mc.ALL[key].legacy_media)
            self.assertNotIn(key, mc.static_meta())

    def test_telegram_form_never_accepts_batch_or_duration(self):
        base = {"action": "generate", "request_id": "req-12345678", "prompt": "кот", "model": "flux"}
        for extra in ({"count": "2"}, {"duration": "20"}):
            with self.assertRaises(mini_app.FormError):
                mini_app.validate_form({**base, **extra}, [])
        with self.assertRaises(mini_app.FormError):
            mini_app.validate_form({"action": "photo_edit", "request_id": "req-12345678", "prompt": "", "edit_tier": "speed",
                                    "edit_preset": "hd", "count": "2"}, [PNG])

    def test_browser_form_accepts_the_batch(self):
        out = mini_app.validate_form({"action": "generate", "request_id": "req-12345678", "prompt": "кот", "model": "flux", "count": "4"},
                                     [], browser=True)
        self.assertEqual(out["count"], 4)



class SupportUrlTests(unittest.TestCase):
    def test_support_url_is_a_telegram_link_only(self):
        import web_auth
        for value, expected in (("https://t.me/GPTStudio_bot", "https://t.me/GPTStudio_bot"), ("javascript:alert(1)", ""),
                                ("https://evil.example/x", ""), ("", "")):
            with mock.patch.dict("os.environ", {"SUPPORT_URL": value}):
                self.assertEqual(web_auth.WebConfig().support_url, expected, value)



class StitchCommandTests(unittest.IsolatedAsyncioTestCase):
    """ffmpeg itself is not needed: the command lines are captured."""

    async def test_last_frame_and_concat_commands(self):
        import os
        import video_stitch
        calls = []

        async def fake(*args):
            calls.append(args)
            out = args[-1]
            if out.endswith((".png", ".mp4")):
                open(out, "wb").write(b"data")

        with mock.patch.object(video_stitch, "_ffmpeg", fake):
            frame = await video_stitch.last_frame(b"video")
            joined = await video_stitch.concat([b"a", b"b", b"c"])
            single = await video_stitch.concat([b"only"])
        self.assertEqual((frame, joined, single), ((b"data", "image/png"), b"data", b"only"))
        grab, join = calls
        self.assertEqual(grab[:3], ("-y", "-sseof", "-0.1"))
        self.assertLess(grab.index("-sseof"), grab.index("-i"))
        self.assertEqual(grab[grab.index("-vframes") + 1], "1")
        self.assertEqual(join[:6], ("-y", "-f", "concat", "-safe", "0", "-i"))
        self.assertEqual(join[7:9], ("-c", "copy"))
        self.assertTrue(os.path.basename(join[6]) == "list.txt")
        self.assertEqual(video_stitch.FFMPEG_SLOTS, 2)


if __name__ == "__main__":
    unittest.main()


class TimelineJoinTests(unittest.IsolatedAsyncioTestCase):
    """The long-video chain and the reel timeline share one rule: the next clip starts from the last frame of the previous one."""

    async def test_last_frame_command_reads_the_end_of_the_clip(self):
        import video_stitch
        seen = []

        async def fake(*args, **kw):
            seen.append(args)
            open(args[-1], "wb").write(b"png")

        with mock.patch.object(video_stitch, "_ffmpeg", fake):
            data, mime = await video_stitch.last_frame_file("clip.mp4")
        self.assertEqual((data, mime), (b"png", "image/png"))
        self.assertIn("-sseof", seen[0])
        self.assertIn("clip.mp4", seen[0])

    async def test_join_clips_needs_two_known_format_clips(self):
        import video_stitch
        with self.assertRaises(video_stitch.StitchError):
            await video_stitch.join_clips(["a.mp4", "b.mp4"], "out.mp4", "1:1")
