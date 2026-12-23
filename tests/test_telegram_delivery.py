"""Authenticated Mini App and private bot jobs use the studio queue. No network or paid models."""
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import main
from test_mini_app import signed
from test_sprint6_jobs import JobCase


class TelegramJobs(JobCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.db.tg_accounts[7] = 777
        self.copy = self.jobs.telegram_delivery = AsyncMock()
        self.proof = signed(7, token="1:T")

    async def test_linked_account_and_telegram_copy_once(self):
        for _ in range(2):
            r = await self.post(self.form(initData=self.proof, delivery="both", request_id="same-mini-request"))
            self.assertEqual(r.status, 202, await r.text())
            await self.settle()
        self.copy.assert_awaited_once()
        tid, job, stored, storage = self.copy.await_args.args
        self.assertEqual((tid, job["user_id"], self.backend.calls, self.db.wallet["paid"]), (7, 777, 1, 93))
        self.assertTrue(storage.read(stored["files"][0]["key"]))

    async def test_library_only_and_website_never_send(self):
        for fields in ({"initData": self.proof, "delivery": "library"}, {}):
            r = await self.post(self.form(**fields))
            self.assertEqual(r.status, 202, await r.text())
            await self.settle()
        self.assertEqual(self.backend.calls, 2)
        self.copy.assert_not_awaited()

    async def test_invalid_or_unlinked_never_reserve(self):
        for proof, status in (("bad", 401), (signed(8, token="1:T"), 403), (None, 400)):
            r = await self.post(self.form(initData=proof, delivery="both"))
            self.assertEqual(r.status, status)
        self.assertEqual(self.db.ledger, [])

    async def test_bot_uses_selected_model_and_copy_failure_does_not_refund(self):
        self.copy.side_effect = RuntimeError("offline")
        message = SimpleNamespace(message_id=1234, answer=AsyncMock())
        with patch.object(main, "telegram_jobs", self.jobs), patch.object(main, "db", self.db, create=True):
            await main.run_image(message, 7, "кот", "1:1", "flux")
            await self.settle()
        row, = self.db.by_id.values()
        self.assertEqual((row["model_slot"], row["status"], row["charged_credits"]), ("flux", "succeeded", 7))
        self.assertEqual(self.backend.image_args[0], main.mc.ALL["flux"].model)

    async def test_unlinked_during_generation(self):
        bot = AsyncMock()
        with patch.object(main, "db", self.db, create=True), patch.object(main, "web_bot", bot):
            await main.telegram_copy(7, {"user_id": 88}, {"text": "private"}, self.storage)
        bot.send_message.assert_not_awaited()

    async def test_price_increase_requires_new_confirmation(self):
        status, _ = await self.jobs.submit(777, dict(action="generate", model="flux", prompt="кот",
                                                     request_id="telegram-123"), telegram_id=7, max_credits=6)
        self.assertEqual(status, 409)
        self.assertEqual(self.db.ledger, [])
