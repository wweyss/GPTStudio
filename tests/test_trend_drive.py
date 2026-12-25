"""Motion Control trend cards: the admin-uploaded motion clip (`drive`), its validation, `?part=drive` and removal with the card."""
import os
import struct
import unittest
from unittest import mock

import models_catalog as mc
from test_admin_trends_refs import MP4, PNG, AdminTrendCase

KEY = "kling26mc_720"


def clip(seconds):
    """A minimal real MP4 (ftyp + moov/mvhd) of the given length."""
    def box(kind, body):
        return struct.pack(">I4s", 8 + len(body), kind) + body
    mvhd = box(b"mvhd", b"\x00" * 12 + struct.pack(">II", 1000, int(seconds * 1000)) + b"\x00" * 80)
    return box(b"ftyp", b"mp42\x00\x00\x00\x00mp42") + box(b"moov", mvhd)


class DriveClipTests(AdminTrendCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.env = mock.patch.dict(os.environ, {"ADMIN_IDS": "777"})
        self.env.start()
        self.db.tg[self.uid] = 777

    async def asyncTearDown(self):
        self.env.stop()
        await super().asyncTearDown()

    async def send(self, drive=None, tid=None, media=True, **over):
        fields = {"placement": "trend", "kind": "video", "title": "Танец", "prompt": "танцует", "model": KEY}
        fields.update(over)
        fd = self.form(**fields)
        if media and tid is None:
            fd.add_field("media", MP4 if fields["kind"] == "video" else PNG, filename="a.mp4", content_type="video/mp4")
        if drive is not None:
            fd.add_field("drive", drive, filename="d.mp4", content_type="video/mp4")
        url = "/api/web/admin/site-trends" + (f"/{tid}" if tid else "")
        return await (self.client.put if tid else self.client.post)(url, data=fd, headers=await self.hdr_csrf())

    def files(self):
        row = next(iter(self.db.cards.values()))
        store = self.site_store()
        return row, os.path.isfile(store.path(row["drive_key"]))

    def site_store(self):
        from web_storage import ResultStorage
        return ResultStorage(os.path.join(self.platform.config.storage_path, "site"))

    async def test_one_upload_has_separate_preview_and_source(self):
        r = await self.send(clip(5), media=False, model="faceswap_multi", preview_from_drive="1")
        self.assertEqual(r.status, 201, await r.text())
        row, exists = self.files()
        self.assertTrue(exists)
        self.assertFalse(row["enabled"])
        self.assertNotEqual(row["media_key"], row["drive_key"])
        self.assertEqual(self.site_store().read(row["media_key"]), clip(5))
        r = await self.send(clip(5), media=False, model="faceswap_video", preview_from_drive="1")
        self.assertEqual(r.status, 400)
        r = await self.client.get("/api/admin/site-trends")
        self.assertFalse((await r.json())["items"][0]["roles_ready"])

    async def test_two_faces_require_private_scan_before_publish(self):
        r = await self.send(clip(2), model="faceswap_multi", prompt="", enabled="1")
        self.assertEqual(r.status, 201, await r.text())
        item = (await r.json())["item"]
        self.assertFalse(item["enabled"])
        self.assertNotIn("drive_url", item)
        preview = await self.client.get(item["media_url"])
        self.assertEqual(preview.status, 200)
        self.assertIn("no-store", preview.headers["Cache-Control"])
        r = await self.send(tid=item["id"], model="faceswap_multi", enabled="1")
        self.assertEqual(r.status, 409)
        self.db.tg.clear()
        self.assertNotEqual((await self.client.get(item["media_url"])).status, 200)

    async def test_clip_is_saved_served_and_deleted_with_the_card(self):
        r = await self.send(clip(10))
        self.assertEqual(r.status, 201, await r.text())
        item = (await r.json())["item"]
        self.assertIn("part=drive", item["drive_url"])
        row, exists = self.files()
        self.assertTrue(exists)
        self.assertEqual(row["drive_mime"], "video/mp4")
        got = await self.client.get(item["drive_url"])
        self.assertEqual((got.status, got.content_type, await got.read()), (200, "video/mp4", clip(10)))
        public = (await (await self.client.get("/api/public/site-trends?placement=trend")).json())["items"][0]
        self.assertEqual(public["drive_url"], item["drive_url"])
        path = self.site_store().path(row["drive_key"])
        self.assertEqual((await self.client.delete(f"/api/web/admin/site-trends/{item['id']}", headers=await self.hdr_csrf())).status, 200)
        self.assertFalse(os.path.isfile(path))
        self.assertEqual((await self.client.get(item["drive_url"])).status, 404)

    async def test_disabled_card_and_card_without_clip_give_404(self):
        item = (await (await self.send(clip(5))).json())["item"]
        self.assertEqual((await self.send(tid=item["id"], enabled="0")).status, 200)
        self.assertEqual((await self.client.get(item["drive_url"])).status, 404)
        plain = (await (await self.send()).json())["item"]
        self.assertNotIn("drive_url", plain)
        self.assertEqual((await self.client.get(f"/api/public/site-trends/{plain['id']}/media?part=drive")).status, 404)

    async def test_bad_clips_and_cards_are_refused_and_nothing_is_stored(self):
        for drive, over in ((clip(2), {}), (clip(31), {}), (MP4, {}), (PNG, {}), (clip(10), {"model": "banana3"}),
                            (clip(10), {"model": ""}), (clip(10), {"prompt": ""}), (clip(10), {"kind": "image"})):
            r = await self.send(drive, **over)
            self.assertEqual(r.status, 400, (over, await r.text()))
        self.assertEqual(self.db.cards, {})

    async def test_replacing_and_changing_the_model_drop_the_old_file(self):
        item = (await (await self.send(clip(5))).json())["item"]
        first = self.site_store().path(self.db.cards[item["id"]]["drive_key"])
        self.assertEqual((await self.send(clip(7), tid=item["id"])).status, 200)
        second = self.site_store().path(self.db.cards[item["id"]]["drive_key"])
        self.assertEqual((os.path.isfile(first), os.path.isfile(second)), (False, True))
        r = await self.send(tid=item["id"], model="wan_10")
        self.assertEqual(r.status, 200, await r.text())
        self.assertNotIn("drive_url", (await r.json())["item"])
        self.assertIsNone(self.db.cards[item["id"]]["drive_key"])
        self.assertFalse(os.path.isfile(second))


class CatalogTests(unittest.TestCase):
    def test_the_studio_preselects_an_existing_motion_slot(self):
        self.assertEqual(mc.ALL[KEY].model, mc.MOTION_MODEL)


if __name__ == "__main__":
    unittest.main()
