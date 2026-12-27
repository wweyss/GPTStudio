import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import main


class MusicConfirmation(unittest.IsolatedAsyncioTestCase):
    async def test_old_buttons_and_double_tap(self):
        uid = 991239
        cb = SimpleNamespace(from_user=SimpleNamespace(id=uid), data="music:cancel:old",
                             message=AsyncMock(), answer=AsyncMock())
        with (patch.dict(main.music_tokens, {uid: "latest"}),
              patch.dict(main.music_choice, {uid: "song"}),
              patch.dict(main.music_pending, {uid: ("song", "test", 42, main.time.monotonic() + 60)}),
              patch.object(main, "navigate", AsyncMock()),
              patch.object(main, "run_music", AsyncMock()) as run):
            await main.cancel_music(cb)
            cb.data = "music:go:old"
            await main.confirm_music(cb)
            main.expire_music_request(uid, "old")
            run.assert_not_awaited()
            cb.data = "music:go:latest"
            await main.confirm_music(cb)
            await main.confirm_music(cb)
            run.assert_awaited_once_with(cb.message, uid, "song", "test", max_credits=42)
