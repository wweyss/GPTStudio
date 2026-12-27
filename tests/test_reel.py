"""«Рилсо- и фильмомейкер»: quote, reel_draft -> reel_render, partial refunds, restart from progress, ownership and the ffmpeg
command lines. In-memory DB, mocked providers and mocked ffmpeg: nothing paid is ever called."""
import asyncio
import json
import os
import pathlib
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

    async def quote(self, spec, chars=None, uid=None, refs=0):
        self.quoted = getattr(self, "quoted", []) + [(spec.key, refs)]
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
        self.images = getattr(self, "images", []) + [(model, prompt, refs)]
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


class StoryTests(ReelCase):
    """Genre lock, the optional main-character photo and «Без озвучки»."""

    async def draft_with(self, hero=False, **over):
        fd = self.form(**{"action": "reel_draft", "model": None, "prompt": "кот-путешественник", "ratio": "9:16", "count": "3", **over})
        if hero:
            fd.add_field("images", REAL_PNG, filename="hero.png", content_type="image/png")
        response = await self.post(fd)
        return response, await response.json()

    async def test_genre_locks_the_script_and_every_keyframe(self):
        response, body = await self.draft_with(genre="pixar")
        self.assertEqual(response.status, 202, body)
        await self.settle()
        row = self.row(body["generation_id"])
        self.assertEqual((row["params"]["genre"], row["result"]["reel"]["genre"]), ("pixar", "pixar"))
        self.assertEqual(len(self.backend.images), 3)
        for _, prompt, refs in self.backend.images:
            self.assertIn(reel.GENRES["pixar"]["style_en"], prompt)
            self.assertIsNone(refs)
        self.assertEqual(row["result"]["reel"]["scenes"], SCENES, "the saved script text is not changed by the style suffix")

    async def test_unknown_genre_is_refused_and_nothing_is_reserved(self):
        response, body = await self.draft_with(genre="<script>")
        self.assertEqual(response.status, 400, body)
        self.assertEqual(self.paid(), START)

    async def test_hero_photo_goes_to_every_keyframe_on_a_reference_model(self):
        response, body = await self.draft_with(hero=True)
        self.assertEqual(response.status, 202, body)
        row = self.row(body["generation_id"])
        self.assertEqual((row["actual_model"], len(row["params"]["inputs"])), (mc.ALL[reel.HERO_SLOT].model, 1))
        await self.settle()
        self.assertEqual([model for model, _, _ in self.backend.images], [mc.ALL[reel.HERO_SLOT].model] * 3)
        for _, _, refs in self.backend.images:
            self.assertEqual([mime for _, mime in refs], ["image/png"])
        self.assertEqual(self.row(body["generation_id"])["result"]["reel"]["hero"], True)

    async def test_hero_needs_a_reference_model_and_a_real_photo(self):
        response, body = await self.draft_with(hero=True, model="flux")
        self.assertEqual(response.status, 400, body)
        fd = self.form(action="reel_draft", model=None, prompt="кот", ratio="9:16", count="3")
        fd.add_field("images", b"not an image", filename="x.png", content_type="image/png")
        self.assertEqual((await self.post(fd)).status, 400)
        self.assertEqual(self.paid(), START)

    async def test_hero_is_priced_per_reference_where_the_provider_bills_it(self):
        response, body = await self.draft_with(hero=True, model="seedream55")
        self.assertEqual(response.status, 202, body)
        self.assertIn(("seedream55", 1), self.backend.quoted)
        status, quoted = await WizardTests.quote(self, action="reel_draft", ratio="9:16", count="3", model="seedream55", hero="1")
        self.assertEqual(status, 200, quoted)
        await self.settle()

    async def test_no_voice_quote_has_no_tts_and_nothing_is_synthesised(self):
        draft = await self.ready_draft()
        response, body = await self.render(draft, voice="none")
        self.assertEqual((response.status, body["credits"]), (202, 3 * 50 + 5), body)
        steps = self.row(body["generation_id"])["params"]["quote"]["steps"]
        self.assertEqual(steps["tts"], [])
        await self.settle()
        row = self.row(body["generation_id"])
        self.assertEqual((row["status"], row["charged_credits"]), ("succeeded", 3 * 50 + 5))
        self.assertNotIn("tts1", self.backend.log)
        scenes, music, _ = self.rendered
        self.assertEqual([x["narration"] for x in scenes], [None] * 3)
        self.assertTrue(music)
        self.assertEqual([x["text"] for x in scenes], [s["narration"] for s in SCENES], "subtitles stay")

    def test_schema_and_fingerprints(self):
        base = {"action": "reel_draft", "request_id": "r", "prompt": "кот", "ratio": "9:16"}
        self.assertEqual(reel.validate_form({**base, "genre": "anime"}, mini_app.FormError)["genre"], "anime")
        self.assertIsNone(reel.validate_form(base, mini_app.FormError)["genre"])
        with self.assertRaises(mini_app.FormError):
            reel.validate_form({**base, "genre": "x"}, mini_app.FormError)
        self.assertEqual({k for k in reel.GENRES}, {"pixar", "anime", "comic", "clay", "cinema", "horror"})
        self.assertIn(reel.GENRES["horror"]["title"], reel.script_system(3, "9:16", "horror"))
        self.assertEqual(reel.script_system(3, "9:16", "nope"), reel.script_system(3, "9:16"))
        self.assertEqual(reel.styled("кадр"), "кадр")
        fp = web_jobs.fingerprint
        self.assertNotEqual(fp({**base, "genre": "anime"}), fp({**base, "genre": "pixar"}))
        self.assertNotEqual(fp(base), fp(base, ["hash-of-a-hero-photo"]))
        render = {"action": "reel_render", "model": "wan", "prompt": "", "draft": "d"}
        self.assertNotEqual(fp({**render, "voice": "none"}), fp({**render, "voice": "x"}))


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


# ---------------------------------------------------------------- interactive timeline: reel_scene / reel_stitch
def scene_models():
    return [k for k, spec in mc.ALL.items() if reel.scene_model_ok(spec)]


class TimelineCase(ReelCase):
    async def asyncSetUp(self):
        async def join(paths, out_path, ratio, crossfade=False):
            self.joined = (list(paths), ratio, crossfade)
            if self.join_error:
                raise self.join_error
            with open(out_path, "wb") as handle:
                handle.write(MP4 + b"joined")

        self.join_error, self.joined = None, None
        self.extra = [mock.patch.object(video_stitch, "last_frame_file", mock.AsyncMock(return_value=(REAL_PNG, "image/png"))),
                      mock.patch.object(video_stitch, "join_clips", mock.AsyncMock(side_effect=join))]
        for patch in self.extra:
            patch.start()
        await super().asyncSetUp()

    async def asyncTearDown(self):
        await super().asyncTearDown()
        for patch in self.extra:
            patch.stop()

    async def scene(self, model=None, **over):
        data = {"action": "reel_scene", "model": model or scene_models()[0], "prompt": "кот идёт по улице", "ratio": "9:16", **over}
        response = await self.post(self.form(**data))
        return response, await response.json()

    async def stitch(self, ids, **over):
        data = {"action": "reel_stitch", "model": None, "prompt": None, "clips": json.dumps(ids), **over}
        response = await self.post(self.form(**data))
        return response, await response.json()

    async def made(self, **over):
        response, body = await self.scene(**over)
        self.assertEqual(response.status, 202, body)
        await self.settle()
        return body["generation_id"]


class SceneTests(TimelineCase):
    async def test_first_scene_is_one_priced_clip_without_a_start_frame(self):
        model = scene_models()[0]
        response, body = await self.scene(model)
        self.assertEqual((response.status, body["credits"]), (202, COINS["video"]))
        await self.settle()
        row = self.row(body["generation_id"])
        self.assertEqual((row["status"], row["charged_credits"], row["model_slot"]), ("succeeded", COINS["video"], model))
        self.assertEqual((row["result"]["reel"]["scene"], row["result"]["reel"]["format"], len(row["result"]["files"])), (True, "9:16", 1))
        self.assertIsNone(self.backend.first_frame)
        self.assertEqual(self.paid(), START - COINS["video"])
        video_stitch.last_frame_file.assert_not_awaited()

    async def test_next_scene_starts_from_the_last_frame_on_another_model(self):
        models = scene_models()
        other = next(k for k in models if k != models[0])
        first = await self.made(model=models[0])
        second_resp, body = await self.scene(other, prev=first)
        self.assertEqual(second_resp.status, 202, body)
        await self.settle()
        video_stitch.last_frame_file.assert_awaited_once_with(self.storage.path(self.row(first)["result"]["files"][0]["key"]))
        self.assertEqual(self.backend.first_frame, (REAL_PNG, "image/png"))
        row = self.row(body["generation_id"])
        self.assertEqual((row["status"], row["model_slot"]), ("succeeded", other))
        self.assertEqual(self.paid(), START - 2 * COINS["video"])
        self.assertFalse(any(self.storage.read(i["key"]) for i in row["params"].get("inputs", [])), "the frame copy is removed after delivery")

    async def test_regenerating_needs_a_new_request_and_charges_again_a_retry_does_not(self):
        rid = "req-scene-once"
        a = (await self.scene(request_id=rid))[1]["generation_id"]
        b = (await self.scene(request_id=rid))[1]["generation_id"]
        self.assertEqual(a, b)
        await self.settle()
        self.assertEqual(self.paid(), START - COINS["video"])
        await self.made()
        self.assertEqual(self.paid(), START - 2 * COINS["video"])

    async def test_models_without_a_start_frame_are_refused(self):
        fake = next(k for k, s in mc.ALL.items() if s.model == mc.FACESWAP_VIDEO_MODEL)
        for bad in (fake, "flux", "suno", "no-such-model"):
            self.assertEqual((await self.scene(bad))[0].status, 400, bad)
        self.assertEqual(self.paid(), START)

    async def test_bad_schema(self):
        for bad in ({"ratio": "1:1"}, {"prompt": ""}, {"prev": "x", }, {"prev": str(uuid.uuid4()), "draft": str(uuid.uuid4()), "scene": "1"},
                    {"draft": str(uuid.uuid4()), "scene": "9"}, {"count": "3"}):
            self.assertEqual((await self.scene(**bad))[0].status, 400, bad)

    async def test_foreign_or_unfinished_previous_scene_is_refused_and_nothing_is_reserved(self):
        first = await self.made()
        before, jobs = self.paid(), len(self.db.by_id)
        self.row(first)["user_id"] += 1
        self.assertEqual((await self.scene(prev=first))[0].status, 404)
        self.row(first).update(user_id=self.row(first)["user_id"] - 1, status="running")
        self.assertEqual((await self.scene(prev=first))[0].status, 404)
        self.row(first).update(status="succeeded")
        self.assertEqual((await self.scene(prev=str(uuid.uuid4())))[0].status, 404)
        self.assertEqual((self.paid(), len(self.db.by_id)), (before, jobs))
        video_stitch.last_frame_file.assert_not_awaited()

    async def test_previous_scene_must_have_the_same_format(self):
        first = await self.made()
        self.assertEqual((await self.scene(prev=first, ratio="16:9"))[0].status, 400)

    async def test_a_drafted_keyframe_can_start_a_scene_on_a_chosen_model(self):
        draft_id = await self.ready_draft()
        before = self.paid()
        response, body = await self.scene(draft=draft_id, scene="2")
        self.assertEqual(response.status, 202, body)
        await self.settle()
        self.assertEqual(self.backend.first_frame[0], REAL_PNG)
        self.assertEqual(self.paid(), before - COINS["video"])
        self.row(draft_id)["user_id"] += 1
        self.assertEqual((await self.scene(draft=draft_id, scene="2"))[0].status, 404)

    async def test_failed_scene_refunds_everything(self):
        self.backend.fail = {"video1"}
        response, body = await self.scene()
        self.assertEqual(response.status, 202, body)
        await self.settle()
        self.assertEqual((self.row(body["generation_id"])["status"], self.paid()), ("failed", START))

    async def test_not_enough_coins(self):
        self.db.wallet["paid"] = COINS["video"] - 1
        self.assertEqual((await self.scene())[0].status, 402)
        self.assertEqual(self.paid(), COINS["video"] - 1)

    async def test_scene_quote_endpoint(self):
        response = await self.client.post("/api/web/reel/quote", json={"action": "reel_scene", "prompt": "quote", "model": scene_models()[0], "ratio": "9:16"},
                                          headers={**ORIGIN, "X-CSRF-Token": self.csrf_value})
        self.assertEqual((response.status, (await response.json())["credits"]), (200, COINS["video"]))


class StitchTests(TimelineCase):
    async def two(self):
        return [await self.made(), await self.made()]

    async def test_stitch_joins_own_clips_in_order_and_charges_the_flat_fee(self):
        a, b = await self.two()
        paid = self.paid()
        response, body = await self.stitch([b, a], crossfade="1")
        self.assertEqual((response.status, body["credits"]), (202, reel.STITCH_CREDITS))
        self.assertEqual(self.row(body["generation_id"])["reserved_paid"], reel.STITCH_CREDITS)
        await self.settle()
        row = self.row(body["generation_id"])
        self.assertEqual((row["status"], row["charged_credits"], row["action"]), ("succeeded", reel.STITCH_CREDITS, "reel_stitch"))
        paths, ratio, crossfade = self.joined
        self.assertEqual(paths, [self.storage.path(self.row(i)["result"]["files"][0]["key"]) for i in (b, a)])
        self.assertEqual((ratio, crossfade), ("9:16", True))
        self.assertEqual(self.paid(), paid - reel.STITCH_CREDITS)
        self.assertEqual([f["name"] for f in row["result"]["files"]], ["reel.mp4"])
        self.assertTrue(all(self.storage.read(self.row(i)["result"]["files"][0]["key"]) for i in (a, b)), "scene clips stay in the library")
        self.assertTrue(self.storage.read(row["result"]["files"][0]["key"]))
        self.assertEqual(row["actual_model"], reel.STITCH_MODEL)

    async def test_stitched_reel_can_be_a_clip_again(self):
        a, b = await self.two()
        joined = (await self.stitch([a, b]))[1]["generation_id"]
        await self.settle()
        c = await self.made(prev=joined)
        self.assertEqual(self.backend.first_frame[0], REAL_PNG)
        self.assertEqual((await self.stitch([joined, c]))[0].status, 202)
        await self.settle()

    async def test_foreign_clip_is_refused_and_nothing_is_reserved(self):
        a, b = await self.two()
        before, jobs = self.paid(), len(self.db.by_id)
        self.row(b)["user_id"] += 1
        response, _ = await self.stitch([a, b])
        self.assertEqual((response.status, self.paid(), len(self.db.by_id)), (404, before, jobs))
        self.assertIsNone(self.joined)

    async def test_wrong_kind_unfinished_missing_or_deleted_clips_are_refused(self):
        a, b = await self.two()
        draft = await self.ready_draft()
        for bad in (draft, str(uuid.uuid4())):
            self.assertEqual((await self.stitch([a, bad]))[0].status, 404)
        self.row(b)["status"] = "running"
        self.assertEqual((await self.stitch([a, b]))[0].status, 404)
        self.row(b)["status"] = "succeeded"
        os.remove(self.storage.path(self.row(b)["result"]["files"][0]["key"]))
        self.assertEqual((await self.stitch([a, b]))[0].status, 404)

    async def test_bad_schema_and_mixed_formats(self):
        a, b = await self.two()
        c = await self.made(ratio="16:9")
        for bad in ([a], [a, "x"], [a] * 13, "not-json"):
            payload = bad if isinstance(bad, str) else json.dumps(bad)
            response = await self.post(self.form(**{"action": "reel_stitch", "model": None, "prompt": None, "clips": payload}))
            self.assertEqual(response.status, 400, bad)
        self.assertEqual((await self.stitch([a, b], crossfade="2"))[0].status, 400)
        self.assertEqual((await self.stitch([a, c]))[0].status, 400)
        self.assertEqual((await self.stitch([a, a]))[0].status, 202)   # a pasted copy of a scene reuses its clip
        self.assertEqual((await self.stitch([a, b], trims=json.dumps([[[0, 0.2]], None])))[0].status, 400)

    async def test_retry_reserves_once_and_not_enough_coins_is_402(self):
        a, b = await self.two()
        paid = self.paid()
        first = (await self.stitch([a, b], request_id="req-stitch-1"))[1]["generation_id"]
        again = (await self.stitch([a, b], request_id="req-stitch-1"))[1]["generation_id"]
        self.assertEqual(first, again)
        await self.settle()
        self.assertEqual(self.paid(), paid - reel.STITCH_CREDITS)
        self.db.wallet["paid"] = reel.STITCH_CREDITS - 1
        self.assertEqual((await self.stitch([a, b]))[0].status, 402)

    async def test_a_failed_join_is_kept_for_a_retry_and_never_calls_the_ai(self):
        a, b = await self.two()
        calls = dict(self.backend.counts)
        self.join_error = video_stitch.StitchError("ffmpeg failed")
        response, body = await self.stitch([a, b])
        self.assertEqual(response.status, 202, body)
        await self.settle()
        row = self.row(body["generation_id"])
        self.assertEqual(row["status"], "reconciliation")
        self.assertEqual(self.backend.counts, calls)
        self.assertTrue(all(self.storage.read(self.row(i)["result"]["files"][0]["key"]) for i in (a, b)))

    async def test_gone_clip_at_run_time_refunds_the_fee(self):
        a, b = await self.two()
        paid = self.paid()
        await self.stop_workers()
        response, body = await self.stitch([a, b])
        self.assertEqual(response.status, 202, body)
        os.remove(self.storage.path(self.row(b)["result"]["files"][0]["key"]))
        await self.run_job(body["generation_id"])
        self.assertEqual((self.row(body["generation_id"])["status"], self.paid()), ("failed", paid))
        self.assertIsNone(self.joined)

    async def test_stitch_quote_endpoint(self):
        a, b = await self.two()
        response = await self.client.post("/api/web/reel/quote", json={"action": "reel_stitch", "clips": json.dumps([a, b]), "crossfade": "0"},
                                          headers={**ORIGIN, "X-CSRF-Token": self.csrf_value})
        self.assertEqual((response.status, (await response.json())["credits"]), (200, reel.STITCH_CREDITS))


class JoinCommandTests(unittest.IsolatedAsyncioTestCase):
    async def run_join(self, infos, crossfade):
        calls = []

        async def fake(*args, **kw):
            calls.append(args)
            with open(args[-1], "wb") as handle:
                handle.write(b"x")

        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(video_stitch, "_ffmpeg", fake), \
                mock.patch.object(video_stitch, "probe", mock.AsyncMock(side_effect=infos)):
            await video_stitch.join_clips(["a.mp4", "b.mp4", "c.mp4"][:len(infos)], os.path.join(tmp, "out.mp4"), "9:16", crossfade)
        return calls[0]

    async def test_trims_cut_a_middle_fragment_and_join_the_rest(self):
        info = {"duration": 5.0, "video": True, "audio": True}
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(video_stitch, "_ffmpeg", mock.AsyncMock(side_effect=lambda *a, **k: pathlib.Path(a[-1]).write_bytes(b"x"))) as ff, \
                mock.patch.object(video_stitch, "probe", mock.AsyncMock(side_effect=[info, info])):
            await video_stitch.join_clips(["a.mp4", "b.mp4"], os.path.join(tmp, "out.mp4"), "9:16", False, trims=[[(0, 1.5), (3, 5)], None])
        graph = ff.call_args.args[ff.call_args.args.index("-filter_complex") + 1]
        self.assertIn("split=2", graph)
        self.assertIn("trim=start=0.000:end=1.500", graph)
        self.assertIn("trim=start=3.000:end=5.000", graph)
        self.assertIn("concat=n=3:", graph)   # two kept pieces of clip 1 + clip 2

    def test_trim_schema_rejects_overlaps_and_slivers(self):
        self.assertEqual(reel._parse_trims("[null,[[0,2],[3,5]]]", 2), [None, [(0.0, 2.0), (3.0, 5.0)]])
        for bad in ("[[[0,0.2]],null]", "[[[0,3],[2,4]],null]", "[null]", "x", "[[[0,1]]]"):
            self.assertIsNone(reel._parse_trims(bad, 2), bad)

    async def test_crossfade_chain_offsets_and_audio(self):
        info = {"duration": 5.0, "video": True, "audio": True}
        args = await self.run_join([info, info, info], True)
        graph = args[args.index("-filter_complex") + 1]
        self.assertIn("xfade=transition=fade:duration=0.5:offset=4.500", graph)
        self.assertIn("offset=9.000", graph)
        self.assertEqual(graph.count("acrossfade"), 2)
        self.assertIn("scale=1080:1920", graph)

    async def test_plain_join_is_normalized_and_drops_sound_unless_every_clip_has_it(self):
        mute = {"duration": 5.0, "video": True, "audio": False}
        args = await self.run_join([mute, {**mute, "audio": True}], False)
        graph = args[args.index("-filter_complex") + 1]
        self.assertIn("concat=n=2:v=1:a=0", graph)
        self.assertIn("-an", args)
        self.assertNotIn("xfade", graph)

    async def test_short_or_unreadable_clips_fall_back_or_fail(self):
        short = {"duration": 0.8, "video": True, "audio": True}
        graph = (await self.run_join([short, short], True))
        self.assertNotIn("xfade", graph[graph.index("-filter_complex") + 1])
        with self.assertRaises(video_stitch.StitchError):
            await self.run_join([short, {"duration": 0, "video": False, "audio": False}], False)
        with self.assertRaises(video_stitch.StitchError):
            await video_stitch.join_clips(["a.mp4"], "out.mp4", "9:16")


class TimelineSchemaTests(unittest.TestCase):
    def test_scene_model_eligibility_excludes_faceswap_and_non_video(self):
        ok = scene_models()
        self.assertTrue(ok)
        self.assertFalse([k for k in ok if mc.ALL[k].model == mc.FACESWAP_VIDEO_MODEL or mc.ALL[k].provider == "vmodel"])
        self.assertFalse(reel.scene_model_ok(mc.ALL["flux"]))

    def test_landing_menu_links_to_the_reel_studio(self):
        html = open(os.path.join(os.path.dirname(__file__), "..", "landing.html"), encoding="utf-8").read()
        menu = html[html.index('id="ddm"'):html.index("</nav>", html.index('id="ddm"'))]
        self.assertIn('href="/studio#reel"', menu)
        self.assertIn("Мультфильмы, короткометражки по истории, видеоконструктор и склейка сцен", menu)

    def test_the_duplicate_composer_pill_is_gone_but_the_sidebar_entry_stays(self):
        html = open(os.path.join(os.path.dirname(__file__), "..", "app.html"), encoding="utf-8").read()
        self.assertNotIn("textContent:'Рилсы и фильмы','aria-selected'", html)
        self.assertIn("['reel','clap','Рилсы и фильмы']", html)
        self.assertNotIn(">10 сек", html)
