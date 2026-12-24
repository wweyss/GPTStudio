"""Durable paid operations (Stage A): unknown provider outcomes, restart recovery of long videos, ffmpeg failures,
price / model pinning and the DB-backed queue. In-memory DB + mocked providers (the SQL itself is covered in test_postgresql.py)."""
import asyncio
import os
import unittest
from decimal import Decimal
from types import SimpleNamespace
from unittest import mock

import web_jobs
from ai_provider import AIError, UnknownOutcome
from test_batch_long_video import ScriptedBackend
from test_sprint6_jobs import MP4, Backend, JobCase


class UnknownBackend(ScriptedBackend):
    """Script items: True = ok, False = definite provider error, 'unknown' = outcome unknown after the POST."""

    def __init__(self, script=()):
        super().__init__(script)
        self.resumes, self.polls, self.confirm = [], 0, True

    async def _out(self, resumed=False):
        if resumed:
            self.polls += 1  # polling an existing provider job is not a new paid request
        else:
            self.calls += 1
        item = self.script.pop(0) if self.script else True
        if item == "unknown":
            raise UnknownOutcome("sent, no answer")
        if item is False:
            raise AIError("provider down")
        return SimpleNamespace(data=self.data, filename="x.bin", api_usd=None)

    async def video(self, model, prompt, duration, resolution, first_frame=None, on_request=None, resume=None):
        self.resumes.append(resume)
        if on_request is not None and resume is None and self.confirm:
            await on_request(f"req-{self.calls + 1}-abcdef")
        self.frames.append(first_frame)
        self.data = MP4
        return await self._out(resumed=resume is not None)


@mock.patch.object(web_jobs.fal_client, "enabled", lambda: True)
@mock.patch.object(web_jobs.video_stitch, "available", lambda: True)
class DurableVideoTests(JobCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.join_error = None

        async def join(paths, out):
            if self.join_error:
                raise self.join_error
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

    async def submit(self, script, duration="30", confirm=True):
        self.jobs.backend = self.backend = UnknownBackend(script)
        self.backend.confirm = confirm
        self.assertEqual((await self.post(self.form(model="kling_10", duration=duration))).status, 202)
        await self.settle()

    async def test_restart_after_two_segments_continues_with_the_third_and_pays_once(self):
        await self.submit([True, True, "unknown"])
        row = self.row()
        self.assertEqual(row["status"], "reconciliation")           # no refund, no resend
        self.assertEqual([p["i"] for p in row["progress"] if p.get("key")], [0, 1])  # two finished segments are on disk
        self.assertEqual(self.db.wallet["paid"], 79)                # 21 still reserved
        # "restart": a new WebJobs over the same DB and storage recovers the job
        jobs = web_jobs.WebJobs(self.db, self.storage, self.backend)
        await jobs.recover({**row, "status": "running"})
        self.jobs.queue, self.jobs.heavy_queue = jobs.queue, jobs.heavy_queue
        self.assertEqual(jobs.heavy_queue.qsize(), 1)
        self.workers.append(asyncio.create_task(jobs._worker(heavy=True)))
        await jobs.heavy_queue.join()
        row = self.row()
        self.assertEqual((row["status"], row["charged_credits"], self.backend.calls, self.backend.polls), ("succeeded", 21, 3, 1))
        self.assertEqual(self.db.wallet["paid"], 79)
        self.assertEqual(os.path.isfile(self.storage.path(row["result"]["files"][0]["key"])), True)

    async def test_ffmpeg_failure_keeps_segments_and_retries_the_join_without_the_ai(self):
        self.join_error = web_jobs.video_stitch.StitchError("ffmpeg failed")
        await self.submit([True, True, True])
        row = self.row()
        self.assertEqual((row["status"], self.backend.calls), ("reconciliation", 3))
        keys = [p["key"] for p in row["progress"] if p.get("key")]
        self.assertTrue(all(os.path.isfile(self.storage.path(k)) for k in keys))
        self.join_error = None
        self.assertEqual(await self.jobs.reconcile(), 1)
        await self.settle()
        row = self.row()
        self.assertEqual((row["status"], row["charged_credits"], self.backend.calls), ("succeeded", 21, 3))  # no new AI calls
        self.assertFalse(any(os.path.isfile(self.storage.path(k)) for k in keys))  # parts cleaned after delivery

    async def test_unknown_outcome_of_the_first_segment_is_not_resent_or_refunded(self):
        await self.submit(["unknown"], duration="20", confirm=False)
        row = self.row()
        self.assertEqual((row["status"], row["refunded"], self.backend.calls), ("reconciliation", False, 1))
        self.assertEqual(row["provider_task_id"] is None, True)  # the POST never confirmed: nothing to poll
        self.assertEqual(await self.jobs.reconcile(), 0)          # young + nothing resumable: wait
        self.assertEqual(self.backend.calls, 1)

    async def test_saved_provider_request_id_is_polled_again_not_posted_again(self):
        await self.submit(["unknown"], duration="10", confirm=False)
        row = self.row()
        row["provider_task_id"] = "fal-request-123456"
        self.backend.script = [True]
        self.assertEqual(await self.jobs.reconcile(), 1)
        await self.settle()
        self.assertEqual(self.backend.resumes[-1], "fal-request-123456")  # polling the existing job (no new paid POST)
        self.assertEqual(self.row()["status"], "succeeded")

    async def test_old_unresolved_job_is_refunded_or_delivers_its_finished_part(self):
        import datetime
        await self.submit([True, "unknown"], duration="20")
        row = self.row()
        old = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(seconds=web_jobs.RECONCILE_MAX_AGE + 5)
        self.assertEqual(await self.jobs.reconcile(now=old), 1)
        await self.settle()
        row = self.row()
        self.assertEqual((row["status"], row["charged_credits"], self.backend.calls), ("succeeded", 7, 2))  # only the finished segment is charged
        self.assertEqual(self.db.wallet["paid"], 93)

    async def test_bad_segment_is_not_charged(self):
        web_jobs.video_stitch.probe.side_effect = [{"duration": 10.0, "video": True, "audio": False}, {"duration": 0.0, "video": False, "audio": False}]
        await self.submit([True, True], duration="20")
        row = self.row()
        self.assertEqual((row["status"], row["charged_credits"]), ("succeeded", 7))
        self.assertEqual(self.db.wallet["paid"], 93)


class QueueAndPriceTests(JobCase):
    async def test_enqueue_never_fails_even_with_thousands_of_hints(self):
        for number in range(2000):
            self.jobs._enqueue({"id": f"00000000-0000-0000-0000-{number:012d}", "params": {"lane": "heavy" if number % 2 else "fast"}})
        self.assertEqual(self.jobs.queue.qsize() + self.jobs.heavy_queue.qsize(), 2000)
        for queue in (self.jobs.queue, self.jobs.heavy_queue):  # drain: the fixture workers must not claim fake ids
            while not queue.empty():
                queue.get_nowait()
                queue.task_done()

    async def test_overload_is_decided_before_the_reserve(self):
        async def overloaded(*a, **kw):
            return "overload", None
        self.db.create_job = overloaded
        self.assertEqual((await self.post(self.form())).status, 503)
        self.assertEqual(self.db.wallet["paid"], 100)

    async def test_budget_refusals_map_to_429_and_503(self):
        for state, status in (("limit", 429), ("budget", 503)):
            async def refuse(*a, _s=state, **kw):
                return _s, None
            self.db.create_job = refuse
            self.jobs.guard = SimpleNamespace(user_cr_per_hour=300, budget=lambda *a, **k: {}, user_over_limit=mock.AsyncMock(return_value=False),
                                              heavy_paused=mock.AsyncMock(return_value=False))
            self.assertEqual((await self.post(self.form())).status, status)

    async def test_a_missed_hint_is_found_by_the_database_poll(self):
        self.backend.error = None
        with mock.patch.object(web_jobs, "POLL_SECONDS", 0.05):
            self.workers.append(asyncio.create_task(self.jobs._worker()))
            self.jobs._enqueue = lambda job: None  # the wake-up hint is lost
            self.assertEqual((await self.post(self.form())).status, 202)
            deadline = asyncio.get_running_loop().time() + 30  # generous: CI runners can be slow under load
            while asyncio.get_running_loop().time() < deadline:
                row = next(iter(self.db.by_id.values()))
                if row["status"] == "succeeded" and self.db.wallet["paid"] == 93:
                    break
                await asyncio.sleep(0.05)
        self.assertEqual(self.db.wallet["paid"], 93)
        self.assertEqual(next(iter(self.db.by_id.values()))["status"], "succeeded")

    async def test_a_rising_price_is_never_charged_above_the_accepted_quote(self):
        self.backend.quote = mock.AsyncMock(side_effect=[
            SimpleNamespace(available=True, credits=7, model="m", api_usd=Decimal("0.01"), live_rates=False),
            SimpleNamespace(available=True, credits=30, model="m", api_usd=Decimal("0.5"), live_rates=False)])
        self.assertEqual((await self.post(self.form())).status, 202)
        await self.settle()
        row = next(iter(self.db.by_id.values()))
        self.assertEqual((row["status"], row["charged_credits"], self.db.wallet["paid"]), ("succeeded", 7, 93))

    async def test_a_changed_model_is_refused_and_refunded_not_substituted(self):
        self.backend.quote = mock.AsyncMock(side_effect=[
            SimpleNamespace(available=True, credits=7, model="model-a", api_usd=Decimal("0.01"), live_rates=False),
            SimpleNamespace(available=True, credits=7, model="model-b", api_usd=Decimal("0.01"), live_rates=False)])
        self.assertEqual((await self.post(self.form())).status, 202)
        await self.settle()
        row = next(iter(self.db.by_id.values()))
        self.assertEqual((row["status"], self.db.wallet["paid"], self.backend.calls), ("failed", 100, 0))


if __name__ == "__main__":
    unittest.main()
