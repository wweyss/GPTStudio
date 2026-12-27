"""Web service of the Mini App: GET / and POST /api/miniapp/generate (auth, schema, limits, server-side money checks)."""
import asyncio
import os
import unittest
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import aiohttp
from aiohttp.test_utils import TestClient, TestServer

import main
import mini_app
import models_catalog as mc
import openrouter_pricing as orp
from ai_provider import AIConfig, sniff_image_mime
from test_mini_app import TOKEN, signed

ROOT = Path(__file__).resolve().parent.parent
PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 64
JPG = b"\xff\xd8\xff\xe0" + b"0" * 64
GIF = b"GIF89a" + b"0" * 64
URL = "/api/miniapp/generate"


def form(files=(), **fields):
    data = aiohttp.FormData(default_to_multipart=True)
    for key, value in fields.items():
        data.add_field(key, value)
    for name, blob in files:
        data.add_field("images[]", blob, filename=name, content_type="image/png")
    return data


class WebCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.submit = AsyncMock(return_value=(202, {"ok": True}))
        self.client = TestClient(TestServer(mini_app.build_web_app(TOKEN, self.submit, root=str(ROOT))))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    def edit(self, files=(("a.png", PNG),), **over):
        base = dict(initData=signed(), action="photo_edit", edit_tier="speed", edit_preset="rmbg", prompt="", request_id="rid-web-0001")
        return form(files, **{**base, **over})


class StaticTests(WebCase):
    async def test_index_is_fresh_and_not_cached(self):
        for path in ("/", "/index.html"):
            response = await self.client.get(path)
            self.assertEqual(response.status, 200)
            self.assertEqual(response.headers["Cache-Control"], "no-cache")
            self.assertIn("text/html", response.headers["Content-Type"])
            self.assertEqual(await response.read(), (ROOT / "index.html").read_bytes())

    async def test_other_paths_and_methods_are_not_served(self):
        self.assertEqual((await self.client.get("/main.py")).status, 404)
        self.assertEqual((await self.client.get("/.env")).status, 404)
        self.assertEqual((await self.client.get(URL)).status, 405)
        self.assertEqual((await self.client.get("/healthz")).status, 200)


class PublicCatalogTests(unittest.IsolatedAsyncioTestCase):
    async def serve(self, catalog):
        client = TestClient(TestServer(mini_app.build_web_app(TOKEN, AsyncMock(), root=str(ROOT), catalog=catalog)))
        await client.start_server()
        self.addAsyncCleanup(client.close)
        return client

    async def test_catalog_is_public_and_display_only(self):
        items = [{"key": "flux", "kind": "image", "name": "Nano Banana Lite", "price": 5}]
        client = await self.serve(AsyncMock(return_value=items))
        response = await client.get("/api/miniapp/catalog")   # no credentials at all
        self.assertEqual(response.status, 200)
        body = await response.json()
        self.assertEqual((body["ok"], body["items"], body["c"][0][:2]), (True, items, ["flux", 5]))
        self.assertEqual(len(body["edit_presets"]), 12)   # + the browser-only «Апскейл» and VModel «Замена лица» / «Примерка одежды» / «Причёска» scenarios
        self.assertEqual(body["max_edit_images"], 2)
        self.assertNotIn("balance", str(body))
        self.assertEqual((await client.post("/api/miniapp/catalog")).status, 405)

    async def test_empty_or_failing_catalog_is_503(self):
        for catalog in (AsyncMock(return_value=[]), AsyncMock(side_effect=RuntimeError("boom")), None):
            client = await self.serve(catalog)
            self.assertEqual((await client.get("/api/miniapp/catalog")).status, 503)


class ProfileEndpointTests(unittest.IsolatedAsyncioTestCase):
    URL = "/api/miniapp/profile"

    async def serve(self, profile):
        client = TestClient(TestServer(mini_app.build_web_app(TOKEN, AsyncMock(), root=str(ROOT), profile=profile)))
        await client.start_server()
        self.addAsyncCleanup(client.close)
        return client

    async def test_menu_button_launch_without_url_data_gets_live_balance(self):
        # No ?data/sig/tok in the page URL: only a valid initData proves the user.
        profile = AsyncMock(return_value={"id": 7, "paid_credits": 120, "bonus_credits": 30, "balance": 150, "pk": [], "c": []})
        client = await self.serve(profile)
        response = await client.post(self.URL, json={"initData": signed()})
        body = await response.json()
        self.assertEqual((response.status, body["ok"], body["profile"]["balance"]), (200, True, 150))
        self.assertEqual(profile.await_args.args[0], 7)
        self.assertEqual(response.headers["Cache-Control"], "no-store")

    async def test_fresh_token_fallback(self):
        profile = AsyncMock(return_value={"id": 9, "balance": 1})
        client = await self.serve(profile)
        response = await client.post(self.URL, json={"token": mini_app.build_token(9, TOKEN)})
        self.assertEqual(response.status, 200)
        self.assertEqual(profile.await_args.args[0], 9)

    async def test_rejects_bad_credentials_and_schema(self):
        profile = AsyncMock(return_value={"id": 7})
        client = await self.serve(profile)
        for payload in ({}, {"initData": ""}, {"initData": signed(age=7200)}, {"initData": signed(token="1:other")},
                        {"initData": signed() + "x"}, {"token": "v1.a.b"}, {"initData": 5}, {"initData": signed(), "id": 8}, []):
            response = await client.post(self.URL, json=payload)
            self.assertEqual(response.status, 401, payload)
        self.assertEqual((await client.post(self.URL, data="not json")).status, 401)
        self.assertEqual((await client.get(self.URL)).status, 405)
        profile.assert_not_awaited()

    async def test_unknown_user_and_failures(self):
        client = await self.serve(AsyncMock(return_value=None))
        self.assertEqual((await client.post(self.URL, json={"initData": signed()})).status, 404)
        client = await self.serve(AsyncMock(side_effect=RuntimeError("db secret")))
        response = await client.post(self.URL, json={"initData": signed()})
        self.assertEqual(response.status, 503)
        self.assertNotIn("secret", await response.text())
        client = await self.serve(None)
        self.assertEqual((await client.post(self.URL, json={"initData": signed()})).status, 503)


class AuthTests(WebCase):
    async def test_valid_init_data_binds_the_sender(self):
        response = await self.client.post(URL, data=self.edit())
        self.assertEqual((response.status, await response.json()), (202, {"ok": True}))
        uid, parsed = self.submit.await_args.args
        self.assertEqual(uid, 7)
        self.assertEqual((parsed["action"], parsed["edit_tier"], parsed["edit_preset"]), ("photo_edit", "speed", "rmbg"))
        self.assertEqual(parsed["images"], [(PNG, "image/png")])

    async def test_server_token_works_when_init_data_is_empty(self):
        token = mini_app.build_token(9, TOKEN)
        response = await self.client.post(URL, data=self.edit(initData="", token=token))
        self.assertEqual(response.status, 202)
        self.assertEqual(self.submit.await_args.args[0], 9)

    async def test_forged_stale_foreign_or_missing_credentials_are_rejected(self):
        bad = [signed(token="1:OTHER"), signed(age=7200), signed().replace("%22id%22%3A+7", "%22id%22%3A+8"), "", "garbage"]
        for init in bad:
            response = await self.client.post(URL, data=self.edit(initData=init))
            self.assertEqual(response.status, 401, init)
        self.assertEqual((await self.client.post(URL, data=self.edit(initData="", token="v1.x.y"))).status, 401)
        self.assertEqual((await self.client.post(URL, data=form([("a.png", PNG)], action="photo_edit"))).status, 401)
        self.submit.assert_not_awaited()

    async def test_profile_data_is_not_a_web_credential(self):
        fields = dict(initData="", profile_data="x", profile_sig="y")
        self.assertEqual((await self.client.post(URL, data=self.edit(**fields))).status, 400)  # unknown field
        self.submit.assert_not_awaited()


class SchemaTests(WebCase):
    async def status(self, data):
        response = await self.client.post(URL, data=data)
        body = await response.json()
        self.assertFalse(body["ok"])
        return response.status

    async def test_photo_edit_strict_schema(self):
        self.assertEqual(await self.status(self.edit(files=())), 400)                                   # no photo
        self.assertEqual(await self.status(self.edit(files=(("a.png", PNG),) * 3)), 400)                # three photos
        self.assertEqual(await self.status(self.edit(files=(("a.gif", GIF),))), 400)                    # not jpg/png/webp
        self.assertEqual(await self.status(self.edit(files=(("a.png", b"x" * 100),))), 400)             # content is not an image
        self.assertEqual(await self.status(self.edit(edit_tier="gold")), 400)
        self.assertEqual(await self.status(self.edit(edit_preset="nope")), 400)
        self.assertEqual(await self.status(self.edit(edit_preset="custom", prompt="")), 400)            # needs a description
        self.assertEqual(await self.status(self.edit(prompt="x" * 4001)), 400)
        self.assertEqual(await self.status(self.edit(request_id="bad id!")), 400)
        self.assertEqual(await self.status(self.edit(price="1")), 400)                                  # a client price is never accepted
        self.submit.assert_not_awaited()
        ok = await self.client.post(URL, data=self.edit(files=(("a.png", PNG), ("b.jpg", JPG)), edit_preset="custom", prompt="сделай ярче"))
        self.assertEqual(ok.status, 202)
        self.assertEqual([m for _, m in self.submit.await_args.args[1]["images"]], ["image/png", "image/jpeg"])

    async def test_inline_helper_is_authenticated_and_text_only(self):
        data = dict(action="enhance_prompt", model="primary", target_model="flux",
                    prompt="портрет", request_id="inline-test-42", delivery="inline", initData=signed())
        for over, status in (({"initData": "bad"}, 401), ({"delivery": "both"}, 400), ({"count": "2"}, 400)):
            self.assertEqual(await self.status(form(**{**data, **over})), status)
        self.assertEqual(await self.status(form((("image.png", PNG),), **data)), 400)
        self.submit.assert_not_awaited()
        for delivery in ("inline", "status"):
            data["delivery"] = delivery
            self.assertEqual((await self.client.post(URL, data=form(**data))).status, 202)
            self.assertEqual(self.submit.await_args.args[1]["_enhance_delivery"], delivery)

    async def test_generate_and_enhance_schema(self):
        base = dict(initData=signed(), request_id="rid-web-0002", prompt="кот")
        self.assertEqual((await self.client.post(URL, data=form(action="generate", model="flux", **base))).status, 202)
        self.assertEqual(self.submit.await_args.args[1]["model"], "flux")
        self.assertEqual((await self.client.post(URL, data=form(action="enhance_prompt", model="primary", target_model="veo", **base))).status, 202)
        self.assertEqual(self.submit.await_args.args[1]["text_model"], "primary")
        self.assertEqual((await self.client.post(URL, data=form(action="text_request", model="primary", **base))).status, 202)
        self.assertEqual(self.submit.await_args.args[1]["model"], "primary")
        for bad in (dict(action="generate", model="primary"), dict(action="generate", model="nope"), dict(action="generate", model="edit_speed"),
                    dict(action="enhance_prompt", model="flux", target_model="veo"), dict(action="enhance_prompt", model="primary", target_model="song"),
                    dict(action="text_request", model="nope"), dict(action="text_request", model="primary", prompt=" "), dict(action="text_request", model="primary", count="2"), dict(action="topup", model="primary"), dict(action="generate", model="flux", prompt=" ")):
            fields = {**base, **bad}
            self.assertEqual(await self.status(form(**fields)), 400, bad)
        self.assertEqual(await self.status(form([("a.png", PNG)], action="generate", model="flux", **base)), 400)  # photos only for the editor

    async def test_limits_are_enforced_while_streaming(self):
        self.assertEqual(await self.status(self.edit(files=(("a.png", PNG + b"0" * (mini_app.MAX_IMAGE_FILE + 1)),))), 400)
        big = PNG + b"0" * (mini_app.MAX_IMAGE_FILE - 100)
        with patch.object(mini_app, "MAX_UPLOAD", 15 * 1024 * 1024):
            self.assertIn(await self.status(self.edit(files=(("a.png", big), ("b.png", big)))), (400, 413))
        self.assertEqual(await self.status(self.edit(initData="x" * 5000)), 400)
        response = await self.client.post(URL, data="not multipart", headers={"Content-Type": "application/json"})
        self.assertEqual(response.status, 415)
        self.submit.assert_not_awaited()

    async def test_internal_errors_do_not_leak(self):
        self.submit.side_effect = RuntimeError("secret openrouter detail")
        response = await self.client.post(URL, data=self.edit())
        text = await response.text()
        self.assertEqual(response.status, 500)
        self.assertNotIn("secret", text)
        self.assertNotIn("openrouter", text.lower())


class DraftKeyboardTests(unittest.IsolatedAsyncioTestCase):
    async def test_old_generate_callbacks_never_charge_or_consume_the_draft(self):
        import request_store
        message = SimpleNamespace(edit_reply_markup=AsyncMock(), edit_text=AsyncMock(), answer=AsyncMock())
        callback = SimpleNamespace(message=message, from_user=SimpleNamespace(id=7), answer=AsyncMock())
        with patch.object(request_store, "_client", return_value=None), patch.object(request_store, "_memory", {}), \
                patch.object(main, "run_image", AsyncMock()) as image, patch.object(main, "run_video", AsyncMock()) as video:
            for kind in ("photo", "video"):
                draft = {"type": kind, "model": "banana_pro" if kind == "photo" else "veo", "price": 223, "prompt": "портрет"}
                ident = await request_store.put("draft", 7, draft)
                callback.data = f"dg:{ident}:go"
                for _ in range(2):
                    await main.draft_action(callback)
                self.assertEqual(await request_store.peek("draft", 7, ident), draft)
                buttons = message.edit_reply_markup.await_args.kwargs["reply_markup"].inline_keyboard
                self.assertEqual([b.callback_data for row in buttons for b in row], [f"dg:{ident}:cp", f"dg:{ident}:x"])
                callback.data = f"dg:{ident}:cp"
                await main.draft_action(callback)
                self.assertIn("портрет", message.edit_text.await_args.args[0])
                message.answer.assert_not_awaited()
            image.assert_not_awaited()
            video.assert_not_awaited()


class SubmitTests(unittest.IsolatedAsyncioTestCase):
    """main.web_submit: server-side price / balance / replay / busy checks before a background job starts."""

    def setUp(self):
        self.row = {"balance": 500, "paid_credits": 500, "bonus_credits": 0}
        self.claims = set()

        async def claim(uid, rid):
            first = (uid, rid) not in self.claims
            self.claims.add((uid, rid))
            return first
        self.db = SimpleNamespace(balances=AsyncMock(side_effect=lambda uid: self.row), claim_request=claim)
        self.edit, self.image, self.video, self.enhance = AsyncMock(), AsyncMock(), AsyncMock(), AsyncMock()
        patches = [patch.object(main, "db", self.db, create=True), patch.object(main, "ai_config", AIConfig("k")),
                   patch.object(main, "web_bot", object()), patch.object(main, "run_edit", self.edit),
                   patch.object(main, "run_image", self.image), patch.object(main, "run_video", self.video),
                   patch.object(main, "run_enhance", self.enhance),
                   patch.object(orp, "get_catalog", AsyncMock(return_value=None)),
                   patch.object(orp, "get_media_catalog", AsyncMock(return_value=None)),
                   patch.object(mc, "get_usd_rub", AsyncMock(return_value=Decimal(90)))]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        main.busy.clear()

    def form(self, **over):
        return {"action": "photo_edit", "request_id": "rid-sub-0001", "prompt": "", "edit_tier": "quality", "edit_preset": "hd",
                "images": [(PNG, "image/png")], **over}

    async def drain(self):
        await asyncio.gather(*list(main.web_tasks))

    async def test_photo_edit_starts_a_background_job_with_the_chosen_tier(self):
        status, body = await main.web_submit(7, self.form())
        self.assertEqual((status, body), (202, {"ok": True}))
        await self.drain()
        chat, uid, preset, photos, prompt, tier = self.edit.await_args.args
        self.assertEqual((uid, preset, photos, prompt, tier), (7, "hd", [(PNG, "image/png")], "", "quality"))
        self.assertIsInstance(chat, main.WebChat)
        self.assertEqual(chat.chat_id, 7)  # the result goes to the verified user's own chat

    async def test_inline_result_is_owner_bound_and_status_never_bills(self):
        import request_store
        data = dict(action="enhance_prompt", request_id="rid-inline-004", prompt="идея",
                    text_model="primary", target_model="flux", _enhance_delivery="inline")

        async def enhance(reply, uid, params, *, inline):
            await reply.answer("⏳ Готовлю")
            await inline("Новый текст", 12)

        self.enhance.side_effect = enhance
        status = {**data, "_enhance_delivery": "status"}
        with patch.object(request_store, "_client", return_value=None), patch.object(request_store, "_memory", {}):
            self.assertEqual((await main.web_submit(7, status))[0], 404)
            self.assertFalse(self.claims)
            self.assertEqual((await main.web_submit(7, data))[0], 202)
            await self.drain()
            for payload in (status, data):
                self.assertEqual(await main.web_submit(7, payload), (200, {"ok": True, "prompt": "Новый текст", "credits": 12}))
            self.assertEqual((await main.web_submit(8, status))[0], 404)
            self.enhance.assert_awaited_once()
            self.assertEqual(len(self.claims), 1)

    async def test_generate_and_enhance_dispatch(self):
        self.assertEqual((await main.web_submit(7, {"action": "generate", "request_id": "rid-sub-0002", "prompt": "кот", "model": "flux"}))[0], 202)
        self.assertEqual((await main.web_submit(7, {"action": "generate", "request_id": "rid-sub-0003", "prompt": "море", "model": "veo"}))[0], 202)
        self.assertEqual((await main.web_submit(7, {"action": "enhance_prompt", "request_id": "rid-sub-0004", "prompt": "идея",
                                                    "text_model": "primary", "target_model": "flux"}))[0], 202)
        await self.drain()
        self.assertEqual(self.image.await_args.args[1:5], (7, "кот", "1:1", "flux"))
        self.assertEqual(self.video.await_args.args[1:4], (7, "veo", "море"))
        self.assertEqual(self.enhance.await_args.args[2]["target_type"], "photo")

    async def test_text_http_uses_existing_chat_flow_and_bonus_balance(self):
        self.row = {"balance": 500, "paid_credits": 0, "bonus_credits": 500}
        payload = {"action": "text_request", "model": "primary", "request_id": "rid-text-qa-0001", "prompt": "Привет"}
        with patch.object(main, "navigate", AsyncMock()) as nav, patch.object(main, "handle_text", AsyncMock()) as handle:
            self.assertEqual((await main.web_submit(7, payload))[0], 202)
            await self.drain()
            self.assertEqual(nav.await_args.args, (7, "chat"))
            chat, uid, spec, prompt = handle.await_args.args
            self.assertEqual((chat.chat_id, uid, spec.key, prompt), (7, 7, "primary", "Привет"))
            status, body = await main.web_submit(7, payload)
            self.assertEqual((status, body["code"]), (409, "request_already_accepted"))
            self.assertEqual(handle.await_count, 1)

    async def test_insufficient_paid_balance_is_refused_before_claim_and_job(self):
        self.row = {"balance": 500, "paid_credits": 3, "bonus_credits": 497}  # bonus credits never pay for photo / video
        status, body = await main.web_submit(7, self.form())
        self.assertEqual(status, 402)
        self.assertFalse(body["ok"])
        self.assertEqual(self.claims, set())
        self.assertFalse(main.web_tasks)

    async def test_replay_unknown_user_busy_and_unavailable(self):
        await main.web_submit(7, self.form())
        await self.drain()
        self.assertEqual((await main.web_submit(7, self.form()))[0], 409)           # same request id: durable claim
        self.assertEqual(self.edit.await_count, 1)
        self.row = None
        self.assertEqual((await main.web_submit(8, self.form(request_id="rid-sub-0009")))[0], 403)
        self.row = {"balance": 500, "paid_credits": 500, "bonus_credits": 0}
        main.busy.add(7)
        self.assertEqual((await main.web_submit(7, self.form(request_id="rid-sub-0010")))[0], 429)
        main.busy.clear()
        media = {"google/gemini-3-pro-image": {"kind": "video"}}                    # present with a wrong kind -> not sellable
        with patch.object(orp, "get_media_catalog", AsyncMock(return_value=media)):
            self.assertEqual((await main.web_submit(7, self.form(request_id="rid-sub-0011")))[0], 409)
        with patch.object(main, "ai_config", None):
            self.assertEqual((await main.web_submit(7, self.form(request_id="rid-sub-0012")))[0], 503)
        self.assertEqual(self.edit.await_count, 1)

    async def test_a_failing_job_tells_the_user_without_details(self):
        self.edit.side_effect = RuntimeError("openrouter key leaked here")
        bot = SimpleNamespace(send_message=AsyncMock())
        with patch.object(main, "web_bot", bot):
            await main.web_submit(7, self.form())
            await self.drain()
        text = bot.send_message.await_args.args[1]
        self.assertNotIn("openrouter", text.lower())
        self.assertIn("Проверь баланс", text)
        self.assertNotIn("возвращена", text)


class MiniAppShutdownTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.accepting = patch.object(main, "web_accepting", True)
        self.accepting.start()
        self.addCleanup(self.accepting.stop)
        self.tasks = patch.object(main, "web_tasks", set())
        self.tasks.start()
        self.addCleanup(self.tasks.stop)

    async def test_close_ingress_then_complete_short_job_before_worker_stop(self):
        steps = []
        released = asyncio.Event()
        async def work():
            await released.wait()
            steps.append("job_finished")
        task = asyncio.create_task(work())
        main.web_tasks.add(task)
        async def cleanup():
            self.assertFalse(main.web_accepting)
            steps.append("ingress_closed")
            released.set()
        async def stop():
            steps.append("workers_stopped")
        await main.shutdown_web_service(SimpleNamespace(cleanup=cleanup), SimpleNamespace(stop=stop), timeout=1)
        self.assertEqual(steps, ["ingress_closed", "job_finished", "workers_stopped"])
        self.assertTrue(task.done())
        self.assertFalse(task.cancelled())

    async def test_timed_out_job_is_cancelled_and_finally_is_awaited(self):
        started = asyncio.Event()
        settled = asyncio.Event()
        async def work():
            try:
                started.set()
                await asyncio.Event().wait()
            finally:
                await asyncio.sleep(0)
                settled.set()
        task = asyncio.create_task(work())
        main.web_tasks.add(task)
        await started.wait()
        await main.shutdown_web_service(None, None, timeout=0)
        self.assertTrue(task.cancelled())
        self.assertTrue(settled.is_set())

    async def test_no_new_claim_when_shutting_down(self):
        fake_db = SimpleNamespace(balances=AsyncMock(), claim_request=AsyncMock())
        with patch.object(main, "db", fake_db, create=True):
            main.web_accepting = False
            status, body = await main.web_submit(7, {"request_id": "shutdown-123"})
        self.assertEqual(status, 503)
        self.assertFalse(body["ok"])
        fake_db.balances.assert_not_awaited()
        fake_db.claim_request.assert_not_awaited()
        self.assertFalse(main.web_tasks)


class ImageSniffTests(unittest.TestCase):
    def test_magic_bytes(self):
        self.assertEqual(sniff_image_mime(PNG), "image/png")
        self.assertEqual(sniff_image_mime(JPG), "image/jpeg")
        self.assertEqual(sniff_image_mime(b"RIFF\0\0\0\0WEBPVP8 "), "image/webp")
        self.assertIsNone(sniff_image_mime(GIF))


class DeployFilesTests(unittest.TestCase):
    def test_port_is_published_on_localhost_only_and_env_example_points_to_the_domain(self):
        compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
        self.assertIn('"127.0.0.1:8080:8080"', compose)
        self.assertIn("gptstudio_bot", compose)
        self.assertIn("MINI_APP_URL=https://gptstudioai.ru", (ROOT / ".env.example").read_text(encoding="utf-8"))
        self.assertNotIn("SPRINT_5", (ROOT / "CLAUDE.md").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()


class HandoffTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        import request_store
        self.submit = AsyncMock()
        self.platform = SimpleNamespace(
            config=SimpleNamespace(enabled=True),
            db=SimpleNamespace(telegram_account=AsyncMock(return_value=7), account_telegram_id=AsyncMock(return_value=7)),
            session=AsyncMock(return_value=(88, "web-session")), writes_ok=lambda *a: True,
            install=lambda app: None, guard=None,
        )
        self.patch = patch.object(request_store, "_client", return_value=None)
        self.patch.start()
        self.addCleanup(self.patch.stop)
        request_store._memory.clear()
        self.addCleanup(request_store._memory.clear)
        self.client = TestClient(TestServer(mini_app.build_web_app(TOKEN, self.submit, root=str(ROOT), platform=self.platform)))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    async def create(self, files=(), **over):
        fields = {"initData": signed(), "model": "flux", "prompt": "private prompt", "count": "4", **over}
        return await self.client.post("/api/miniapp/handoff", data=form(files, **fields))

    async def read(self, ident):
        return await self.client.post("/api/miniapp/handoff/read", json={"id": ident})

    async def test_owner_bound_draft_no_charge_and_latest_only(self):
        r = await self.create()
        self.assertEqual(r.status, 201)
        first = (await r.json())["id"]
        self.assertEqual(len(first), 22)
        self.platform.db.account_telegram_id.return_value = 8
        self.assertEqual((await self.read(first)).status, 404)
        self.platform.db.account_telegram_id.return_value = 7
        r = await self.read(first)
        self.assertEqual(r.headers["Cache-Control"], "no-store")
        self.assertEqual((await r.json())["draft"], {"mode":"image","model":"flux","prompt":"private prompt","count":4,"duration":0})
        self.assertEqual((await self.read(first)).status, 200)
        r = await self.create(prompt="replacement")
        second = (await r.json())["id"]
        self.assertNotEqual(first, second)
        self.assertEqual((await self.read(first)).status, 404)
        self.assertEqual((await self.read(second)).status, 200)
        self.submit.assert_not_awaited()

    async def test_handoff_requires_both_credentials_and_csrf(self):
        self.assertEqual((await self.create(initData="bad")).status, 401)
        self.assertEqual((await self.create(model="primary")).status, 400)
        self.assertEqual((await self.create(count="3")).status, 400)
        self.assertEqual((await self.create(price="1")).status, 400)
        r = await self.create()
        ident = (await r.json())["id"]
        self.platform.session.return_value = (None, None)
        self.assertEqual((await self.read(ident)).status, 401)
        self.platform.session.return_value = (88, "web-session")
        self.platform.writes_ok = lambda *a: False
        self.assertEqual((await self.read(ident)).status, 403)
        self.submit.assert_not_awaited()

    async def test_frame_and_long_duration_are_transferred_without_generation(self):
        import io
        import base64
        from PIL import Image
        f = io.BytesIO()
        Image.new("RGB", (4, 4), "red").save(f, format="PNG")
        fields = dict(initData=signed(), model="wan", prompt="scene", duration="30")
        r = await self.client.post("/api/miniapp/handoff", data=form((("frame.png", f.getvalue()),), **fields))
        self.assertEqual(r.status, 201)
        ident = (await r.json())["id"]
        draft = (await (await self.read(ident)).json())["draft"]
        self.assertEqual((draft["mode"], draft["model"], draft["duration"]), ("video", "wan", 30))
        self.assertEqual(base64.b64decode(draft["frame"]["data"]), f.getvalue())
        self.assertEqual((await self.client.post("/api/miniapp/handoff", data=form(**{**fields,"model":"flux"}))).status, 400)
        self.assertEqual((await self.client.post("/api/miniapp/handoff", data=form((("fake.png", PNG),), **fields))).status, 400)
        self.submit.assert_not_awaited()
