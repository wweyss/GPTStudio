import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from aiogram.filters import CommandStart

import main
import mini_app


class TelegramUXTests(unittest.IsolatedAsyncioTestCase):
    def test_minimax_extended_style_only_for_telegram_studio(self):
        data = dict(action="generate", model="minimax_music", prompt="x" * 3000, request_id="req-abcdefghij")
        with self.assertRaises(mini_app.FormError):
            mini_app.validate_form(data, [], browser=True)
        form = mini_app.validate_form(data, [], browser=True, telegram_studio=True)
        self.assertEqual(form["prompt"], data["prompt"])
        with self.assertRaises(mini_app.FormError):
            mini_app.validate_form(dict(data, prompt="x" * 3001), [], browser=True, telegram_studio=True)

    def test_start_dispatch_goes_to_payload_handler(self):
        handlers = [h.callback for h in main.router.message.handlers
                    if any(isinstance(f.callback, CommandStart) for f in h.filters or [])]
        self.assertEqual(handlers, [main.start])

    async def test_plain_start(self):
        message = SimpleNamespace(text="/start")
        with patch.object(main, "welcome", AsyncMock()) as welcome:
            await main.start(message)
            welcome.assert_awaited_once_with(message, None)

    async def test_invalid_music_keeps_choice_and_valid_request_requires_confirmation(self):
        message = SimpleNamespace(from_user=SimpleNamespace(id=12), text="a" * 501, answer=AsyncMock())
        db = SimpleNamespace(section=AsyncMock(return_value="studio"))
        with patch.object(main, "register", AsyncMock()), patch.object(main, "db", db, create=True), \
                patch.object(main, "navigate", AsyncMock()) as navigate, \
                patch.dict(main.music_pending, {}, clear=True), \
                patch.dict(main.music_tokens, {12: "initial"}, clear=True), \
                patch.object(main.mc, "quote", AsyncMock(return_value=SimpleNamespace(available=True, credits=40))), \
                patch.dict(main.music_choice, {12: "ace_step"}, clear=True), \
                patch.object(main, "run_music", AsyncMock()) as run:
            await main.chat_message(message)
            run.assert_not_awaited()
            self.assertEqual(main.music_choice[12], "ace_step")
            message.text = "jazz"
            await main.chat_message(message)
            run.assert_not_awaited()
            navigate.assert_not_awaited()
            button = message.answer.await_args.kwargs["reply_markup"].inline_keyboard[0][0]
            callback = SimpleNamespace(message=message, from_user=message.from_user,
                                       data=button.callback_data, answer=AsyncMock())
            await main.confirm_music(callback)
            run.assert_awaited_once_with(message, 12, "ace_step", "jazz", max_credits=40)
            navigate.assert_awaited_once_with(12, "home")
            self.assertNotIn(12, main.music_choice)

    async def test_payment_method_selects_only_existing_packages(self):
        for method, action in (("stars", "buy"), ("rub", "rub")):
            callback = SimpleNamespace(data="topup:method:" + method, answer=AsyncMock(),
                                       from_user=SimpleNamespace(id=1), message=SimpleNamespace(answer=AsyncMock()))
            with patch.object(main, "register", AsyncMock()):
                await main.topup_method(callback)
            rows = callback.message.answer.await_args.kwargs["reply_markup"].inline_keyboard
            self.assertEqual([row[0].callback_data for row in rows],
                             [f"topup:{action}:{p.key}" for p in main.PACKAGES.values()] + ["topup:menu"])
