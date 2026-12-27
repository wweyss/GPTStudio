import hashlib
import hmac
import json
import time
import unittest
from urllib.parse import urlencode

from urllib.parse import parse_qs, urlsplit

from mini_app import build_profile_url, credits_text, parse_payload, safe_webapp_url, verify_init_data, verify_profile_payload, verify_webapp_sender

TOKEN = "123:TEST"


def signed(user_id=7, age=0, token=TOKEN):
    fields = {"auth_date": str(int(time.time()) - age), "user": json.dumps({"id": user_id})}
    check = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
    secret = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
    fields["hash"] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    return urlencode(fields)


class MiniAppTests(unittest.TestCase):
    def test_valid_signature(self):
        self.assertEqual(verify_init_data(signed(), TOKEN), 7)

    def test_rejects_forged_stale_and_wrong_bot(self):
        with self.assertRaises(ValueError):
            verify_init_data(signed().replace("%22id%22%3A+7", "%22id%22%3A+8"), TOKEN)
        with self.assertRaises(ValueError):
            verify_init_data(signed(age=7200), TOKEN)
        with self.assertRaises(ValueError):
            verify_init_data(signed(token="1:OTHER"), TOKEN)
        with self.assertRaises(ValueError):
            verify_init_data("", TOKEN)

    def test_payload_requires_init_data(self):
        with self.assertRaises(ValueError):
            parse_payload('{"action": "open_chat"}')
        self.assertEqual(parse_payload('{"action": "open_chat", "init_data": "x"}')["action"], "open_chat")

    def test_topup_accepts_only_known_package_and_existing_auth_field(self):
        for key in ("p1000", "p2500", "p5000", "p10000", "p25000"):
            data = {"action": "topup", "package": key, "init_data": signed()}
            self.assertEqual(parse_payload(json.dumps(data)), data)
        for key in ("p999", None, [], {}, 100):
            with self.assertRaises(ValueError):
                parse_payload(json.dumps({"action": "topup", "package": key, "init_data": "x"}))
        for bad in ({"action": "topup", "package": "p1000"},
                    {"action": "topup", "package": "p1000", "init_data": "x", "stars": 1}):
            with self.assertRaises(ValueError):
                parse_payload(json.dumps(bad))

    def test_preview_accepts_known_image_model_only(self):
        base = {"action": "preview", "prompt": " cat ", "ratio": "1:1", "init_data": "x"}
        self.assertEqual(parse_payload(json.dumps(base))["prompt"], "cat")
        self.assertEqual(parse_payload(json.dumps({**base, "model": "flux"}))["model"], "flux")
        for bad in ({**base, "model": "claude"}, {**base, "model": "x/y"}, {**base, "price": 1}):
            with self.assertRaises(ValueError):
                parse_payload(json.dumps(bad))

    def test_keyboard_auth_signed_snapshot(self):
        q = parse_qs(urlsplit(build_profile_url("https://example.com/app", {"id": 7}, TOKEN, now=1000)).query)
        payload = {"action": "topup", "package": "p1000", "init_data": "",
                   "profile_data": q["data"][0], "profile_sig": q["sig"][0]}
        parsed = parse_payload(json.dumps(payload))
        self.assertEqual(verify_webapp_sender(parsed, 7, TOKEN, now=1030), 7)
        for bad, sender, now in ((parsed, 8, 1030), (parsed, 7, 4601),
                                  (dict(parsed, profile_sig="0"*32), 7, 1030),
                                  (dict(parsed, profile_data=parsed["profile_data"]+"A"), 7, 1030),
                                  (dict(parsed, init_data="invalid"), 7, 1030),
                                  ({"init_data": ""}, 7, 1030)):
            with self.assertRaises(ValueError):
                verify_webapp_sender(bad, sender, TOKEN, now=now)
        with self.assertRaises(ValueError):
            parse_payload(json.dumps(dict(payload, profile_sig=None)))
        preview = dict(payload, action="preview", prompt=" test ", ratio="1:1")
        del preview["package"]
        self.assertEqual(parse_payload(json.dumps(preview))["profile_sig"], payload["profile_sig"])

    def test_webapp_url_rejects_local(self):
        self.assertIsNone(safe_webapp_url("https://app.local/"))
        self.assertTrue(safe_webapp_url("https://example.com/app"))


    def test_profile_url_roundtrip(self):
        profile = {"id": 7, "name": "Иван", "username": "ivan", "balance": 100, "catalog": [{"key": "primary", "kind": "text", "name": "DeepSeek V4", "price": 2, "from": True}]}
        url = build_profile_url("https://example.github.io/app/", profile, TOKEN, now=1000)
        q = parse_qs(urlsplit(url).query)
        body = verify_profile_payload(q["data"][0], q["sig"][0], TOKEN, max_age=60, now=1030)
        self.assertEqual((body["name"], body["balance"], body["catalog"][0]["price"], body["catalog"][0]["from"]), ("Иван", 100, 2, True))
        self.assertEqual(urlsplit(url).fragment, "")

    def test_profile_url_rejects_tampering_and_bad_base(self):
        url = build_profile_url("https://example.com/app?x=1", {"id": 7, "balance": 1}, TOKEN, now=1000)
        q = parse_qs(urlsplit(url).query)
        self.assertEqual(q["x"], ["1"])
        with self.assertRaises(ValueError):
            verify_profile_payload(q["data"][0] + "A", q["sig"][0], TOKEN)
        with self.assertRaises(ValueError):
            verify_profile_payload(q["data"][0], q["sig"][0], "1:OTHER")
        with self.assertRaises(ValueError):
            verify_profile_payload(q["data"][0], q["sig"][0], TOKEN, max_age=60, now=5000)
        self.assertIsNone(build_profile_url("http://example.com/", {}, TOKEN))
        self.assertIsNone(build_profile_url("https://example.com/", {}, ""))

    def test_credit_formats(self):
        from mini_app import credits_full
        self.assertEqual(credits_text(18), "🪙 18")
        self.assertEqual(credits_text(0), "🪙 0")
        self.assertEqual(credits_text(-5, sign=True), "🪙 -5")
        self.assertEqual(credits_text(3, sign=True), "🪙 +3")
        cases = {0: "0 кредитов (CR)", 1: "1 кредит (CR)", 2: "2 кредита (CR)", 5: "5 кредитов (CR)", 11: "11 кредитов (CR)",
                 21: "21 кредит (CR)", 24: "24 кредита (CR)", 100: "100 кредитов (CR)", 112: "112 кредитов (CR)"}
        for n, text in cases.items():
            self.assertEqual(credits_full(n), text)


class MiniReferenceTests(unittest.IsolatedAsyncioTestCase):
    async def test_signed_generate_with_photos(self):
        import base64
        from unittest.mock import AsyncMock
        from aiohttp import FormData
        from aiohttp.test_utils import TestClient, TestServer
        from mini_app import build_web_app

        png = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAACAAAAAgCAIAAAD8GO2jAAAAGUlEQVR4nO3BMQEAAADCoPVP7WENoAAAAG4MIAABt9NlCQAAAABJRU5ErkJggg==")
        submit = AsyncMock(return_value=(202, {"ok": True}))
        async with TestClient(TestServer(build_web_app(TOKEN, submit))) as client:
            for model, data, status in (("flux", png, 400), ("banana3", b"bad", 400), ("banana3", png, 202)):
                form = FormData()
                for key, value in {"initData": signed(), "action": "generate", "model": model,
                                   "request_id": "test-ref-01", "prompt": "portrait", "ratio": "1:1"}.items():
                    form.add_field(key, value)
                for i in range(2):
                    form.add_field("images[]", data, filename=f"{i}.png", content_type="image/png")
                response = await client.post("/api/miniapp/generate", data=form)
                self.assertEqual(response.status, status, await response.text())
        submit.assert_awaited_once()
        uid, job = submit.await_args.args
        self.assertEqual(uid, 7)
        self.assertEqual(len(job["images"]), 2)
        self.assertTrue(all(data and mime.startswith("image/") for data, mime in job["images"]))


class MiniLibraryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        import tempfile
        from types import SimpleNamespace
        from unittest.mock import AsyncMock
        from aiohttp.test_utils import TestClient, TestServer
        from mini_app import build_web_app
        from web_platform import WebPlatform

        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.db = AsyncMock()
        self.db.telegram_account.return_value = 81
        self.platform = WebPlatform.__new__(WebPlatform)
        self.platform.db = self.db
        self.platform.config = SimpleNamespace(enabled=True, storage_path=folder.name)
        self.platform.install = lambda app: None
        self.platform.watermark_job_id = AsyncMock(return_value=None)
        self.platform.marked = AsyncMock(return_value=(b"marked", "image/png"))
        self.client = TestClient(TestServer(build_web_app(TOKEN, None, platform=self.platform)))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)
        self.url = "/api/miniapp/history"

    async def test_draft_owner_and_expired_identity(self):
        from unittest.mock import AsyncMock, MagicMock
        path = "/api/studio/drafts"
        for proof in ("bad", signed(age=7200)):
            r = await self.client.post(path, json={"op":"list", "initData":proof})
            self.assertEqual(r.status, 401)
        self.db.telegram_account.assert_not_awaited()
        self.db.engine = MagicMock()
        conn = self.db.engine.begin.return_value.__aenter__.return_value
        result = MagicMock()
        result.scalar.return_value = None
        conn.execute = AsyncMock(return_value=result)
        r = await self.client.post(path, json={"op":"read","initData":signed(),"uid":82,"id":"foreign"})
        self.assertEqual(r.status, 404)
        statement, values = conn.execute.await_args.args
        self.assertIn("owner_id=:uid", str(statement))
        self.assertEqual(values["uid"], 81)

    async def test_untrusted_or_missing_identity(self):
        for body, expected in [
            ({"token": "fake"}, 401), ({"initData": signed(age=7200)}, 401),
            ({"initData": "bad", "token": "fake"}, 401), ({"initData": signed(), "uid": 82}, 400),
            ({"initData": signed(), "cursor": "bad"}, 400), ({"initData": signed(), "kind": "trash"}, 400),
        ]:
            response = await self.client.post(self.url, json=body)
            self.assertEqual(response.status, expected)
        self.db.telegram_account.assert_not_awaited()
        self.db.telegram_account.return_value = None
        response = await self.client.post(self.url, json={"initData": signed()})
        self.assertEqual(response.status, 403)
        self.db.list_generations.assert_not_awaited()

    async def test_linked_history_keeps_storage_private(self):
        from datetime import datetime, timezone
        from uuid import uuid4
        row = dict(id=uuid4(), created_at=datetime.now(timezone.utc), model_slot="banana3",
                   action="generate", prompt="пример", status="succeeded", charged_credits=3,
                   refunded=False, result={"files": [{"key": "private-key", "mime": "image/png"}]})
        self.db.list_generations.return_value = ([row], True)
        response = await self.client.post(self.url, json={"initData": signed(), "kind": "photo", "q": "при"})
        self.assertEqual(response.status, 200)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.db.telegram_account.assert_awaited_once_with(7)
        self.db.list_generations.assert_awaited_once_with(81, 12, None, kind="photo", q="при")
        data = await response.json()
        self.assertNotIn("private-key", str(data))
        self.assertEqual(data["items"][0]["prompt"], "пример")
        self.assertTrue(data["next"])

    async def test_browser_queue_uses_session_and_rejects_stale_page(self):
        from unittest.mock import AsyncMock, Mock
        url = "/api/web/queue"
        self.platform.session = AsyncMock(return_value=(None, None))
        self.platform.writes_ok = Mock(return_value=False)
        self.assertEqual((await self.client.post(url, json={})).status, 401)
        self.platform.session.return_value = (81, "current-session")
        self.assertEqual((await self.client.post(url, json={})).status, 403)
        self.db.list_generation_queue.assert_not_awaited()
        self.platform.writes_ok.return_value = True
        self.db.list_generation_queue.return_value = []
        response = await self.client.post(url, json={"uid": 82})
        self.assertEqual(response.status, 200)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.db.list_generation_queue.assert_awaited_once_with(81)
        self.assertEqual(await response.json(), {"ok": True, "items": []})

    async def test_queue_requires_signed_linked_account(self):
        url = "/api/miniapp/queue"
        for body, expected in [
            ({"token": "fake"}, 400), ({"initData": signed(age=7200)}, 401),
            ({"initData": "bad"}, 401), ({"initData": signed(), "uid": 82}, 400),
        ]:
            response = await self.client.post(url, json=body)
            self.assertEqual(response.status, expected)
        self.db.telegram_account.assert_not_awaited()
        self.db.list_generation_queue.assert_not_awaited()
        self.db.telegram_account.return_value = None
        response = await self.client.post(url, json={"initData": signed()})
        self.assertEqual(response.status, 403)
        self.db.list_generation_queue.assert_not_awaited()

    async def test_queue_projects_only_public_status(self):
        from datetime import datetime, timezone
        from uuid import uuid4
        row = dict(id=uuid4(), created_at=datetime.now(timezone.utc), model_slot="banana3",
                   status="reconciliation", refunded=False, error="needs_review",
                   prompt="private prompt", result={"files": [{"key": "private-key"}]})
        self.db.list_generation_queue.return_value = [row]
        response = await self.client.post("/api/miniapp/queue", json={"initData": signed()})
        self.assertEqual(response.status, 200)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.db.telegram_account.assert_awaited_once_with(7)
        self.db.list_generation_queue.assert_awaited_once_with(81)
        data = await response.json()
        self.assertEqual(data["items"][0]["status"], "needs_review")
        self.assertNotIn("private-key", str(data))
        self.assertNotIn("private prompt", str(data))
        self.assertNotIn("error", data["items"][0])

    async def test_file_ownership_and_trial_mark(self):
        from pathlib import Path
        from uuid import uuid4
        gid = str(uuid4())
        body = {"initData": signed(), "id": gid, "index": 0}
        self.db.get_generation.return_value = None
        response = await self.client.post(self.url + "/file", json=body)
        self.assertEqual(response.status, 404)
        self.db.get_generation.assert_awaited_once_with(81, gid)
        key = "aa/" + gid + ".png"
        path = Path(self.platform.config.storage_path) / key
        path.parent.mkdir()
        path.write_bytes(b"original")
        self.db.get_generation.return_value = dict(id=gid, status="succeeded", model_slot="banana3",
                                                   result={"files": [{"key": key, "mime": "image/png"}]})
        for trial, expected in [(gid, b"marked"), (None, b"original")]:
            self.platform.watermark_job_id.return_value = trial
            response = await self.client.post(self.url + "/file", json=body)
            self.assertEqual(response.status, 200)
            self.assertEqual(await response.read(), expected)


if __name__ == "__main__":
    unittest.main()
