import os
import unittest
from unittest.mock import patch, AsyncMock, MagicMock

import vmodel_client as vm
from ai_provider import AIError, UnknownOutcome


class VModelTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        env = patch.dict(os.environ, {"VMODEL_ENABLED": "true", "VMODEL_API_TOKEN": "test-token"})
        env.start()
        self.addCleanup(env.stop)

    def test_disabled_by_default(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertFalse(vm.enabled())
            with self.assertRaises(AIError):
                vm.auth()

    def mock_response(self, method, status, payload):
        response = MagicMock()
        response.status = status
        response.json = AsyncMock(return_value=payload)
        client = MagicMock()
        getattr(client, method).return_value.__aenter__.return_value = response
        context = MagicMock()
        context.__aenter__.return_value = client
        return client, context

    async def test_create(self):
        client, context = self.mock_response("post", 200, {"code": 200, "result": {"task_id": "task123", "task_cost": 10}})
        with patch.object(vm, "session", return_value=context), patch.object(vm, "proxy_url", return_value=None):
            self.assertEqual(await vm.create_task("a" * 64, {"source": "https://example.com/video.mp4"}), "task123")
        client.post.assert_called_once()
        self.assertFalse(client.post.call_args.kwargs["allow_redirects"])

    async def test_ambiguous_submission_not_retried(self):
        client, context = self.mock_response("post", 503, {})
        with patch.object(vm, "session", return_value=context), patch.object(vm, "proxy_url", return_value=None):
            with self.assertRaises(UnknownOutcome):
                await vm.create_task("a" * 64, {})
        client.post.assert_called_once()

    async def test_poll_success(self):
        output = ["https://data.vmodel.ai/result.mp4"]
        client, context = self.mock_response("get", 200, {"code": 200, "result": {"task_id": "task123", "status": "succeeded", "output": output}})
        with patch.object(vm, "session", return_value=context), patch.object(vm, "proxy_url", return_value=None):
            self.assertEqual(await vm.wait_task("task123"), output)
        client.get.assert_called_once()

    async def test_poll_failed(self):
        _, context = self.mock_response("get", 200, {"code": 200, "result": {"task_id": "task123", "status": "failed"}})
        with patch.object(vm, "session", return_value=context), patch.object(vm, "proxy_url", return_value=None):
            with self.assertRaises(AIError):
                await vm.wait_task("task123")

    async def test_reject_foreign_download(self):
        with patch.object(vm, "session") as session:
            with self.assertRaises(AIError):
                await vm.download_video("https://example.com/video.mp4")
            session.assert_not_called()
