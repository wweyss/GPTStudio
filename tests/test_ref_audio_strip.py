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
