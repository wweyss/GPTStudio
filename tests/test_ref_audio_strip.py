"""Reference clips lose their audio stream before the provider sees them when the request is muted (or a trend job), and keep it otherwise."""
import asyncio
import os
import shutil
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

import video_stitch
import web_jobs
from web_storage import ResultStorage


class StripAudioTests(unittest.IsolatedAsyncioTestCase):
    async def test_ffmpeg_args_copy_video_and_drop_audio(self):
        calls = []

        async def fake(*args, **kw):
            calls.append(args)
            open(args[-1], "wb").write(b"silent")

        with tempfile.TemporaryDirectory() as d, mock.patch.object(video_stitch, "_ffmpeg", fake):
            out = await video_stitch.strip_audio("in.mp4", os.path.join(d, "o.mp4"))
            self.assertEqual(open(out, "rb").read(), b"silent")
        a = calls[0]
        self.assertIn("-an", a)
        self.assertEqual(a[a.index("-c:v") + 1], "copy")
        self.assertNotIn("-c:a", a)

    async def run_case(self, params, audio_spec=True):
        with tempfile.TemporaryDirectory() as d:
            storage = ResultStorage(d)
            key = storage.save(b"with-music", "video/mp4")
            jobs = object.__new__(web_jobs.WebJobs)
            jobs.storage = storage
            params = {**params, "refs": [{"key": key, "mime": "video/mp4", "role": "ref_video"}]}

            async def fake(src, out):
                open(out, "wb").write(b"silent")
                return out

            with mock.patch.object(video_stitch, "strip_audio", fake):
                await jobs._strip_ref_audio(params, SimpleNamespace(audio=audio_spec))
            return storage.read(key)

    async def test_muted_request_is_stripped(self):
        self.assertEqual(await self.run_case({"audio": False}), b"silent")

    async def test_trend_job_is_stripped(self):
        self.assertEqual(await self.run_case({"trend": 5}), b"silent")

    async def test_sound_request_keeps_audio(self):
        self.assertEqual(await self.run_case({"audio": True}), b"with-music")
        self.assertEqual(await self.run_case({}), b"with-music")

    async def test_failure_keeps_original(self):
        with tempfile.TemporaryDirectory() as d:
            storage = ResultStorage(d)
            key = storage.save(b"with-music", "video/mp4")
            jobs = object.__new__(web_jobs.WebJobs)
            jobs.storage = storage

            async def boom(src, out):
                raise video_stitch.StitchError("x")

            with mock.patch.object(video_stitch, "strip_audio", boom):
                with self.assertRaises(web_jobs.AIError):   # fail closed: the job is refunded, the music is never sent
                    await jobs._strip_ref_audio({"audio": False, "refs": [{"key": key, "role": "ref_video"}]}, SimpleNamespace(audio=True))

    async def test_muted_job_requests_no_sound_and_strips(self):
        with tempfile.TemporaryDirectory() as d:
            storage = ResultStorage(d)
            key = storage.save(b"with-music", "video/mp4")
            seen = {}

            async def video(model, prompt, duration, resolution, **kw):
                seen.update(kw, clip=storage.read(key))
                return SimpleNamespace(data=b"v", filename="v.mp4", api_usd=None)

            jobs = object.__new__(web_jobs.WebJobs)
            jobs.storage = storage
            jobs.backend = SimpleNamespace(video=video)
            jobs._read_inputs = lambda *a, **k: []
            jobs._reference_links = lambda *a, **k: [("ref_video", "https://x/y.mp4")]
            jobs._call = lambda fn, *a, **k: fn(*a, **k)
            jobs._remember = lambda job: None
            jobs._media = lambda *a, **k: {}
            jobs._mux_trend_audio = lambda params, result: _done(result)
            jobs.actual_credits = lambda *a: _done(1)

            async def fake(src, out):
                open(out, "wb").write(b"silent")
                return out

            spec = SimpleNamespace(audio=True, duration=5, resolution="480p")
            params = {"audio": False, "refs": [{"key": key, "role": "ref_video"}]}
            with mock.patch.object(video_stitch, "strip_audio", fake), mock.patch.object(web_jobs.mc, "video_units", lambda *a: 1):
                await jobs._provide_video({"prompt": "p"}, spec, SimpleNamespace(model="m"), params)
            self.assertIs(seen["audio"], False)
            self.assertEqual(seen["clip"], b"silent")

    def test_copyright_rejection_has_its_own_message(self):
        for raw in ("output audio may be related to copyright restrictions", "Copyright restrictions"):
            self.assertEqual(web_jobs.classify_error(web_jobs.AIError(raw))[0], web_jobs.ERROR_COPYRIGHT)
        self.assertIn("Без звука", web_jobs.ERROR_COPYRIGHT)
        self.assertEqual(web_jobs.classify_error(web_jobs.AIError("safety filter"))[0], web_jobs.ERROR_SAFETY)

    async def test_extract_audio_is_aac_and_none_without_audio(self):
        calls = []

        async def fake(*args, **kw):
            calls.append(args)
            open(args[-1], "wb").write(b"aac")

        async def has(path):
            return {"audio": True}

        async def none(path):
            return {"audio": False}

        with tempfile.TemporaryDirectory() as d, mock.patch.object(video_stitch, "_ffmpeg", fake):
            with mock.patch.object(video_stitch, "probe", has):
                out = await video_stitch.extract_audio("in.mp4", os.path.join(d, "a.m4a"))
                self.assertEqual(open(out, "rb").read(), b"aac")
            with mock.patch.object(video_stitch, "probe", none):
                self.assertIsNone(await video_stitch.extract_audio("in.mp4", os.path.join(d, "b.m4a")))
        a = calls[0]
        self.assertIn("-vn", a)
        self.assertEqual(a[a.index("-c:a") + 1], "aac")
        self.assertEqual(len(calls), 1)

    async def test_trend_without_audio_key_muxes_the_reference_sound(self):
        with tempfile.TemporaryDirectory() as d:
            storage = ResultStorage(d)
            clip = storage.save(b"with-music", "video/mp4")
            made = storage.save(b"result", "video/mp4")
            seen, muxed = {}, {}

            async def video(model, prompt, duration, resolution, **kw):
                seen.update(kw, clip=storage.read(clip))
                return SimpleNamespace(data=b"v", filename="v.mp4", api_usd=None)

            async def extract(src, out):
                open(out, "wb").write(b"ref-aac")
                return out

            async def strip(src, out):
                open(out, "wb").write(b"silent")
                return out

            async def mux(v, a, out):
                muxed["audio"] = open(a, "rb").read()
                open(out, "wb").write(b"final")

            async def trend(_id):
                return {"enabled": True, "audio_key": None}

            jobs = object.__new__(web_jobs.WebJobs)
            jobs.storage = storage
            jobs.db = SimpleNamespace(get_site_trend=trend)
            jobs.backend = SimpleNamespace(video=video)
            jobs._read_inputs = lambda *a, **k: []
            jobs._reference_links = lambda *a, **k: []
            jobs._call = lambda fn, *a, **k: fn(*a, **k)
            jobs._remember = lambda job: None
            jobs._media = lambda *a, **k: {"stored": {"files": [{"key": made, "mime": "video/mp4"}]}}
            jobs._store = lambda data, mime: storage.save(data, mime)
            jobs.actual_credits = lambda *a: _done(1)
            spec = SimpleNamespace(audio=True, audio_toggle=True, duration=5, resolution="480p")
            params = {"trend": 7, "refs": [{"key": clip, "role": "ref_video"}]}
            with mock.patch.object(video_stitch, "extract_audio", extract), mock.patch.object(video_stitch, "strip_audio", strip), \
                    mock.patch.object(video_stitch, "mux_audio", mux), mock.patch.object(web_jobs.mc, "video_units", lambda *a: 1):
                result = await jobs._provide_video({"prompt": "p"}, spec, SimpleNamespace(model="m"), params)
            self.assertIs(seen["audio"], False)          # silent upstream
            self.assertEqual(seen["clip"], b"silent")    # the clip's music never leaves
            self.assertEqual(muxed["audio"], b"ref-aac") # the original sound goes back on the result
            self.assertEqual(storage.read(result["stored"]["files"][0]["key"]), b"final")
            self.assertNotIn("_ref_audio", params)

    async def test_keep_ref_audio_studio_job_is_silent_upstream_and_muxes_original(self):
        with tempfile.TemporaryDirectory() as d:
            storage = ResultStorage(d)
            clip = storage.save(b"with-music", "video/mp4")
            made = storage.save(b"result", "video/mp4")
            seen, muxed = {}, {}

            async def video(model, prompt, duration, resolution, **kw):
                seen.update(kw, clip=storage.read(clip))
                return SimpleNamespace(data=b"v", filename="v.mp4", api_usd=None)

            async def extract(src, out):
                open(out, "wb").write(b"ref-aac")
                return out

            async def strip(src, out):
                open(out, "wb").write(b"silent")
                return out

            async def mux(v, a, out):
                muxed["audio"] = open(a, "rb").read()
                open(out, "wb").write(b"final")

            async def no_trend(_id):
                raise AssertionError("a Studio job has no trend card")

            jobs = object.__new__(web_jobs.WebJobs)
            jobs.storage = storage
            jobs.db = SimpleNamespace(get_site_trend=no_trend)
            jobs.backend = SimpleNamespace(video=video)
            jobs._read_inputs = lambda *a, **k: []
            jobs._reference_links = lambda *a, **k: []
            jobs._call = lambda fn, *a, **k: fn(*a, **k)
            jobs._remember = lambda job: None
            jobs._media = lambda *a, **k: {"stored": {"files": [{"key": made, "mime": "video/mp4"}]}}
            jobs._store = lambda data, mime: storage.save(data, mime)
            jobs.actual_credits = lambda *a: _done(1)
            spec = SimpleNamespace(audio=True, audio_toggle=True, duration=5, resolution="480p")
            params = {"keep_ref_audio": True, "audio": False, "refs": [{"key": clip, "role": "ref_video"}]}
            with mock.patch.object(video_stitch, "extract_audio", extract), mock.patch.object(video_stitch, "strip_audio", strip), \
                    mock.patch.object(video_stitch, "mux_audio", mux), mock.patch.object(web_jobs.mc, "video_units", lambda *a: 1):
                result = await jobs._provide_video({"prompt": "p"}, spec, SimpleNamespace(model="m"), params)
            self.assertIs(seen["audio"], False)
            self.assertEqual(seen["clip"], b"silent")
            self.assertEqual(muxed["audio"], b"ref-aac")
            self.assertEqual(storage.read(result["stored"]["files"][0]["key"]), b"final")
            self.assertNotIn("_ref_audio", params)

    def test_keep_ref_audio_fingerprint_and_persistence(self):
        base = {"action": "video", "model": "seedance", "prompt": "cat"}
        keep = web_jobs.fingerprint({**base, "audio": False, "keep_ref_audio": True})
        self.assertNotEqual(keep, web_jobs.fingerprint({**base, "audio": False}))
        self.assertNotEqual(keep, web_jobs.fingerprint({**base, "audio": True}))
        self.assertNotEqual(keep, web_jobs.fingerprint(base))
        src = open(web_jobs.__file__, encoding="utf-8").read()
        self.assertIn('"keep_ref_audio": True if form.get("keep_ref_audio") else None', src)

    async def test_keep_ref_audio_prefers_the_reference_recording(self):
        with tempfile.TemporaryDirectory() as d:
            storage = ResultStorage(d)
            clip = storage.save(b"with-music", "video/mp4")
            rec = storage.save(b"my-voice", "audio/mpeg")
            jobs = object.__new__(web_jobs.WebJobs)
            jobs.storage = storage
            params = {"keep_ref_audio": True, "refs": [{"key": clip, "role": "ref_video"}, {"key": rec, "role": "ref_audio"}]}

            async def boom(*a):
                raise AssertionError("the clip's sound must not be extracted when a recording is attached")

            with mock.patch.object(video_stitch, "extract_audio", boom):
                await jobs._extract_ref_audio(params, d)
            self.assertEqual(open(params["_ref_audio"], "rb").read(), b"my-voice")
            with mock.patch.object(web_jobs.signed_input, "url", lambda key: "https://x/" + key):
                roles = [r for r, _ in jobs._reference_links(params)]
            self.assertEqual(roles, ["ref_video"])   # the recording is muxed, never sent upstream

    def test_muted_and_unmuted_fingerprints_differ(self):
        base = {"action": "video", "model": "seedance", "prompt": "cat"}
        muted = web_jobs.fingerprint({**base, "audio": False})
        self.assertNotEqual(muted, web_jobs.fingerprint({**base, "audio": True}))
        self.assertNotEqual(muted, web_jobs.fingerprint(base))

    def test_mute_flag_is_persisted_in_job_params(self):
        src = open(web_jobs.__file__, encoding="utf-8").read()
        self.assertIn('"audio": False if form.get("audio") is False else None', src)


async def _done(value):
    return value


if __name__ == "__main__":
    unittest.main()
