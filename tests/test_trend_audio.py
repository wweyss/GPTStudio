"""Optional audio track of a trend card (`audio`): validation, `?part=audio`, removal, and the safe mux onto a finished video."""
import asyncio
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

import video_stitch
import web_jobs
from test_admin_trends_refs import MP4, PNG, AdminTrendCase
from web_storage import ResultStorage

MP3 = b"ID3\x03\x00\x00\x00\x00\x00\x00" + b"\x00" * 64
WAV = b"RIFF\x24\x00\x00\x00WAVEfmt " + b"\x00" * 32
M4A = b"\x00\x00\x00\x20ftypM4A \x00\x00\x00\x00" + b"\x00" * 32


class AudioTrackTests(AdminTrendCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.env = mock.patch.dict(os.environ, {"ADMIN_IDS": "777"})
        self.env.start()
        self.db.tg[self.uid] = 777

    async def asyncTearDown(self):
        self.env.stop()
        await super().asyncTearDown()

    async def send(self, audio=None, tid=None, **over):
        fields = {"placement": "trend", "kind": "video", "title": "Трек", "prompt": "танцует", "model": ""}
        fields.update(over)
        fd = self.form(**fields)
        if tid is None:
            fd.add_field("media", MP4 if fields["kind"] == "video" else PNG, filename="a.mp4", content_type="video/mp4")
        if audio is not None:
            fd.add_field("audio", audio, filename="a.mp3", content_type="audio/mpeg")
        url = "/api/web/admin/site-trends" + (f"/{tid}" if tid else "")
        return await (self.client.put if tid else self.client.post)(url, data=fd, headers=await self.hdr_csrf())

    def store(self):
        return ResultStorage(os.path.join(self.platform.config.storage_path, "site"))

    async def test_audio_round_trip_and_cleanup(self):
        for blob, mime in ((MP3, "audio/mpeg"), (WAV, "audio/wav"), (M4A, "audio/mp4")):
            r = await self.send(blob)
            self.assertEqual(r.status, 201, await r.text())
            item = (await r.json())["item"]
            self.assertIn("part=audio", item["audio_url"])
            row = self.db.cards[item["id"]]
            self.assertEqual(row["audio_mime"], mime)
            got = await self.client.get(item["audio_url"])
            self.assertEqual((got.status, got.content_type, await got.read()), (200, mime, blob))
            public = (await (await self.client.get("/api/public/site-trends?placement=trend")).json())["items"]
            self.assertIn(item["audio_url"], [i.get("audio_url") for i in public])
            path = self.store().path(row["audio_key"])
            self.assertEqual((await self.client.delete(f"/api/web/admin/site-trends/{item['id']}", headers=await self.hdr_csrf())).status, 200)
            self.assertFalse(os.path.isfile(path))
            self.assertEqual((await self.client.get(item["audio_url"])).status, 404)

    async def test_card_without_track_has_no_audio_url(self):
        item = (await (await self.send()).json())["item"]
        self.assertNotIn("audio_url", item)
        self.assertEqual((await self.client.get(f"/api/public/site-trends/{item['id']}/media?part=audio")).status, 404)

    async def test_bad_tracks_are_refused_and_nothing_is_stored(self):
        for blob, over in ((PNG, {}), (b"not audio at all", {}), (MP3 + b"\x00" * (10 * 1024 * 1024), {}), (MP3, {"kind": "image"})):
            self.assertEqual((await self.send(blob, **over)).status, 400, over)
        self.assertEqual(self.db.cards, {})

    async def test_replacing_drops_the_old_file(self):
        item = (await (await self.send(MP3)).json())["item"]
        first = self.store().path(self.db.cards[item["id"]]["audio_key"])
        self.assertEqual((await self.send(WAV, tid=item["id"])).status, 200)
        second = self.store().path(self.db.cards[item["id"]]["audio_key"])
        self.assertEqual((os.path.isfile(first), os.path.isfile(second)), (False, True))


class MuxTests(unittest.IsolatedAsyncioTestCase):
    async def test_mux_audio_builds_the_expected_ffmpeg_call(self):
        calls = []

        async def fake(*args, **kw):
            calls.append(args)
            open(args[-1], "wb").write(b"muxed")
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(video_stitch, "_ffmpeg", fake):
            out = os.path.join(tmp, "o.mp4")
            await video_stitch.mux_audio("v.mp4", "a.mp3", out)
            self.assertEqual(open(out, "rb").read(), b"muxed")
        a = calls[0]
        for needle in ("-map", "0:v", "1:a", "copy", "aac", "-shortest"):
            self.assertIn(needle, a)

    async def test_mux_audio_rejects_an_empty_output(self):
        async def fake(*args, **kw):
            open(args[-1], "wb").close()
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(video_stitch, "_ffmpeg", fake):
            with self.assertRaises(video_stitch.StitchError):
                await video_stitch.mux_audio("v.mp4", "a.mp3", os.path.join(tmp, "o.mp4"))

    async def run_job_mux(self, mux):
        with tempfile.TemporaryDirectory() as tmp:
            private, site = ResultStorage(tmp), ResultStorage(os.path.join(tmp, "site"))
            vkey, akey = private.save(b"video", "video/mp4"), site.save(MP3, "audio/mpeg")
            row = {"id": 5, "enabled": True, "audio_key": akey}
            db = SimpleNamespace(get_site_trend=mock.AsyncMock(return_value=row))
            stub = SimpleNamespace(db=db, storage=private, _store=private.save)
            result = {"stored": {"files": [{"key": vkey, "mime": "video/mp4", "name": "v.mp4"}]}}
            with mock.patch.object(video_stitch, "mux_audio", mux):
                out = await web_jobs.WebJobs._mux_trend_audio(stub, {"trend": 5}, result)
            key = out["stored"]["files"][0]["key"]
            return vkey, key, private.read(key), os.path.isfile(private.path(vkey))

    async def test_a_successful_mux_replaces_the_video(self):
        async def ok(video, audio, out):
            open(out, "wb").write(b"with-sound")
        vkey, key, data, old_exists = await self.run_job_mux(ok)
        self.assertNotEqual(key, vkey)
        self.assertEqual((data, old_exists), (b"with-sound", False))

    async def test_any_mux_failure_delivers_the_plain_video(self):
        async def bad(video, audio, out):
            raise video_stitch.StitchError("boom")
        vkey, key, data, old_exists = await self.run_job_mux(bad)
        self.assertEqual((key, data, old_exists), (vkey, b"video", True))

    async def test_no_trend_means_no_change(self):
        result = {"stored": {"files": [{"key": "k", "mime": "video/mp4"}]}}
        self.assertIs(await web_jobs.WebJobs._mux_trend_audio(SimpleNamespace(), {}, result), result)


if __name__ == "__main__":
    unittest.main()
