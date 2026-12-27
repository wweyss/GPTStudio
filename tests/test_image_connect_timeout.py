import unittest
from unittest import mock

import aiohttp

import ai_provider
from ai_provider import AIConfig, TransientError, UnknownOutcome


class _Post:
    """session.post(...) context manager that fails before (enter) or after (exit) the provider's answer."""

    def __init__(self, error, answered):
        self.error, self.answered = error, answered

    async def __aenter__(self):
        if not self.answered:
            raise self.error
        resp = mock.MagicMock(status=200)

        async def chunks(_n):
            raise self.error
            yield b""

        resp.content.iter_chunked = chunks
        return resp

    async def __aexit__(self, *a):
        return False


class _Session:
    def __init__(self, post):
        self.post = lambda *a, **k: post

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False


class ImageConnectTimeoutTests(unittest.IsolatedAsyncioTestCase):
    async def run_case(self, answered):
        error = aiohttp.ConnectionTimeoutError("Connection timeout to host http://proxy")
        with mock.patch.object(ai_provider, "client_session", lambda t: _Session(_Post(error, answered))):
            await ai_provider._image_post(AIConfig("k", "m"), {})

    async def test_connect_timeout_before_answer_is_transient(self):
        with self.assertRaises(TransientError):
            await self.run_case(False)

    async def test_connect_timeout_after_answer_stays_unknown(self):
        with self.assertRaises(UnknownOutcome):
            await self.run_case(True)


if __name__ == "__main__":
    unittest.main()
