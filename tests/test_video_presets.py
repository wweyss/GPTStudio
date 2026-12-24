"""In-memory ledger and mocked providers. No paid calls."""
from unittest.mock import AsyncMock, patch

import mini_app
import video_presets as vp
from test_reel import ReelCase, START, MP4, REAL_PNG


class VideoPresets(ReelCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.platform.is_admin = AsyncMock(return_value=True)
        self.enterContext(patch.object(vp.mc, "get_usd_rub", AsyncMock(return_value=80)))
        self.enterContext(patch.object(vp.moderation, "is_allowed", AsyncMock(return_value=True)))

    async def send(self, action, photos=0, csrf=True, **fields):
        fd = self.form(**dict({"action": "preset_" + action, "prompt": None, "request_id": None,
                               "model": "fast", "trend": "4"}, **fields))
        for _ in range(photos):
            fd.add_field("images[]", REAL_PNG, filename="photo.png")
        r = await self.post(fd, csrf=csrf)
        return r.status, await r.json()

    async def test_access(self):
        self.assertEqual((await self.send("quote", csrf=False))[0], 403)
        self.assertEqual((await self.send("quote", initData="invalid"))[0], 401)
        self.platform.is_admin.return_value = False
        self.assertEqual((await self.send("quote"))[0], 404)
        self.assertEqual((await self.send("list", trend=None, model=None))[1]["items"], [])
        self.assertEqual(self.paid(), START)

    async def test_catalog(self):
        self.assertEqual(len(vp.CARDS), 15)
        self.assertEqual(sum(len(p["variants"]) for p in vp.CARDS.values()), 38)
        for card in vp.CARDS.values():
            for v in card["variants"]:
                spec = vp.mc.ALL[v["video_slot"]]
                self.assertTrue(set(v["inputs"]) <= set(spec.inputs))
                self.assertEqual(spec.resolution, v["resolution"])
                self.assertLessEqual(len(v["prompt"]), vp.mc.prompt_cap(spec))
                self.assertTrue(vp.mc.ALL[v["image_slot"]].ref_image)

    async def test_tampering(self):
        token = (await self.send("quote"))[1]["confirmation"]
        for extra in (dict(photos=0), dict(photos=2), dict(photos=1, model="hd"),
                      dict(photos=1, prompt="override"), dict(photos=1, trend="8")):
            code, _ = await self.send("run", request_id="tampered1", confirmation=token, **extra)
            self.assertIn(code, (400, 409))
        self.assertEqual(self.paid(), START)
        self.assertFalse(self.backend.log)

    async def test_retry_ownership_and_idempotency(self):
        q = (await self.send("quote"))[1]
        self.assertEqual(q["credits"], 57)
        async def submit():
            return await self.send("run", photos=1, request_id="duplicate1", confirmation=q["confirmation"])
        code, result = await submit()
        self.assertEqual(code, 202, result)
        jid = result["generation_id"]
        await self.settle()
        self.assertEqual(self.row(jid)["status"], "succeeded")
        self.assertEqual((await submit())[1]["generation_id"], jid)
        self.assertEqual(self.paid(), START - 57)
        self.assertEqual((await self.send("quote", draft=jid, token=mini_app.build_token(777, "1:T")))[0], 404)
        q = (await self.send("quote", draft=jid))[1]
        self.assertEqual(q["credits"], 50)
        self.assertEqual((await self.send("run", draft=jid, request_id="revideo1", confirmation=q["confirmation"]))[0], 202)
        await self.settle()
        self.assertEqual(self.backend.log, ["keyframe1", "video1", "video2"])
        self.assertEqual(self.paid(), START - 107)

    async def test_mini_two_frames(self):
        opts = dict(token=mini_app.build_token(777, "1:T"), trend="12", model="standard")
        async def video(*args, **kw):
            self.assertTrue(kw["first_frame"] and kw["last_frame"])
            return await self.backend._step("video", MP4)
        self.backend.video = video
        q = (await self.send("quote", **opts))[1]
        self.assertEqual(q["credits"], 64)
        code, r = await self.send("run", photos=2, request_id="mini-test", confirmation=q["confirmation"], **opts)
        self.assertEqual(code, 202, r)
        await self.settle()
        row = self.row(r["generation_id"])
        self.assertEqual(row["user_id"], 777)
        self.assertEqual(row["status"], "succeeded")
        self.assertEqual(row["params"]["telegram_id"], 777)
        self.assertEqual(self.backend.log, ["keyframe1", "keyframe2", "video1"])

    async def test_failure_refund(self):
        self.backend.fail.add("video1")
        q = (await self.send("quote"))[1]
        await self.send("run", photos=1, request_id="failure1", confirmation=q["confirmation"])
        await self.settle()
        self.assertEqual(self.backend.log, ["keyframe1", "video1"])
        self.assertEqual(self.paid(), START)

    async def test_unavailable_and_price_change(self):
        quote = (await self.send("quote"))[1]
        with patch.dict("test_reel.COINS", {"image": 8}):
            code, _ = await self.send("run", photos=1, request_id="oldprice1", confirmation=quote["confirmation"])
            self.assertEqual(code, 409)
        self.assertEqual((await self.send("quote", trend="10"))[0], 409)
        self.assertEqual(self.paid(), START)
        self.assertFalse(self.backend.log)

    async def test_short_balance(self):
        self.db.wallet.update(paid=56, bonus=1000)
        q = (await self.send("quote"))[1]
        code, _ = await self.send("run", photos=1, request_id="no-money1", confirmation=q["confirmation"])
        self.assertEqual(code, 402)
        self.assertEqual(self.paid(), 56)
        self.assertFalse(self.backend.log)
