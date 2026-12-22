"""Kie.ai reference media formats: extension in signed links, WEBP / HEIC -> JPEG, container / codec checks, the Russian format error.
No network, no paid calls."""
import asyncio
import io
import os
import struct
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(__file__))

import kie_client
import mini_app
import signed_input
from test_video_references import mp4
from web_storage import EXT

SECRET = {"WEB_SESSION_SECRET": "x" * 40, "WEB_BASE_URL": "https://example.test"}


def box(kind, payload):
    return struct.pack(">I4s", 8 + len(payload), kind) + payload


def clip(video=b"avc1", audio=b"mp4a", brand=b"isom"):
    def trak(handler, codec):
        stsd = box(b"stsd", struct.pack(">II", 0, 1) + box(codec, b"\x00" * 8))
        return box(b"trak", box(b"mdia", box(b"hdlr", b"\x00" * 8 + handler + b"\x00" * 13) + box(b"minf", box(b"stbl", stsd))))
    mvhd = box(b"mvhd", struct.pack(">IIIII", 0, 0, 0, 1000, 5000) + b"\x00" * 80)
    return box(b"ftyp", brand + b"\x00" * 4) + box(b"moov", mvhd + trak(b"vide", video) + trak(b"soun", audio))


def photo(fmt):
    from PIL import Image
    out = io.BytesIO()
    Image.new("RGBA", (2000, 1000), (200, 10, 10, 255)).save(out, fmt)
    return out.getvalue()


class SignedLinks(unittest.TestCase):
    def test_path_ends_with_the_files_extension(self):
        with mock.patch.dict(os.environ, SECRET):
            for ext in EXT.values():
                key = f"ab/file.{ext}"
                link = signed_input.url(key)
                self.assertTrue(link.split("?")[0].endswith("." + ext), link)
                self.assertEqual(signed_input.verify(link.rsplit("/", 1)[1]), key)

    def test_extension_must_match_and_plain_tokens_still_work(self):
        with mock.patch.dict(os.environ, SECRET):
            token = signed_input.sign("ab/file.jpg")
            self.assertEqual(signed_input.verify(token), "ab/file.jpg")
            self.assertIsNone(signed_input.verify(token + ".mp4"))


class Normalisation(unittest.TestCase):
    def check(self, data):
        out, mime, _ = mini_app.check_reference_media("ref_image", data, 2, 15)
        self.assertEqual((mime, out[:3]), ("image/jpeg", b"\xff\xd8\xff"))

    def test_webp_becomes_jpeg(self):
        self.check(photo("WEBP"))

    def test_heic_becomes_jpeg(self):
        try:
            from pillow_heif import register_heif_opener
        except ImportError:
            self.skipTest("pillow-heif is not installed")
        register_heif_opener()
        self.check(photo("HEIF"))


class Rejections(unittest.TestCase):
    def assert_format_error(self, name, data, **kw):
        with self.assertRaises(mini_app.FormError) as caught:
            mini_app.check_reference_media(name, data, 2, 15, **kw)
        self.assertIn(kie_client.FILE_TYPE_ERROR, str(caught.exception))

    def test_bad_files(self):
        self.assert_format_error("ref_image", b"GIF89a" + b"\x00" * 20)
        self.assert_format_error("ref_image", b"\x00\x00\x00\x18ftypheic" + b"\x00" * 20)   # broken HEIC
        self.assert_format_error("ref_video", b"\x1aE\xdf\xa3" + b"\x00" * 40)   # MKV / WEBM
        self.assert_format_error("ref_video", clip(video=b"hvc1"), mov=True)
        self.assert_format_error("ref_video", clip(audio=b"Opus"))

    def test_h264_mp4_and_mov_only_where_supported(self):
        self.assertEqual(mini_app.check_reference_media("ref_video", clip(), 2, 15)[1:], ("video/mp4", 5.0))
        self.assertEqual(mini_app.check_reference_media("ref_video", mp4(5), 2, 15)[1], "video/mp4")
        mov = clip(brand=b"qt  ")
        self.assertEqual(mini_app.check_reference_media("ref_video", mov, 2, 15, mov=True)[1], "video/quicktime")
        self.assert_format_error("ref_video", mov)


class ProviderRejection(unittest.TestCase):
    def test_file_type_not_supported_is_translated(self):
        class Response:
            status = 200

            async def json(self):
                return {"code": 422, "msg": "File type not supported"}

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

        session = mock.Mock(request=mock.Mock(return_value=Response()))
        with self.assertRaises(kie_client.AIError) as caught:
            asyncio.run(kie_client.create_task(session, "kling-2.6/motion-control", {}))
        self.assertEqual(str(caught.exception), kie_client.FILE_TYPE_ERROR)

    def test_failed_task_is_translated(self):
        async def failed(*args, **kw):
            return {"state": "fail", "failMsg": "File type not supported"}

        with mock.patch.object(kie_client, "_json_request", failed), self.assertRaises(kie_client.AIError) as caught:
            asyncio.run(kie_client.wait_task(None, "task-123456"))
        self.assertEqual(str(caught.exception), kie_client.FILE_TYPE_ERROR)


if __name__ == "__main__":
    unittest.main()
