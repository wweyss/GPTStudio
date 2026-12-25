import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, AsyncMock, patch

import video_stitch as vs
import vmodel_client as vm


class SwapTransport(unittest.IsolatedAsyncioTestCase):
    async def test_unconfirmed_creation_is_never_repeated(self):
        for status in (503, 200):
            session = MagicMock()
            response = session.post.return_value.__aenter__.return_value
            response.status = status
            response.json = AsyncMock(return_value={"code": 200, "result": {}})
            with patch.object(vm, "proxy_url", return_value=None), patch.object(vm, "_auth", return_value={}):
                with self.assertRaises(vm.UnknownOutcome):
                    await vm.with_retry(lambda: vm._create(session, vm.DETECT, {}))
            session.post.assert_called_once()

    async def test_wrong_task_cannot_supply_a_result(self):
        session = MagicMock()
        response = session.get.return_value.__aenter__.return_value
        response.status = 200
        response.json = AsyncMock(return_value={"result": {"task_id": "foreign", "status": "succeeded"}})
        with patch.object(vm, "proxy_url", return_value=None), patch.object(vm, "_auth", return_value={}):
            with self.assertRaises(vm.UnknownOutcome):
                await vm._wait(session, "expected", 0, 0)


@unittest.skipUnless(vs.available() and shutil.which("ffprobe"), "FFmpeg required")
class SwapAudio(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory() as root:
            cls.clips = []
            for duration, sound in [(2, False), (2, True), (4, True)]:
                path = Path(root) / f"{len(cls.clips)}.mp4"
                args = ["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", f"color=s=64x64:d={duration}"]
                if sound:
                    args += ["-f", "lavfi", "-i", "sine=frequency=440:duration=1", "-c:a", "aac"]
                subprocess.run([*args, "-c:v", "mpeg4", str(path)], check=True)
                cls.clips.append(path.read_bytes())

    async def test_short_audio_does_not_trim_video(self):
        silent, original, _ = self.clips
        store = MagicMock()
        store.read.return_value = original
        out = await vs.restore_swap_audio(silent, store, [{"role": "ref_video", "key": "clip"}])
        store.read.assert_called_once_with("clip")
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "out.mp4"
            path.write_bytes(out)
            info = await vs.probe(str(path))
            self.assertTrue(info["audio"] and info["video"])
            self.assertAlmostEqual(info["duration"], 2, delta=0.1)

    async def test_existing_audio_silent_template_and_mismatch(self):
        silent, original, longer = self.clips
        store = MagicMock()
        refs = [{"role": "ref_video", "key": "clip"}]
        self.assertIs(await vs.restore_swap_audio(original, store, refs), original)
        store.read.assert_not_called()
        for source in (silent, longer, None):
            store.read.return_value = source
            self.assertIs(await vs.restore_swap_audio(silent, store, refs), silent)
