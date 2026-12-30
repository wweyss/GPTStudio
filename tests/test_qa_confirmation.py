import asyncio
import time
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import main


class ConfirmationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.msg = SimpleNamespace(from_user=SimpleNamespace(id=71), text="x" * 501, answer=AsyncMock())
        for name in ("music_pending", "music_tokens", "music_choice", "video_pending", "video_choice", "edit_drafts"):
            self.enterContext(patch.dict(getattr(main, name), clear=True))
        self.enterContext(patch.object(main, "register", AsyncMock()))
        self.enterContext(patch.object(main, "navigate", AsyncMock()))
        self.enterContext(patch.object(main, "db", SimpleNamespace(section=AsyncMock(return_value="studio")), create=True))

    async def test_video_once(self):
        main.video_pending[71] = ("abc", "model", "prompt", 10, time.monotonic()+60)
        cb = SimpleNamespace(from_user=self.msg.from_user, message=self.msg, answer=AsyncMock(), data="video:go:abc")
        with patch.object(main, "run_video", AsyncMock()) as run:
            await asyncio.gather(main.confirm_video(cb), main.confirm_video(cb))
            run.assert_awaited_once_with(self.msg, 71, "model", "prompt", max_credits=10)

    async def test_invalid_music_replaces_pending(self):
        main.music_choice[71] = "song"
        main.music_tokens[71] = "old"
        main.music_pending[71] = ("song", "old", 20, 100)
        await main.chat_message(self.msg)
        self.assertNotIn(71, main.music_pending)
        self.assertIn(71, main.music_choice)
        main.expire_music_request(71, main.music_tokens[71])
        self.assertNotIn(71, main.music_choice)

    async def test_edit_preserves_photo(self):
        main.edit_drafts[71] = {"photo": b"photo", "expires": time.monotonic()+60}
        await main.chat_message(self.msg)
        self.assertEqual(main.edit_drafts[71]["photo"], b"photo")

    async def test_paid_checkout(self):
        main.db.payment_intent = AsyncMock(return_value=dict(user_id=71, provider="telegram_stars",
            currency="XTR", amount_minor=10, credits=20, status="paid"))
        q = SimpleNamespace(from_user=self.msg.from_user, invoice_payload="test", total_amount=10,
                            currency="XTR", answer=AsyncMock())
        with patch.object(main, "intent_id_from_payload", return_value="id"):
            await main.pre_checkout(q)
            self.assertFalse(q.answer.await_args.kwargs["ok"])
            self.assertEqual(await main.paid_terms(q, 71), (20, 10, "id"))

    async def test_cancel_labels(self):
        for store, label in ((main.video_choice, "видео"), (main.music_choice, "музыки"), (main.edit_drafts, "фото"),
                             (main.image_drafts, "изображения")):
            with patch.dict(store, {71: True}):
                await main.support_cancel(self.msg)
                self.assertIn(label, self.msg.answer.await_args.args[0])

    def test_idea_title(self):
        import trend_import as ti
        prompt = "Replace the woman in the first reference with the second subject"
        self.assertTrue(ti.prompt_title(prompt[:40]+"…", prompt))
        self.assertEqual(ti.idea_title(prompt), "Замена героини по образцу")
        self.assertFalse(ti.prompt_title("Портрет", prompt))

    async def test_video_expired_and_old_timer(self):
        main.video_choice[71] = "model"
        main.video_pending[71] = ("abc", "model", "prompt", 10, time.monotonic()-1)
        main.expire_video_request(71, "old")
        self.assertIn(71, main.video_pending)
        cb = SimpleNamespace(from_user=self.msg.from_user, message=self.msg, answer=AsyncMock(), data="video:go:abc")
        with patch.object(main, "run_video", AsyncMock()) as run:
            await main.confirm_video(cb)
            run.assert_not_awaited()
        self.assertNotIn(71, main.video_choice)

    async def test_video_price_increase(self):
        spec = SimpleNamespace(title="Test")
        with (patch.dict(main.mc.ALL, {"qa": spec}), patch.object(main, "telegram_jobs", None),
              patch.object(main.mc, "quote", AsyncMock(return_value=SimpleNamespace(available=True, credits=11))),
              patch.object(main, "run_paid", AsyncMock()) as run):
            await main.run_video(self.msg, 71, "qa", "test", max_credits=10)
            run.assert_not_awaited()
            self.assertIn("Стоимость", self.msg.answer.await_args.args[0])

    def test_publication_titles(self):
        from web_platform import short_title
        self.assertEqual(short_title("Replace the woman in the first reference image on a crosswalk"),
                         "Уличный портрет на пешеходном переходе")
        self.assertEqual(short_title("FPV drone tracking shot drifting in Tokyo", "video"), "Ночной дрифт в Токио")
        self.assertEqual(short_title("Популярный тренд с котом, повтори со своим", "video"), "Видео с твоим котом")
        self.assertEqual(short_title("some other prompt", "video"), "Идея для видео")

    async def test_old_button_during_registration(self):
        main.music_choice[71] = "song"
        main.music_tokens[71] = "abc"
        main.music_pending[71] = ("song", "old", 10, time.monotonic()+60)
        cb = SimpleNamespace(from_user=self.msg.from_user, message=self.msg, answer=AsyncMock(), data="music:go:abc")
        async def register(user):
            await main.confirm_music(cb)
        with patch.object(main, "register", register), patch.object(main, "run_music", AsyncMock()) as run:
            await main.chat_message(self.msg)
            run.assert_not_awaited()

    async def test_video_timeout_does_not_open_image_preview(self):
        main.db.section.return_value = "home"
        main.video_choice[71] = "qa"
        with (patch.dict(main.mc.ALL, {"qa": SimpleNamespace(title="Test", duration=5)}),
              patch.object(main.mc, "quote", AsyncMock(return_value=SimpleNamespace(available=True, credits=11))),
              patch.object(main, "preview_text", AsyncMock()) as preview,
              patch.object(main, "run_video", AsyncMock()) as run):
            await main.chat_message(self.msg)
            main.expire_video_request(71, main.video_pending[71][0])
            await main.chat_message(self.msg)
            preview.assert_not_awaited()
            run.assert_not_awaited()

    async def test_confirmation_waits_for_an_earlier_profile_read(self):
        self.msg.from_user.is_bot = False
        for kind in ("music", "video"):
            entered, resume = asyncio.Event(), asyncio.Event()

            async def balances(uid):
                entered.set()
                await resume.wait()
                return None

            main.db.balances = balances
            self.msg.text = "a" * 501 if kind == "music" else " "
            if kind == "music":
                main.music_choice[71] = "song"
                main.music_tokens[71] = "old"
                main.music_pending[71] = ("song", "old", 20, time.monotonic()+300)
            else:
                main.video_choice[71] = "veo"
                main.video_pending[71] = ("old", "veo", "old", 20, time.monotonic()+300)
            cb = SimpleNamespace(from_user=self.msg.from_user, message=self.msg, answer=AsyncMock(),
                                 data=f"{kind}:go:old")
            confirm = main.confirm_music if kind == "music" else main.confirm_video
            with patch.object(main, "run_" + kind, AsyncMock()) as run:
                first = asyncio.create_task(main.profile_middleware(lambda e, d: main.chat_message(e), self.msg, {}))
                await asyncio.wait_for(entered.wait(), 2)
                second = asyncio.create_task(main.profile_middleware(lambda e, d: confirm(e), cb, {}))
                await asyncio.sleep(0)
                resume.set()
                await asyncio.wait_for(asyncio.gather(first, second), 2)
                run.assert_not_awaited()
            for store in (main.music_choice, main.video_choice, main.music_tokens, main.music_pending, main.video_pending):
                store.clear()

    async def test_invalid_input_rearms_real_timer(self):
        loop = asyncio.get_running_loop()
        main.music_choice[71] = "song"
        with patch.object(loop, "call_later", wraps=loop.call_later) as later:
            await main.chat_message(self.msg)
            delay, callback, uid, token = later.call_args.args
            self.assertEqual(delay, 300)
            callback(uid, token)
            self.assertNotIn(71, main.music_choice)
            main.video_choice[71] = "veo"
            self.msg.text = " "
            await main.chat_message(self.msg)
            delay, callback, uid, token = later.call_args.args
            self.assertEqual(delay, 300)
            callback(uid, token)
            self.assertNotIn(71, main.video_choice)

    async def test_menu_without_claim(self):
        self.msg.text = "/menu"
        with patch.object(main, "menu", return_value="keyboard"):
            await main.start(self.msg)
        self.assertEqual(self.msg.answer.await_args.kwargs["reply_markup"], "keyboard")
        main.navigate.assert_awaited_once_with(71, "home")
