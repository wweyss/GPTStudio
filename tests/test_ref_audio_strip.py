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
                await jobs._strip_ref_audio({"audio": False, "refs": [{"key": key, "role": "ref_video"}]}, SimpleNamespace(audio=True))
            self.assertEqual(storage.read(key), b"with-music")


if __name__ == "__main__":
    unittest.main()
