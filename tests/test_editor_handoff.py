import asyncio
import io
import tempfile
import unittest
from types import SimpleNamespace as S
from unittest.mock import AsyncMock, patch

import main
import web_jobs
import web_storage
from test_sprint6_jobs import Backend, JobDB, REAL_PNG


class EditorHandoff(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.db = JobDB()
        self.jobs = web_jobs.WebJobs(self.db, web_storage.ResultStorage(self.enterContext(tempfile.TemporaryDirectory()), 1), Backend())
        self.enterContext(patch.multiple(main, create=True, telegram_jobs=self.jobs, register=AsyncMock(), menu=lambda: None,
            db=S(telegram_account=AsyncMock(return_value=71), set_section=AsyncMock(), section=AsyncMock(return_value="studio")),
            price_map=AsyncMock(return_value={k: {"price": 5} for k in main.mc.ALL})))
        self.enterContext(patch.dict(main.edit_drafts, clear=True))
        self.enterContext(patch.dict(main.edit_tier, {71: "speed"}))
        self.msg = S(from_user=S(id=71), message_id=123, answer=AsyncMock(), caption="qa", text="new",
                     photo=[S(file_size=20)], bot=S(download=AsyncMock(return_value=io.BytesIO(REAL_PNG))))
        self.cb = S(from_user=self.msg.from_user, message=self.msg, answer=AsyncMock(), data="edit:custom")

    async def test_cancel_replace_expire_and_two_downloads(self):
        for mode in ("cancel", "replace", "expire", "two", "start"):
            entered, release = asyncio.Event(), asyncio.Event()

            async def download(photo):
                entered.set()
                await release.wait()
                return io.BytesIO(REAL_PNG)

            self.msg.bot.download = download
            self.cb.data = "edit:custom"
            await main.choose_edit_action(self.cb)
            task = asyncio.create_task(main.photo_message(self.msg))
            await asyncio.wait_for(entered.wait(), 2)
            if mode == "cancel":
                await main.support_cancel(self.msg)
            elif mode == "replace":
                self.cb.data = "edit:rmbg"
                await main.choose_edit_action(self.cb)
            elif mode == "expire":
                main.edit_drafts[71]["expires"] = 0
            elif mode == "two":
                await asyncio.wait_for(main.photo_message(self.msg), 1)
            else:
                await main.navigate(71, "home")
            release.set()
            await task
            if mode == "replace":
                self.assertEqual(main.edit_drafts[71]["action"], "rmbg")
            self.assertFalse(self.db.ledger)
            self.assertFalse(self.db.by_id)

    async def test_24_routes(self):
        special = dict(rmbg="bg_remove", hd="upscale_4k", clothes="clothing_change", erase="watermark_remove")
        for tier in main.mc.PICKER_TIERS:
            main.edit_tier[71] = tier
            for action in main.mc.EDIT_ACTIONS:
                self.cb.data = "edit:" + action
                await main.choose_edit_action(self.cb)
                expected = special.get(action, main.mc.EDIT_TIERS[tier].key)
                self.assertEqual(main.edit_drafts[71]["slot"], expected)
                self.assertIn(main.mc.ALL[expected].title, self.msg.answer.await_args.args[0])
                self.assertEqual(self.jobs.resolve(dict(action="photo_edit", edit_preset=action, edit_tier=tier))[0].key, expected)

    async def test_requote_once(self):
        await main.choose_edit_action(self.cb)
        await main.photo_message(self.msg)
        self.assertFalse(self.db.ledger)
        self.cb.data = "editgo:" + main.edit_drafts[71]["token"]
        await asyncio.gather(main.confirm_edit(self.cb), main.confirm_edit(self.cb))
        self.assertEqual(self.db.ledger, [-7])
        self.assertEqual(len(self.db.by_id), 1)

    async def test_delayed_instruction_and_long_caption(self):
        for caption in ("", "я"*501):
            self.msg.bot.download.return_value = io.BytesIO(REAL_PNG)
            self.msg.caption = caption
            await main.choose_edit_action(self.cb)
            await main.photo_message(self.msg)
            await main.chat_message(self.msg)
            self.assertEqual(main.edit_drafts[71]["text"], "new")
            self.assertIn("token", main.edit_drafts[71])
            self.assertFalse(self.db.ledger)

    async def test_direct_requote(self):
        with patch.object(main, "telegram_jobs", None), patch.object(main.mc, "quote", AsyncMock(
                return_value=S(available=True, credits=7))), patch.object(main, "run_paid", AsyncMock()) as paid:
            await main.choose_edit_action(self.cb)
            await main.photo_message(self.msg)
            paid.assert_not_awaited()
            self.assertIn("token", main.edit_drafts[71])

    async def test_equal_or_lower_quote(self):
        original = self.jobs.backend.quote
        for price in (5, 4):
            self.db.by_id.clear()
            async def quote(spec):
                q = await original(spec)
                q.credits = price
                return q
            self.jobs.backend.quote = quote
            self.msg.message_id += 1
            self.msg.bot.download.return_value = io.BytesIO(REAL_PNG)
            await main.choose_edit_action(self.cb)
            await main.photo_message(self.msg)
            self.assertEqual(self.db.ledger[-1], -price)

    async def delayed_registration(self, operation):
        entered, release = asyncio.Event(), asyncio.Event()

        async def pause(user):
            entered.set()
            await release.wait()

        with patch.object(main, "register", pause):
            pending = asyncio.create_task(operation)
            await asyncio.wait_for(entered.wait(), 2)
        return pending, release

    async def test_old_action_cannot_replace_new_action(self):
        pending, release = await self.delayed_registration(main.choose_edit_action(self.cb))
        self.cb.data = "edit:anime"
        await main.choose_edit_action(self.cb)
        latest = main.edit_drafts[71]
        release.set()
        await pending
        self.assertIs(main.edit_drafts.get(71), latest)
        self.assertEqual(latest["action"], "anime")

    async def test_cancel_during_action_registration(self):
        pending, release = await self.delayed_registration(main.choose_edit_action(self.cb))
        await main.support_cancel(self.msg)
        release.set()
        await pending
        self.assertNotIn(71, main.edit_drafts)
        main.db.set_section.assert_awaited_once_with(71, "home")

    async def test_old_cancel_preserves_new_action(self):
        await main.choose_edit_action(self.cb)
        pending, release = await self.delayed_registration(main.support_cancel(self.msg))
        self.cb.data = "edit:anime"
        await main.choose_edit_action(self.cb)
        latest = main.edit_drafts[71]
        release.set()
        await pending
        self.assertIs(main.edit_drafts.get(71), latest)
        main.db.set_section.assert_awaited_with(71, "studio")

    async def test_expired_instruction_never_generates(self):
        await main.choose_edit_action(self.cb)
        main.edit_drafts[71].update(expires=0, photo=REAL_PNG)
        with patch.object(main, "preview_text", AsyncMock()) as preview:
            await main.chat_message(self.msg)
            preview.assert_not_awaited()
        self.assertNotIn(71, main.edit_drafts)
        self.assertIn("истек", self.msg.answer.await_args.args[0])
        self.assertFalse(self.db.ledger)
        self.assertFalse(self.db.by_id)

    async def test_cancel_during_section_write(self):
        entered, release = asyncio.Event(), asyncio.Event()
        writes = []

        async def write(uid, section):
            if section == "studio":
                entered.set()
                await release.wait()
            writes.append(section)

        main.db.set_section.side_effect = write
        pending = asyncio.create_task(main.choose_edit_action(self.cb))
        await asyncio.wait_for(entered.wait(), 2)
        cancel = asyncio.create_task(main.support_cancel(self.msg))
        await asyncio.sleep(0)
        release.set()
        await asyncio.wait_for(asyncio.gather(pending, cancel), 2)
        self.assertEqual(writes, ["studio", "home"])
        self.assertNotIn(71, main.edit_drafts)
        self.assertEqual(self.msg.answer.await_count, 1)

    async def test_changed_slot_requires_consent_at_same_price(self):
        self.enterContext(patch.object(web_jobs.signed_input, "sign", return_value="offline"))
        with patch.object(main, "telegram_jobs", None):
            self.cb.data = "edit:hd"
            await main.choose_edit_action(self.cb)
            self.assertEqual(main.edit_drafts[71]["slot"], main.mc.EDIT_TIERS["speed"].key)
        with patch.object(main.mc, "quote", AsyncMock(return_value=S(available=True, credits=5))):
            await main.photo_message(self.msg)
        draft = main.edit_drafts[71]
        self.assertEqual(draft["offer"], ("upscale_4k", 5))
        self.assertFalse(self.db.ledger)
        self.assertFalse(self.db.by_id)
        self.cb.data = "editgo:" + draft["token"]
        await main.confirm_edit(self.cb)
        # WebJobs quotes 7 at submission. Consent to the new slot at 5 is insufficient.
        self.assertFalse(self.db.ledger)
        self.assertEqual(draft["offer"], ("upscale_4k", 7))
        await main.confirm_edit(self.cb)
        self.assertFalse(self.db.by_id)
        self.cb.data = "editgo:" + draft["token"]
        await main.confirm_edit(self.cb)
        self.assertEqual(self.db.ledger, [-7])
        self.assertEqual(next(iter(self.db.by_id.values()))["model_slot"], "upscale_4k")

    async def test_direct_price_matrix(self):
        with patch.object(main, "telegram_jobs", None), patch.object(main, "run_paid", AsyncMock()) as paid:
            for caption in ("qa", "", "я" * 501):
                for price in (4, 5, 7):
                    paid.reset_mock()
                    self.cb.data = "edit:custom"
                    self.msg.caption = caption
                    self.msg.bot.download.return_value = io.BytesIO(REAL_PNG)
                    quote = S(available=True, credits=price)
                    with patch.object(main.mc, "quote", AsyncMock(return_value=quote)):
                        await main.choose_edit_action(self.cb)
                        await main.photo_message(self.msg)
                        if caption != "qa":
                            paid.assert_not_awaited()
                            await main.chat_message(self.msg)
                        if price > 5:
                            paid.assert_not_awaited()
                            self.cb.data = "editgo:" + main.edit_drafts[71]["token"]
                            await main.confirm_edit(self.cb)
                            await main.confirm_edit(self.cb)
                        paid.assert_awaited_once()
                        self.assertEqual(paid.await_args.args[2].credits, price)
                        self.assertEqual(paid.await_args.kwargs["prompt"], "qa" if caption == "qa" else "new")
