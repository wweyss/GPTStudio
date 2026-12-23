"""«Рилсо- и фильмомейкер»: quote, reel_draft -> reel_render, partial refunds, restart from progress, ownership and the ffmpeg
command lines. In-memory DB, mocked providers and mocked ffmpeg: nothing paid is ever called."""
import asyncio
import json
import os
import tempfile
import unittest
import uuid
from decimal import Decimal
from types import SimpleNamespace
from unittest import mock

import mini_app
import models_catalog as mc
import reel
import video_stitch
import web_jobs
from ai_provider import AIError, UnknownOutcome
from test_sprint6 import ORIGIN
from test_sprint6_jobs import MP4, REAL_PNG, Backend, JobCase, JobDB

MP3 = b"ID3" + b"a" * 200
COINS = {"text": 3, "image": 7, "video": 50, "voice": 2, "music": 5}
SCENES = [{"visual": f"кот в сцене {i}", "narration": f"Кадр номер {i}."} for i in range(1, 4)]
DRAFT_TOTAL = 3 + 3 * 7
RENDER_TOTAL = 3 * (50 + 2) + 5
START = 10000


class ReelDB(JobDB):
    async def scrub_job_inputs(self, jid):
        self.by_id[str(jid)]["params"].pop("inputs", None)


    async def job_by_id(self, jid):
        return self.by_id.get(str(jid))


class ReelBackend(Backend):
    """`fail` names the calls that fail for good, `crash` the calls cut off mid-flight, e.g. {"video2"}."""

    def __init__(self):
        super().__init__()
        self.log, self.fail, self.crash, self.resumed, self.counts = [], set(), {}, [], {}

    async def quote(self, spec, chars=None, uid=None):
        return SimpleNamespace(available=True, credits=COINS[spec.kind], model=spec.model, api_usd=Decimal("0.01"), live_rates=False)

    async def _step(self, kind, data, on_request=None, resume=None):
        if resume:
            self.resumed.append(resume)
            name = resume.removeprefix("task-")
        else:
            self.counts[kind] = self.counts.get(kind, 0) + 1
            name = f"{kind}{self.counts[kind]}"
        self.log.append(name)
        if on_request is not None and not resume:
            await on_request(f"task-{name}")
        if name in self.crash:
            raise self.crash.pop(name)
        if name in self.fail:
            raise AIError("provider down")
        return SimpleNamespace(data=data, filename="x.bin", api_usd=None)

    async def reel_script(self, spec, q, system, prompt):
        await self._step("script", None)
        return "```json\n" + json.dumps({"scenes": SCENES}, ensure_ascii=False) + "\n```", Decimal("0.001"), False

    async def image(self, model, prompt, ratio, refs=None):
        return await self._step("keyframe", REAL_PNG)

    async def video(self, model, prompt, duration, resolution, first_frame=None, on_request=None, resume=None, ratio=None, audio=False):
        self.first_frame, self.ratio = first_frame, ratio
        return await self._step("video", MP4, on_request, resume)

    async def voice(self, mode, text, voice="", sample=None, on_request=None, resume=None):
        self.spoken = getattr(self, "spoken", []) + [text]
        return await self._step("tts", MP3, on_request, resume)

    async def music(self, prompt, lyrics, duration=None, on_request=None, resume=None, model=""):
        return await self._step("music", MP3, on_request, resume)


class ReelCase(JobCase):
    async def asyncSetUp(self):
        async def render(scenes, music, out_path, ratio):
            self.rendered = (scenes, music, ratio)
            with open(out_path, "wb") as handle:
                handle.write(MP4 + b"reel")
            return 15.0

        self.patches = [
            mock.patch.object(web_jobs.fal_client, "enabled", lambda: True),
            mock.patch.object(mc, "fal_enabled", lambda: True),
            mock.patch.object(mc, "suno_enabled", lambda: True),
            mock.patch.object(video_stitch, "available", lambda: True),
            mock.patch.object(video_stitch, "probe", mock.AsyncMock(return_value={"duration": 5.0, "video": True, "audio": True})),
            mock.patch.object(video_stitch, "render_reel", mock.AsyncMock(side_effect=render)),
        ]
        for patch in self.patches:
            patch.start()
        await super().asyncSetUp()
        self.platform.db.__class__ = ReelDB
        self.db = self.platform.db
        self.jobs.db = self.db
        self.db.wallet["paid"] = START
        self.backend = self.jobs.backend = ReelBackend()

    async def asyncTearDown(self):
        await super().asyncTearDown()
        for patch in self.patches:
            patch.stop()

    def row(self, ident):
        return self.db.by_id[ident]

    async def draft(self, **over):
        data = {"action": "reel_draft", "model": None, "prompt": "кот-путешественник", "ratio": "9:16", "count": "3", **over}
        response = await self.post(self.form(**data))
        return response, await response.json()

    async def render(self, draft_id, **over):
        response = await self.post(self.form(**{"action": "reel_render", "model": None, "prompt": None, "draft": draft_id, **over}))
        return response, await response.json()

    async def ready_draft(self):
        response, body = await self.draft()
        self.assertEqual(response.status, 202, body)
        await self.settle()
        return body["generation_id"]

    def paid(self):
        return self.db.wallet["paid"]

    async def stop_workers(self):
        for task in self.workers:
            task.cancel()
        await asyncio.gather(*self.workers, return_exceptions=True)

    async def run_job(self, ident, **extra):
        job = await self.db.claim_job(ident)
        await self.jobs.execute({**job, **extra})


class FlowTests(ReelCase):
    async def test_quote_sums_every_step_and_model(self):
        response, body = await self.draft()
        self.assertEqual((response.status, body["credits"]), (202, DRAFT_TOTAL))
        await self.settle()
        response, body = await self.render(body["generation_id"])
        self.assertEqual((response.status, body["credits"]), (202, RENDER_TOTAL))
        row = self.row(body["generation_id"])
        steps = row["params"]["quote"]["steps"]
        self.assertEqual((steps["video"]["slot"], steps["music"]["slot"], len(steps["tts"])), ("wan", "suno", 3))
        self.assertEqual(row["reserved_paid"], RENDER_TOTAL)
        await self.settle()

    async def test_draft_then_render(self):
        draft_id = await self.ready_draft()
        draft = self.row(draft_id)
        self.assertEqual((draft["status"], draft["charged_credits"]), ("succeeded", DRAFT_TOTAL))
        self.assertEqual((len(draft["result"]["files"]), draft["result"]["reel"]["scenes"]), (3, SCENES))
        response, body = await self.render(draft_id)
        self.assertEqual(response.status, 202, body)
        copies = [i["key"] for i in self.row(body["generation_id"])["params"]["inputs"]]
        frames = [f["key"] for f in draft["result"]["files"]]
        self.assertFalse(set(copies) & set(frames))
        await self.settle()
        row = self.row(body["generation_id"])
        self.assertEqual((row["status"], row["charged_credits"]), ("succeeded", RENDER_TOTAL))
        self.assertEqual([f["name"] for f in row["result"]["files"]], ["reel.mp4"])
        self.assertEqual(self.paid(), START - DRAFT_TOTAL - RENDER_TOTAL)
        self.assertTrue(all(self.storage.read(k) for k in frames), "the draft keeps its keyframes")
        self.assertFalse(any(self.storage.read(k) for k in copies))
        self.assertEqual((self.backend.ratio, self.backend.first_frame[0]), ("9:16", REAL_PNG))
        scenes, music, ratio = self.rendered
        self.assertEqual((len(scenes), ratio, bool(music)), (3, "9:16", True))
        for entry in row["progress"]:
            self.assertLessEqual({"step", "scene", "request_id", "key", "usd", "credits"}, set(entry))
            self.assertFalse(self.storage.read(entry["key"]), "intermediate files are removed after delivery")

    def test_speakable_removes_dashes_for_tts(self):
        self.assertEqual(reel.speakable("Каждая чашка — это история"), "Каждая чашка, это история")
        self.assertEqual(reel.speakable("Утро – кофе. — Начало!"), "Утро, кофе. Начало!")
        self.assertEqual(reel.speakable("— Привет —"), "Привет")
        self.assertEqual(reel.speakable("Чай-кофе без тире"), "Чай-кофе без тире")
        self.assertEqual(reel.parse_script(json.dumps({"scenes": [{"visual": "v", "narration": "А — б"}]}), 1)[0]["narration"], "А, б")

    async def test_dashes_are_sanitized_before_tts_synthesis(self):
        draft_id = await self.ready_draft()
        self.db.by_id[str(draft_id)]["result"]["reel"]["scenes"][0]["narration"] = "Каждая чашка — это история."
        _, body = await self.render(draft_id)
        await self.settle()
        self.assertEqual(self.row(body["generation_id"])["status"], "succeeded")
        spoken = self.backend.spoken
        self.assertIn("Каждая чашка, это история.", spoken)
        self.assertFalse([t for t in spoken if "—" in t or "–" in t])

    async def test_failed_scene_delivers_the_finished_ones_and_refunds_the_rest(self):
        draft_id = await self.ready_draft()
        before = self.paid()
        self.backend.fail = {"video3"}
        _, body = await self.render(draft_id)
        await self.settle()
        row = self.row(body["generation_id"])
        self.assertEqual((row["status"], row["charged_credits"]), ("succeeded", 2 * 52 + 5))
        self.assertEqual(len(row["result"]["reel"]["scenes"]), 2)
        self.assertEqual(before - self.paid(), 2 * 52 + 5)

    async def test_failed_narration_and_music_are_not_charged(self):
        draft_id = await self.ready_draft()
        self.backend.fail = {"tts2", "music1"}
        _, body = await self.render(draft_id)
        await self.settle()
        row = self.row(body["generation_id"])
        self.assertEqual(row["charged_credits"], 3 * 50 + 2 * 2)
        scenes, music, _ = self.rendered
        self.assertEqual(([bool(s["narration"]) for s in scenes], music), ([True, False, True], None))

    async def test_nothing_finished_refunds_everything(self):
        draft_id = await self.ready_draft()
        before = self.paid()
        self.backend.fail = {"video1"}
        _, body = await self.render(draft_id)
        await self.settle()
        self.assertEqual((self.row(body["generation_id"])["status"], self.paid()), ("failed", before))

    async def test_partial_draft_charges_script_and_finished_keyframes(self):
        self.backend.fail = {"keyframe2"}
        draft = self.row(await self.ready_draft())
        self.assertEqual((draft["status"], draft["charged_credits"], len(draft["result"]["files"])), ("succeeded", 10, 1))
        self.assertEqual(self.paid(), START - 10)


class RestartTests(ReelCase):
    async def queued_render(self):
        draft_id = await self.ready_draft()
        await self.stop_workers()
        _, body = await self.render(draft_id)
        return body["generation_id"]

    async def test_resume_polls_the_saved_request_and_repeats_nothing(self):
        ident = await self.queued_render()
        self.backend.crash = {"video2": asyncio.CancelledError()}
        with self.assertRaises(asyncio.CancelledError):
            await self.run_job(ident)
        self.assertEqual(self.row(ident)["status"], "running")
        await self.jobs.recover(self.row(ident))
        await self.run_job(ident)
        row = self.row(ident)
        self.assertEqual((row["status"], row["charged_credits"]), ("succeeded", RENDER_TOTAL))
        self.assertEqual(self.backend.resumed, ["task-video2"])
        self.assertEqual((self.backend.counts["video"], self.backend.counts["tts"]), (3, 3))

    async def test_call_without_a_request_id_is_never_resent_nor_charged(self):
        await self.stop_workers()
        response, body = await self.draft()
        ident = body["generation_id"]
        self.backend.crash = {"keyframe2": asyncio.CancelledError()}
        with self.assertRaises(asyncio.CancelledError):
            await self.run_job(ident)
        await self.jobs.recover(self.row(ident))
        await self.run_job(ident)
        row = self.row(ident)
        self.assertEqual((row["status"], row["charged_credits"], self.backend.counts["keyframe"]), ("succeeded", 10, 2))

    async def test_unknown_outcome_goes_to_reconciliation_without_a_refund(self):
        ident = await self.queued_render()
        before = self.paid()
        self.backend.crash = {"video2": UnknownOutcome("?")}
        await self.run_job(ident)
        self.assertEqual((self.row(ident)["status"], self.paid()), ("reconciliation", before))

    async def test_failed_stitch_is_retried_without_new_ai_calls(self):
        ident = await self.queued_render()
        render = video_stitch.render_reel.side_effect
        video_stitch.render_reel.side_effect = video_stitch.StitchError("boom")
        await self.run_job(ident)
        self.assertEqual(self.row(ident)["status"], "reconciliation")
        calls = len(self.backend.log)
        video_stitch.render_reel.side_effect = render
        self.assertEqual(await self.jobs.reconcile(), 1)
        await self.run_job(ident)
        self.assertEqual((self.row(ident)["status"], self.row(ident)["charged_credits"], len(self.backend.log)),
                         ("succeeded", RENDER_TOTAL, calls))

    async def test_stitch_that_keeps_failing_delivers_clips_and_charges_video_only(self):
        ident = await self.queued_render()
        video_stitch.render_reel.side_effect = video_stitch.StitchError("boom")
        await self.run_job(ident)
        await self.jobs.db.resume_job(ident)
        await self.run_job(ident, _degrade=True)
        row = self.row(ident)
        self.assertEqual((row["status"], row["charged_credits"], len(row["result"]["files"])), ("succeeded", 150, 3))


class WizardTests(ReelCase):
    async def quote(self, **body):
        headers = {**ORIGIN, "X-CSRF-Token": await self.csrf()}
        response = await self.client.post("/api/web/reel/quote", json=body, headers=headers)
        return response.status, await response.json()

    async def test_quote_matches_the_charge_and_reserves_nothing(self):
        status, body = await self.quote(action="reel_draft", ratio="9:16", count="3")
        self.assertEqual((status, body["credits"], self.paid()), (200, DRAFT_TOTAL, START))
        draft = await self.ready_draft()
        status, body = await self.quote(action="reel_render", draft=draft)
        self.assertEqual((status, body["credits"], self.paid()), (200, RENDER_TOTAL, START - DRAFT_TOTAL))
        self.assertEqual((await self.quote(action="reel_render", draft=str(uuid.uuid4())))[0], 404)
        self.assertEqual((await self.quote(action="generate"))[0], 400)

    async def test_edited_narration_is_voiced_and_subtitled(self):
        draft = await self.ready_draft()
        lines = ["Новая первая.", "Новая вторая.", "Новая третья."]
        response, body = await self.render(draft, narrations=json.dumps(lines[:2], ensure_ascii=False))
        self.assertEqual(response.status, 400, body)
        response, body = await self.render(draft, narrations=json.dumps(["x" * 301, "b", "c"]))
        self.assertEqual(response.status, 400, body)
        self.assertEqual(self.paid(), START - DRAFT_TOTAL)
        response, body = await self.render(draft, narrations=json.dumps(lines, ensure_ascii=False))
        self.assertEqual(response.status, 202, body)
        await self.settle()
        self.assertEqual([scene["text"] for scene in self.rendered[0]], lines)


class AccessTests(ReelCase):
    async def test_another_users_draft_is_refused_and_nothing_is_reserved(self):
        draft_id = await self.ready_draft()
        before, jobs = self.paid(), len(self.db.by_id)
        self.row(draft_id)["user_id"] += 1
        response, _ = await self.render(draft_id)
        self.assertEqual((response.status, self.paid(), len(self.db.by_id)), (404, before, jobs))

    async def test_missing_unfinished_or_foreign_kind_drafts_are_refused(self):
        draft_id = await self.ready_draft()
        self.assertEqual((await self.render(str(uuid.uuid4())))[0].status, 404)
        self.row(draft_id)["status"] = "running"
        self.assertEqual((await self.render(draft_id))[0].status, 404)
        self.row(draft_id).update(status="succeeded", action="generate")
        self.assertEqual((await self.render(draft_id))[0].status, 404)
        self.assertEqual((await self.render("not-a-uuid"))[0].status, 400)

    async def test_bad_fields_and_not_enough_coins(self):
        for bad in ({"ratio": "1:1"}, {"count": "7"}, {"count": "0"}, {"prompt": ""}, {"model": "wan"}, {"voice": "Aria"}):
            self.assertEqual((await self.draft(**bad))[0].status, 400, bad)
        self.db.wallet["paid"] = DRAFT_TOTAL - 1
        self.assertEqual((await self.draft())[0].status, 402)
        self.assertEqual(self.paid(), DRAFT_TOTAL - 1)

    async def test_retry_of_the_same_request_reserves_once(self):
        rid = "req-reel-once"
        first = (await self.draft(request_id=rid))[1]
        again = (await self.draft(request_id=rid))[1]
        self.assertEqual(first["generation_id"], again["generation_id"])
        await self.settle()
        self.assertEqual(self.paid(), START - DRAFT_TOTAL)


class SchemaTests(unittest.TestCase):
    def test_script_schema(self):
        six = json.dumps({"scenes": SCENES * 3})
        self.assertEqual(len(reel.parse_script(six, 6)), 6)
        self.assertEqual(len(reel.parse_script(six, 2)), 2)
        for bad in ("", "не json", "{}", '{"scenes":[]}', '{"scenes":[{"visual":"a"}]}', '{"scenes":[{"visual":1,"narration":"b"}]}',
                    json.dumps({"scenes": [{"visual": "a", "narration": "б" * 301}]})):
            with self.assertRaises(AIError, msg=bad):
                reel.parse_script(bad, 6)

    def test_telegram_form_never_accepts_reel_actions(self):
        with self.assertRaises(mini_app.FormError):
            mini_app.validate_form({"action": "reel_draft", "request_id": "req-12345678", "prompt": "кот", "ratio": "9:16"}, [])

    def test_draft_id_changes_the_fingerprint(self):
        base = {"action": "reel_render", "model": "wan", "prompt": ""}
        self.assertNotEqual(web_jobs.fingerprint({**base, "draft": "a"}), web_jobs.fingerprint({**base, "draft": "b"}))


class RenderCommandTests(unittest.IsolatedAsyncioTestCase):
    """ffmpeg is not needed: the command lines and the .srt files are captured."""

    async def render(self, ratio, music="music.mp3"):
        calls, subs = [], {}

        async def fake(*args, timeout=None, cwd=None):
            calls.append((args, timeout))
            for name in os.listdir(cwd):
                if name.endswith(".srt"):
                    with open(os.path.join(cwd, name), encoding="utf-8") as handle:
                        subs[name] = handle.read()
            with open(os.path.join(cwd, args[-1]), "wb") as handle:
                handle.write(b"data")

        async def probe(path):
            return {"duration": 7.0 if path.endswith("long.mp3") else 5.0, "video": True, "audio": True}

        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(video_stitch, "_ffmpeg", fake), mock.patch.object(video_stitch, "probe", probe):
            total = await video_stitch.render_reel(
                [{"video": "a.mp4", "narration": "long.mp3", "text": "Привет, {\\b1}мир"},
                 {"video": "b.mp4", "narration": None, "text": "Тишина"}], music, os.path.join(tmp, "out.mp4"), ratio)
        return calls, subs, total

    async def test_vertical(self):
        calls, subs, total = await self.render("9:16")
        self.assertEqual(len(calls), 3)
        first, second, final = (list(c[0]) for c in calls)
        graph = first[first.index("-filter_complex") + 1]
        for part in ("scale=1080:1920:force_original_aspect_ratio=increase", "crop=1080:1920", "fps=30", "subtitles=s0.srt",
                     "FontName=DejaVu Sans", "trim=duration=7.400", "[1:a]aresample=48000"):
            self.assertIn(part, graph)
        self.assertNotIn("[0:a]", graph)   # the clip's own sound is dropped
        self.assertIn("anullsrc=r=48000:cl=stereo", second)
        mix = final[final.index("-filter_complex") + 1]
        self.assertIn("[music][key]sidechaincompress", mix)
        self.assertIn("asplit=2[voice][key]", mix)
        self.assertEqual(final[final.index("-c:v") + 1], "copy")
        self.assertIn("-stream_loop", final)
        self.assertEqual({c[1] for c in calls}, {video_stitch.REEL_FFMPEG_TIMEOUT})
        self.assertAlmostEqual(total, 12.4, places=3)
        self.assertIn("00:00:00,000 --> 00:00:07,000", subs["s0.srt"])
        self.assertIn("Привет", subs["s0.srt"])
        self.assertNotIn("{", subs["s0.srt"])

    async def test_landscape_without_music(self):
        calls, _, _ = await self.render("16:9", music=None)
        self.assertIn("scale=1920:1080", " ".join(calls[0][0]))
        final = calls[-1][0]
        self.assertNotIn("-filter_complex", final)
        self.assertEqual(video_stitch.REEL_FFMPEG_TIMEOUT, 300)


if __name__ == "__main__":
    unittest.main()
