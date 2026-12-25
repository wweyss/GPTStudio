"""VModel.ai suite (Face Swap Photo / Video, Talking Photo): client create / poll / UnknownOutcome, catalog + margin-derived coin prices, form
validation, the worker's signed links and file cleanup, the Trend-card path and the bot filter. No network, no paid calls."""
import io
import os
import sys
import unittest
import wave
from decimal import Decimal
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.dirname(__file__))

import ai_provider
import main
import margin_watchdog
import mini_app
import models_catalog as mc
import pricing
import provider_registry
import vmodel_client
import web_platform
from test_video_references import PNG, GIF, mp4, spec as cat_spec
from test_sprint6_jobs import JobCase

TOKEN = {"VMODEL_API_TOKEN": "tok-secret-value"}
PHOTO, VIDEO, TALK = "faceswap_photo", "faceswap_video", "talking_photo"
VERSIONS = {mc.FACESWAP_PHOTO_MODEL: "a3c8d261fd14126eececf9812b52b40811e9ed557ccc5706452888cdeeebc0b6",
            mc.FACESWAP_VIDEO_MODEL: "537e83f7ed84751dc56aa80fb2391b07696c85a49967c72c64f002a0ca2bb224",
            mc.TALKING_MODEL: "ae74513f15f2bb0e42acf4023d7cd6dbddd61242c5538b71f830a630aacf1c9d",
            mc.BG_REMOVE_MODEL: "9a61527702b52e7addd1125bc1640264c88e6d24cc25dc748ff284a9b6322f84",
            mc.UPSCALE_4K_MODEL: "42fed1c4974146d4d2414e2be2c5277c7fcf05fcc3a73abf41610695738c1d7b",
            mc.TRY_ON_MODEL: "0513734a452173b8173e907e3a59d19a36266e55b48528559432bd95c7d730d9",
            mc.CLOTHING_MODEL: "5a29c18a8f4c49c2a421e28d542d414a7b517f0f5c417b096127c85c51b93079",
            mc.HAIRSTYLE_MODEL: "b95bfa1314b6f87be8b5a88775be934b2cbb6d8d577425910eb09ba3fbd22588",
            mc.WATERMARK_MODEL: "e384b26f8f50e2b99b66b60932f963783b5d6945f2c525c16a468c8971a932d6"}
HAIR, WM = "hairstyle", "watermark_remove"
BG, UP, TRY, CLOTH = "bg_remove", "upscale_4k", "try_on", "clothing_change"


def wav(seconds):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(8000)
        w.writeframes(b"\x00\x00" * int(8000 * seconds))
    return buf.getvalue()


class FakeResponse:
    def __init__(self, status=200, payload=None, text=""):
        self.status, self._payload, self._text = status, payload, text

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def json(self):
        return self._payload

    async def text(self):
        return self._text


class FakeSession:
    """post() / get() pop scripted FakeResponse objects (the last one repeats); every call is recorded."""
    def __init__(self, posts=(), gets=()):
        self.posts, self.gets, self.calls = list(posts), list(gets), []

    def _next(self, queue):
        return queue.pop(0) if len(queue) > 1 else queue[0]

    def post(self, url, **kw):
        self.calls.append(("POST", url, kw))
        return self._next(self.posts)

    def get(self, url, **kw):
        self.calls.append(("GET", url, kw))
        return self._next(self.gets)


def done(url="https://cdn.example.com/out.mp4"):
    return FakeResponse(200, {"code": 200, "result": {"status": "succeeded", "output": [url]}})


class Client(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        env = mock.patch.dict(os.environ, TOKEN)
        env.start()
        self.addCleanup(env.stop)

    def test_versions_inputs_and_registry(self):
        self.assertEqual(vmodel_client.VERSIONS, VERSIONS)
        self.assertIn("vmodel", provider_registry.PROVIDERS)
        self.assertEqual(provider_registry.PROVIDERS["vmodel"].key_env, "VMODEL_API_TOKEN")
        self.assertEqual(vmodel_client.build_input(mc.FACESWAP_PHOTO_MODEL, {"ref_image": "https://a/d.png", "ref_target": "https://a/t.png"}),
                         {"swap_image": "https://a/d.png", "target_image": "https://a/t.png"})
        self.assertEqual(vmodel_client.build_input(mc.FACESWAP_VIDEO_MODEL, {"ref_image": "https://a/d.png", "ref_video": "https://a/v.mp4"}),
                         {"target": "https://a/d.png", "source": "https://a/v.mp4", "disable_safety_checker": False})
        self.assertEqual(vmodel_client.build_input(mc.TALKING_MODEL, {"ref_image": "https://a/p.png", "ref_audio": "https://a/s.mp3"}),
                         {"avatar": "https://a/p.png", "speech": "https://a/s.mp3", "resolution": "720"})
        img = {"ref_image": "https://a/i.png"}
        self.assertEqual(vmodel_client.build_input(mc.BG_REMOVE_MODEL, img), {"image": "https://a/i.png"})
        self.assertEqual(vmodel_client.build_input(mc.UPSCALE_4K_MODEL, img), {"image": "https://a/i.png", "scale": 4, "face_enhance": True})
        pair = {"ref_image": "https://a/p.png", "ref_target": "https://a/g.png"}
        self.assertEqual(vmodel_client.build_input(mc.TRY_ON_MODEL, pair), {"human_img": "https://a/p.png", "garm_img": "https://a/g.png", "garment_des": "studio outfit"})
        self.assertEqual(vmodel_client.build_input(mc.TRY_ON_MODEL, pair, "red dress")["garment_des"], "red dress")
        self.assertEqual(vmodel_client.build_input(mc.CLOTHING_MODEL, img, " white  suit "), {"image": "https://a/i.png", "prompt": "white suit"})
        with self.assertRaises(ai_provider.AIError):   # the outfit description is required
            vmodel_client.build_input(mc.CLOTHING_MODEL, img, "  ")

    def test_funds_errors_are_recognised_only_for_vmodel(self):
        def err(raw):
            e = ai_provider.AIError("Не удалось запустить генерацию. Попробуйте позже.")
            e.raw = raw
            return e
        for raw in ("vmodel create HTTP 402: payment required", "vmodel failed: insufficient balance", "vmodel create HTTP 422: Not enough credits"):
            self.assertTrue(vmodel_client.is_funds_error(err(raw)), raw)
        for raw in ("vmodel create HTTP 422: no face", "fal submit HTTP 402: balance", ""):
            self.assertFalse(vmodel_client.is_funds_error(err(raw)), raw)
        import web_jobs
        text, tech = web_jobs.classify_error(err("vmodel create HTTP 402: payment required"))
        self.assertEqual(text, web_jobs.ERROR_PROVIDER_FUNDS)
        self.assertNotIn("VModel", text)
        self.assertNotEqual(web_jobs.classify_error(err("vmodel create HTTP 422: no face"))[0], web_jobs.ERROR_PROVIDER_FUNDS)

    def test_missing_or_non_https_inputs_are_refused(self):
        for links in ({}, {"ref_image": "https://a/d.png"}, {"ref_image": "http://a/d.png", "ref_target": "https://a/t.png"}):
            with self.assertRaises(ai_provider.AIError):
                vmodel_client.build_input(mc.FACESWAP_PHOTO_MODEL, links)

    async def test_unset_token_is_a_clean_error_without_a_request(self):
        with mock.patch.dict(os.environ, {"VMODEL_API_TOKEN": ""}), mock.patch.object(vmodel_client, "_session", side_effect=AssertionError("no network")):
            with self.assertRaises(ai_provider.AIError) as ctx:
                await vmodel_client.run(mc.FACESWAP_PHOTO_MODEL, {}, "фото")
        self.assertNotIn("tok-secret", str(ctx.exception))

    async def test_create_sends_version_input_and_bearer_through_the_proxy(self):
        session = FakeSession(posts=[FakeResponse(200, {"code": 200, "result": {"task_id": "task-12345"}})])
        with mock.patch.object(vmodel_client, "proxy_url", lambda: "http://xray:1080"):
            task = await vmodel_client._create(session, mc.TALKING_MODEL, {"avatar": "https://a/p.png", "speech": "https://a/s.mp3", "resolution": "720"})
        self.assertEqual(task, "task-12345")
        method, url, kw = session.calls[0]
        self.assertEqual((method, url), ("POST", "https://api.vmodel.ai/api/tasks/v1/create"))
        self.assertEqual(kw["json"]["version"], VERSIONS[mc.TALKING_MODEL])
        self.assertEqual(kw["proxy"], "http://xray:1080")
        self.assertEqual(kw["headers"], {"Authorization": "Bearer tok-secret-value"})

    async def test_create_rejects_a_non_200_code_or_a_missing_task_id_with_the_message(self):
        for reply in ({"code": 401, "result": {"task_id": "task-12345"}, "message": "bad token"}, {"code": 200, "result": {}}, {"code": 200, "message": "x"}):
            with self.assertRaises(ai_provider.AIError) as ctx:
                await vmodel_client._create(FakeSession(posts=[FakeResponse(200, reply)]), mc.TALKING_MODEL, {})
            self.assertTrue(ctx.exception.raw.startswith("vmodel create failed"), reply)
        with self.assertRaises(ai_provider.AIError) as ctx:
            await vmodel_client._create(FakeSession(posts=[FakeResponse(200, {"code": 402, "message": "insufficient balance"})]), mc.TALKING_MODEL, {})
        self.assertTrue(vmodel_client.is_funds_error(ctx.exception))

    async def test_status_output_may_be_a_string_or_a_list_and_a_bad_code_fails(self):
        for output in ("https://cdn.example.com/a.png", ["https://cdn.example.com/a.png"]):
            task = await vmodel_client._wait(FakeSession(gets=[FakeResponse(200, {"code": 200, "result": {"task_id": "t-123456", "status": "succeeded", "output": output}})]), "t-123456", 5, 0)
            self.assertEqual(vmodel_client._output_url(task), "https://cdn.example.com/a.png")
        with self.assertRaises(ai_provider.AIError):
            await vmodel_client._wait(FakeSession(gets=[FakeResponse(200, {"code": 500, "message": "boom"})]), "t-123456", 5, 0)
        for state in ("failed", "canceled"):
            with self.assertRaises(ai_provider.AIError):
                await vmodel_client._wait(FakeSession(gets=[FakeResponse(200, {"code": 200, "result": {"status": state, "error": "x"}})]), "t-123456", 5, 0)

    def test_hairstyle_and_watermark_inputs(self):
        self.assertEqual(vmodel_client.build_input(mc.HAIRSTYLE_MODEL, {"ref_image": "https://a/p.png"}), {"image": "https://a/p.png", "hairstyle": "natural trendy hairstyle"})
        self.assertEqual(vmodel_client.build_input(mc.HAIRSTYLE_MODEL, {"ref_image": "https://a/p.png"}, "каре")["hairstyle"], "каре")
        self.assertEqual(vmodel_client.build_input(mc.WATERMARK_MODEL, {"ref_image": "https://a/p.png"}, "ignored"), {"image": "https://a/p.png"})

    async def test_create_outcomes(self):
        for status, error in ((429, ai_provider.TransientError), (503, ai_provider.UnknownOutcome), (500, ai_provider.UnknownOutcome), (502, ai_provider.UnknownOutcome)):
            with self.assertRaises(error, msg=status):
                await vmodel_client._create(FakeSession(posts=[FakeResponse(status)]), mc.FACESWAP_PHOTO_MODEL, {})
        with self.assertRaises(ai_provider.AIError) as ctx:   # 4xx: refused, the reason stays in .raw and is never shown to users
            await vmodel_client._create(FakeSession(posts=[FakeResponse(422, text="bad face")]), mc.FACESWAP_PHOTO_MODEL, {})
        self.assertNotIsInstance(ctx.exception, ai_provider.UnknownOutcome)
        self.assertIn("bad face", ctx.exception.raw)
        with self.assertRaises(ai_provider.AIError):   # no task id in a 200
            await vmodel_client._create(FakeSession(posts=[FakeResponse(200, {"code": 500})]), mc.FACESWAP_PHOTO_MODEL, {})

    async def test_poll_tolerates_transient_status_errors_then_succeeds(self):
        session = FakeSession(gets=[FakeResponse(503), FakeResponse(500), FakeResponse(200, {"result": {"status": "processing"}}), done()])
        with mock.patch.object(vmodel_client, "proxy_url", lambda: None):
            task = await vmodel_client._wait(session, "task-12345", 100, 0)
        self.assertEqual(vmodel_client._output_url(task), "https://cdn.example.com/out.mp4")
        self.assertEqual(session.calls[0][1], "https://api.vmodel.ai/api/tasks/v1/get/task-12345")

    async def test_deadline_is_unknown_outcome_not_a_refund_signal(self):
        for response in (FakeResponse(200, {"result": {"status": "processing"}}), FakeResponse(503)):
            with self.assertRaises(ai_provider.UnknownOutcome):
                await vmodel_client._wait(FakeSession(gets=[response]), "task-12345", 0, 0)

    async def test_status_unreachable_for_the_grace_period_is_unknown_outcome(self):
        with mock.patch.object(vmodel_client, "POLL_ERROR_GRACE", 0.0), mock.patch.object(vmodel_client, "MAX_POLL_ERRORS", 3):
            with self.assertRaises(ai_provider.UnknownOutcome):
                await vmodel_client._wait(FakeSession(gets=[FakeResponse(503)]), "task-12345", 1000, 0.001)

    async def test_failed_task_is_a_plain_error_with_the_reason_in_raw(self):
        with self.assertRaises(ai_provider.AIError) as ctx:
            await vmodel_client._wait(FakeSession(gets=[FakeResponse(200, {"result": {"status": "failed", "error": "no face detected"}})]), "task-12345", 100, 0)
        self.assertNotIsInstance(ctx.exception, ai_provider.UnknownOutcome)
        self.assertIn("no face detected", ctx.exception.raw)
        self.assertNotIn("no face", str(ctx.exception))

    async def test_run_creates_once_remembers_the_task_and_downloads(self):
        seen = []

        async def remember(task_id):
            seen.append(task_id)
        links = {"ref_image": "https://a/d.png", "ref_video": "https://a/v.mp4"}
        with mock.patch.object(vmodel_client, "_create", mock.AsyncMock(return_value="task-12345")) as create, \
                mock.patch.object(vmodel_client, "_wait", mock.AsyncMock(return_value={"output": "https://cdn.example.com/o.mp4"})), \
                mock.patch.object(vmodel_client, "_download", mock.AsyncMock(return_value=b"MP4")):
            self.assertEqual(await vmodel_client.run(mc.FACESWAP_VIDEO_MODEL, links, "видео", on_request=remember), b"MP4")
        self.assertEqual((seen, create.await_count), (["task-12345"], 1))

    async def test_resume_never_creates_a_second_paid_task(self):
        with mock.patch.object(vmodel_client, "_create", mock.AsyncMock(side_effect=AssertionError("paid POST repeated"))), \
                mock.patch.object(vmodel_client, "_wait", mock.AsyncMock(return_value={"output": "https://cdn.example.com/o.mp4"})), \
                mock.patch.object(vmodel_client, "_download", mock.AsyncMock(return_value=b"MP4")):
            self.assertEqual(await vmodel_client.run(mc.FACESWAP_VIDEO_MODEL, {}, "видео", resume="task-12345"), b"MP4")

    async def test_backend_uses_no_other_provider_and_prefixes_the_saved_task(self):
        async def remember(value):
            return None
        with mock.patch.object(vmodel_client, "run", mock.AsyncMock(return_value=b"X")) as run, mock.patch.object(main, "note_provider", lambda *a: None):
            out = await main.WebBackend().vmodel(mc.TALKING_MODEL, {"ref_image": "https://a/p"}, "", on_request=remember, resume="vmodel:task-12345")
        self.assertEqual(out.data, b"X")
        self.assertEqual(run.await_args.kwargs["resume"], "task-12345")


class Catalog(unittest.TestCase):
    def test_four_image_utilities(self):
        for key, model, inputs in ((BG, mc.BG_REMOVE_MODEL, ("ref_image",)), (UP, mc.UPSCALE_4K_MODEL, ("ref_image",)),
                                   (TRY, mc.TRY_ON_MODEL, ("ref_image", "ref_target")), (CLOTH, mc.CLOTHING_MODEL, ("ref_image",))):
            s = cat_spec(key)
            self.assertEqual((s.model, s.kind, s.provider, s.inputs, s.web_only), (model, "image", "vmodel", inputs, True), key)
        self.assertEqual([cat_spec(k).title for k in (BG, UP, TRY, CLOTH)], ["Удаление фона (PNG)", "Улучшение качества 4K", "Примерка товара (Try-On)", "Смена одежды (по промпту)"])
        self.assertEqual({k: cat_spec(k).fallback_usd for k in (BG, UP, TRY, CLOTH)}, {BG: Decimal("0.002"), UP: Decimal("0.005"), TRY: Decimal("0.025"), CLOTH: Decimal("0.020")})
        self.assertEqual(mc.VMODEL_PROMPT_REQUIRED, {CLOTH})

    def test_utility_slots_are_hidden_from_the_picker_but_stay_in_the_registry(self):
        for key in (BG, UP, TRY, CLOTH, PHOTO, HAIR, WM):
            self.assertTrue(cat_spec(key).hidden, key)
            self.assertIn(key, mc.ALL)
        for key in (VIDEO, TALK):
            self.assertFalse(cat_spec(key).hidden, key)
        self.assertEqual((cat_spec(HAIR).title, cat_spec(HAIR).model, cat_spec(HAIR).fallback_usd), ("Примерка причёски", mc.HAIRSTYLE_MODEL, Decimal("0.0150")))
        self.assertEqual((cat_spec(WM).title, cat_spec(WM).model, cat_spec(WM).fallback_usd), ("Удаление водяных знаков", mc.WATERMARK_MODEL, Decimal("0.0050")))

    def test_scenarios_route_to_vmodel_slots(self):
        one = [("x", "image/png")]
        for preset, prompt, slot in (("rmbg", "", BG), ("upscale", "", UP), ("hd", "", UP), ("clothes", "рубашка", CLOTH), ("erase", "", WM), ("erase", "убери человека", WM), ("hairstyle", "", HAIR)):
            self.assertEqual(mc.vmodel_edit_slot({"edit_preset": preset, "prompt": prompt, "images": one}), slot, preset)
        two = one * 2
        self.assertEqual(mc.vmodel_edit_slot({"edit_preset": "faceswap", "images": two}), PHOTO)
        self.assertEqual(mc.vmodel_edit_slot({"edit_preset": "tryon", "images": two}), TRY)
        for form in ({"edit_preset": "anime", "images": one}, {"edit_preset": "bg", "images": one, "prompt": "лес"}, {"edit_preset": "rmbg,erase", "images": one}, {"edit_preset": "rmbg", "images": one, "count": 2}):
            self.assertIsNone(mc.vmodel_edit_slot(form), form)
        self.assertEqual(mc.CHAIN_PRESETS, ("erase", "rmbg", "anime"))

    def test_editor_ribbon_has_the_new_scenarios(self):
        for key in ("faceswap", "tryon", "hairstyle", "upscale"):
            self.assertIn(key, mc.BROWSER_EDIT_ACTIONS)
        self.assertNotIn("faceswap", mc.EDIT_ACTIONS)   # the Telegram bot never offers them
        self.assertEqual(mc.parse_edit_chain("faceswap"), ["faceswap"])
        self.assertIsNone(mc.parse_edit_chain("faceswap,rmbg"))

    def test_three_vmodel_slots_with_exactly_their_inputs(self):
        for key, model, kind, inputs in ((PHOTO, mc.FACESWAP_PHOTO_MODEL, "image", ("ref_image", "ref_target")),
                                         (VIDEO, mc.FACESWAP_VIDEO_MODEL, "video", ("ref_image", "ref_video")),
                                         (TALK, mc.TALKING_MODEL, "video", ("ref_image", "ref_audio"))):
            s = cat_spec(key)
            self.assertEqual((s.model, s.kind, s.provider, s.inputs, s.web_only), (model, kind, "vmodel", inputs, True), key)
        self.assertEqual(cat_spec(PHOTO).title, "Замена лица (Фото)")
        self.assertEqual(cat_spec(VIDEO).title, "Замена лица (Видео)")
        self.assertEqual(cat_spec(TALK).title, "Говорящее фото (Lip Sync)")

    def test_no_other_model_gets_these_inputs(self):
        for s in mc.CATALOG:
            if s.provider != "vmodel":
                self.assertNotIn("ref_target", s.inputs, s.key)

    def test_vmodel_models_are_not_offered_in_the_telegram_bot(self):
        prices = {s.key: {} for s in mc.CATALOG}
        with mock.patch.object(main, "telegram_jobs", object()):
            for kind in ("image", "video"):
                self.assertFalse({s.key for s in main.telegram_models(kind, prices)} & {PHOTO, VIDEO, TALK, BG, UP, TRY, CLOTH, HAIR, WM}, kind)


class Pricing(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        env = mock.patch.dict(os.environ, TOKEN)
        env.start()
        self.addCleanup(env.stop)

    async def quote(self, key, seconds=0):
        return await mc.quote(cat_spec(key), catalog={}, cbr=Decimal(90), media={}, ref_seconds=seconds)

    async def test_coins_come_from_the_standard_margin_formula(self):
        photo, talk = await self.quote(PHOTO), await self.quote(TALK, 5)
        self.assertEqual((photo.api_usd, photo.credits), (Decimal("0.004"), pricing.fixed_price(Decimal("0.004"), Decimal(90), "vmodel_micro")))
        self.assertEqual((talk.api_usd, talk.credits), (Decimal("0.025"), pricing.fixed_price(Decimal("0.025"), Decimal(90), "vmodel_heavy")))
        self.assertTrue(photo.available and talk.available)
        for key, usd in ((BG, "0.002"), (UP, "0.005"), (TRY, "0.025"), (CLOTH, "0.020"), (HAIR, "0.0150"), (WM, "0.0050")):
            q = await self.quote(key)
            self.assertEqual((q.api_usd, q.credits), (Decimal(usd), pricing.fixed_price(Decimal(usd), Decimal(90), cat_spec(key).category)), key)

    async def test_video_is_billed_per_whole_second_of_the_target_clip(self):
        for seconds, billed in ((10, 10), (4.2, 5), (0, 2), (1, 2), (99, 30)):
            q = await self.quote(VIDEO, seconds)
            self.assertEqual(q.api_usd, Decimal("0.008") * billed, seconds)
            self.assertEqual(q.credits, pricing.fixed_price(Decimal("0.008") * billed, Decimal(90), "vmodel_heavy"))
        self.assertLess((await self.quote(VIDEO, 5)).credits, (await self.quote(VIDEO, 20)).credits)

    async def test_talking_photo_is_billed_per_whole_second_of_the_speech(self):
        for seconds, billed in ((5, 5), (4.2, 5), (0, 2), (1, 2), (30, 30), (99, 30)):
            q = await self.quote(TALK, seconds)
            self.assertEqual(q.api_usd, Decimal("0.005") * billed, seconds)
            self.assertEqual(q.credits, pricing.fixed_price(Decimal("0.005") * billed, Decimal(90), "vmodel_heavy"))
        self.assertLess((await self.quote(TALK, 5)).credits, (await self.quote(TALK, 30)).credits)
        item = next(i for i in await mc.storefront() if i["key"] == TALK)
        self.assertTrue(item["talking"])
        self.assertEqual(item["refsec"], [2, 30])
        self.assertEqual(len(item["refsecprices"]), 31)

    async def test_every_price_keeps_the_margin_watchdog_green(self):
        for key, seconds in ((PHOTO, 0), (TALK, 2), (TALK, 30), (VIDEO, 2), (VIDEO, 30), (BG, 0), (UP, 0), (TRY, 0), (CLOTH, 0), (HAIR, 0), (WM, 0)):
            q = await self.quote(key, seconds)
            row = margin_watchdog.evaluate({"credits_charged": q.credits, "api_usd": q.api_usd}, Decimal(90))
            self.assertEqual(row["anomalies"], [], (key, seconds, row["gross_margin_pct"]))

    async def test_net_margin_bands(self):
        """Net margin = watchdog formula with the 12.5 % top-up fee: micro-utilities 90-95 %, heavier models 70-85 %."""
        def net(q):
            revenue = Decimal(q.credits) * pricing.NET_RUB_PER_CREDIT * margin_watchdog.TOPUP_NET_FACTOR
            return (revenue - q.api_usd * 90) / revenue * 100
        for key in (BG, WM, UP, PHOTO):
            self.assertTrue(90 <= net(await self.quote(key)) <= 95, key)
        for key, seconds in ((VIDEO, 2), (VIDEO, 30), (TALK, 2), (TALK, 30), (TRY, 0), (CLOTH, 0), (HAIR, 0)):
            self.assertTrue(70 <= net(await self.quote(key, seconds)) <= 85, (key, seconds))

    async def test_unavailable_without_a_token(self):
        with mock.patch.dict(os.environ, {"VMODEL_API_TOKEN": ""}):
            self.assertFalse((await self.quote(PHOTO)).available)

    async def test_storefront_exposes_inputs_and_exact_second_prices(self):
        items = {i["key"]: i for i in await mc.storefront() if i["key"] in (PHOTO, VIDEO, TALK)}
        self.assertEqual(set(items), {PHOTO, VIDEO, TALK})
        self.assertTrue(all(i["vmodel"] for i in items.values()))
        self.assertEqual(items[PHOTO]["inputs"], ["ref_image", "ref_target"])
        self.assertEqual((items[VIDEO]["refsec"], len(items[VIDEO]["refsecprices"])), ([2, 30], 31))


def fields(model, **extra):
    return {"action": "generate", "model": model, "prompt": "", "request_id": "req-12345678", **extra}


class Form(unittest.TestCase):
    def ok(self, model, refs, **extra):
        return mini_app.validate_form(fields(model, **extra), [], browser=True, refs=refs)

    def test_photo_swap_takes_two_photos_and_an_empty_prompt(self):
        out = self.ok(PHOTO, {"ref_image": PNG, "ref_target": PNG})
        self.assertEqual(sorted(out["refs"]), ["ref_image", "ref_target"])
        self.assertEqual(out["prompt"], "Замена лица (Фото)")   # the prompt is optional: the title keeps the history readable

    def test_video_swap_window_and_both_files(self):
        self.assertAlmostEqual(self.ok(VIDEO, {"ref_image": PNG, "ref_video": mp4(20)})["refs"]["ref_video"][2], 20)
        for refs in ({}, {"ref_image": PNG}, {"ref_video": mp4(5)}, {"ref_image": PNG, "ref_video": mp4(1)}, {"ref_image": PNG, "ref_video": mp4(31)},
                     {"ref_image": PNG, "ref_video": mp4(5), "ref_target": PNG}, {"ref_image": GIF, "ref_video": mp4(5)}):
            with self.assertRaises(mini_app.FormError, msg=list(refs)):
                self.ok(VIDEO, refs)

    def test_talking_photo_validates_the_speech(self):
        self.assertAlmostEqual(self.ok(TALK, {"ref_image": PNG, "ref_audio": wav(5)})["refs"]["ref_audio"][2], 5, places=1)
        for refs in ({"ref_image": PNG}, {"ref_audio": wav(5)}, {"ref_image": PNG, "ref_audio": wav(1)}, {"ref_image": PNG, "ref_audio": wav(31)},
                     {"ref_image": PNG, "ref_audio": b"not audio at all"}):
            with self.assertRaises(mini_app.FormError, msg=list(refs)):
                self.ok(TALK, refs)

    def test_no_duration_no_frames_no_telegram(self):
        refs = {"ref_image": PNG, "ref_video": mp4(5)}
        with self.assertRaises(mini_app.FormError):
            self.ok(VIDEO, refs, duration="10")
        with self.assertRaises(mini_app.FormError):
            mini_app.validate_form(fields(VIDEO), [PNG], browser=True, refs=refs)
        with self.assertRaises(mini_app.FormError):
            mini_app.validate_form(fields(VIDEO), [], browser=False, refs=refs)

    def test_other_models_reject_the_target_slot(self):
        with self.assertRaises(mini_app.FormError):
            mini_app.validate_form(fields("seedance_flash", prompt="p"), [], browser=True, refs={"ref_target": PNG})


class EditorForms(unittest.TestCase):
    def form(self, preset, n, prompt="", **extra):
        return mini_app.validate_form({"action": "photo_edit", "edit_tier": "upscale" if preset == "upscale" else "speed", "edit_preset": preset, "prompt": prompt,
                                       "request_id": "req-12345678", **extra}, [PNG] * n, browser=True)

    def test_exact_photo_counts_of_the_vmodel_scenarios(self):
        for preset, n in (("faceswap", 2), ("tryon", 2), ("hairstyle", 1), ("rmbg", 1), ("erase", 1), ("clothes", 1), ("upscale", 1)):
            self.assertEqual(self.form(preset, n, "платье" if preset == "clothes" else "")["edit_preset"], preset)
            with self.assertRaises(mini_app.FormError, msg=preset):
                self.form(preset, 1 if n == 2 else 2, "платье" if preset == "clothes" else "")
        with self.assertRaises(mini_app.FormError):
            self.form("hairstyle", 1, count="2")


class ImageUtilityForms(unittest.TestCase):
    def ok(self, model, refs, prompt="", **extra):
        return mini_app.validate_form({**fields(model, **extra), "prompt": prompt}, [], browser=True, refs=refs)

    def test_single_slot_models_take_exactly_one_photo_and_no_prompt(self):
        for model in (BG, UP):
            out = self.ok(model, {"ref_image": PNG})
            self.assertEqual(list(out["refs"]), ["ref_image"])
            self.assertEqual(out["prompt"], cat_spec(model).title)
            for refs in ({}, {"ref_image": PNG, "ref_target": PNG}, {"ref_image": GIF}):
                with self.assertRaises(mini_app.FormError, msg=(model, list(refs))):
                    self.ok(model, refs)

    def test_try_on_needs_both_photos_and_defaults_the_description(self):
        self.assertEqual(self.ok(TRY, {"ref_image": PNG, "ref_target": PNG})["prompt"], "studio outfit")
        self.assertEqual(self.ok(TRY, {"ref_image": PNG, "ref_target": PNG}, "синее платье")["prompt"], "синее платье")
        with self.assertRaises(mini_app.FormError):
            self.ok(TRY, {"ref_image": PNG})

    def test_clothing_change_requires_the_outfit_text(self):
        self.assertEqual(self.ok(CLOTH, {"ref_image": PNG}, "чёрный костюм")["prompt"], "чёрный костюм")
        with self.assertRaises(mini_app.FormError):
            self.ok(CLOTH, {"ref_image": PNG})


class Balances(unittest.IsolatedAsyncioTestCase):
    def test_parse_vmodel_accepts_known_shapes_and_skips_the_rest(self):
        import provider_balances as pb
        self.assertEqual(pb.parse_vmodel({"result": {"balance": 3.5}}), Decimal("3.5"))
        self.assertEqual(pb.parse_vmodel({"credits": "2"}), Decimal("2"))
        for bad in (None, [], {}, {"result": {"x": 1}}):
            self.assertIsNone(pb.parse_vmodel(bad))

    async def test_unusable_endpoint_is_na_not_an_error_and_a_low_balance_alerts(self):
        import provider_balances as pb
        with mock.patch.dict(os.environ, TOKEN), mock.patch.object(pb, "_fetch_one", mock.AsyncMock(side_effect=ValueError("HTTP 404"))):
            rows = {r["name"]: r for r in await pb.fetch_all()}
        self.assertEqual(rows["vmodel"]["status"], "na")
        with mock.patch.dict(os.environ, TOKEN), mock.patch.object(pb, "_fetch_one", mock.AsyncMock(return_value=Decimal("0.4"))):
            rows = {r["name"]: r for r in await pb.fetch_all()}
        self.assertEqual(rows["vmodel"]["status"], "low")   # below the default $10 threshold -> check_once alerts the admins

    async def test_empty_account_alerts_once_per_cooldown(self):
        import provider_balances as pb
        sent = []

        async def notify(text):
            sent.append(text)
        pb._memory.pop("vmodel:empty", None)
        pb.set_notifier(notify)
        self.addCleanup(pb.set_notifier, None)
        with mock.patch.object(pb, "_client", lambda: None):
            self.assertTrue(await pb.report_empty("vmodel"))
            self.assertFalse(await pb.report_empty("vmodel"))
        self.assertEqual(len(sent), 1)
        self.assertNotIn("tok-secret", sent[0])

    async def test_backend_alerts_on_a_402_and_still_raises(self):
        import provider_balances as pb
        error = ai_provider.AIError("x")
        error.raw = "vmodel create HTTP 402: payment required"
        with mock.patch.object(vmodel_client, "run", mock.AsyncMock(side_effect=error)), mock.patch.object(pb, "report_empty", mock.AsyncMock()) as report:
            with self.assertRaises(ai_provider.AIError):
                await main.WebBackend().vmodel(mc.TRY_ON_MODEL, {}, "")
        report.assert_awaited_once_with("vmodel")


class Jobs(JobCase):
    def setUp(self):
        self.env = mock.patch.dict(os.environ, {"WEB_SESSION_SECRET": "s" * 40, "WEB_BASE_URL": "https://example.test", **TOKEN})
        self.env.start()
        self.addCleanup(self.env.stop)

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.seen, self.quotes = {}, []

        async def vmodel(model, links, prompt="", on_request=None, resume=None):
            self.seen.update(model=model, links=links, prompt=prompt)
            return SimpleNamespace(data=PNG if model == mc.FACESWAP_PHOTO_MODEL else b"\x00\x00\x00\x18ftypisom" + b"\x00" * 32, api_usd=None)

        async def quote(spec, **kw):
            self.quotes.append(kw)
            return SimpleNamespace(available=True, credits=7, model=spec.model, api_usd=Decimal("0.01"), live_rates=False)
        self.backend.vmodel, self.backend.quote = vmodel, quote

    def edit_form(self, preset, n=1, prompt="", tier="speed"):
        fd = self.form(action="photo_edit", model=None, edit_tier="upscale" if preset == "upscale" else tier, edit_preset=preset, prompt=prompt)
        for i in range(n):
            fd.add_field("images[]", PNG, filename=f"{i}.png", content_type="image/png")
        return fd

    async def run_edit(self, *args, **kw):
        r = await self.post(self.edit_form(*args, **kw))
        self.assertEqual(r.status, 202, await r.text())
        gid = (await r.json())["generation_id"]
        await self.settle()
        return self.db.by_id[gid]

    async def test_single_scenarios_run_on_vmodel_only(self):
        self.backend.edit = mock.AsyncMock(side_effect=AssertionError("no LLM path"))
        for preset, prompt, n, model, slot, roles in (("rmbg", "", 1, mc.BG_REMOVE_MODEL, BG, ["ref_image"]), ("erase", "убери человека", 1, mc.WATERMARK_MODEL, WM, ["ref_image"]),
                                                      ("clothes", "чёрный костюм", 1, mc.CLOTHING_MODEL, CLOTH, ["ref_image"]), ("hairstyle", "каре", 1, mc.HAIRSTYLE_MODEL, HAIR, ["ref_image"]),
                                                      ("faceswap", "", 2, mc.FACESWAP_PHOTO_MODEL, PHOTO, ["ref_image", "ref_target"]), ("tryon", "", 2, mc.TRY_ON_MODEL, TRY, ["ref_image", "ref_target"]),
                                                      ("upscale", "", 1, mc.UPSCALE_4K_MODEL, UP, ["ref_image"])):
            row = await self.run_edit(preset, n, prompt)
            self.assertEqual((row["status"], row["model_slot"], self.seen["model"], sorted(self.seen["links"])), ("succeeded", slot, model, roles), preset)
            self.assertTrue(all(v.startswith("https://example.test/api/public/job-input/") for v in self.seen["links"].values()))
        self.assertEqual(self.seen["prompt"], "")

    async def test_upscale_falls_back_to_kie_only_before_a_task_exists(self):
        async def kie(link):
            return SimpleNamespace(data=PNG, filename="k.png", api_usd=None)
        self.backend.upscale = kie

        async def broken(model, links, prompt="", on_request=None, resume=None):
            raise ai_provider.TransientError("down")
        self.backend.vmodel = broken
        self.assertEqual((await self.run_edit("upscale"))["status"], "succeeded")

        async def after_task(model, links, prompt="", on_request=None, resume=None):
            await on_request("vmodel:task-12345")
            raise ai_provider.AIError("failed after creation")
        self.backend.vmodel = after_task
        self.assertEqual((await self.run_edit("upscale"))["status"], "failed")

    async def test_a_chain_runs_rmbg_and_erase_on_vmodel_and_anime_on_the_llm(self):
        calls = []

        async def edit(model, system, photos):
            calls.append("llm")
            return SimpleNamespace(data=PNG, filename="e.png", api_usd=None)
        self.backend.edit = edit
        row = await self.run_edit("erase,rmbg,anime")
        self.assertEqual((row["status"], calls, self.seen["model"]), ("succeeded", ["llm"], mc.BG_REMOVE_MODEL))

    def priced(self, **by_key):
        """Quotes by catalog slot: the VModel slots and the LLM tier get different prices, so a per-step sum differs from `tier x steps`."""
        async def quote(spec, **kw):
            return SimpleNamespace(available=True, credits=by_key.get(spec.key, 20), model=spec.model, api_usd=Decimal("0.01"), live_rates=False)
        self.backend.quote = quote

    async def test_a_chain_is_priced_per_step_not_tier_times_steps(self):
        self.backend.edit = mock.AsyncMock(return_value=SimpleNamespace(data=PNG, filename="e.png", api_usd=None))

        async def vmodel(model, links, prompt="", on_request=None, resume=None):
            return SimpleNamespace(data=PNG, filename="v.png", api_usd=None)
        self.backend.vmodel = vmodel
        self.priced(**{BG: 5, WM: 9})
        for preset, expected in (("erase,rmbg", 14), ("erase,rmbg,anime", 34), ("rmbg,anime", 25)):   # 9+5 / 9+5+20 / 5+20, never 20 x steps
            row = await self.run_edit(preset)
            self.assertEqual((row["status"], row["error"]), ("succeeded", None), preset)
            self.assertEqual(row["reserved_paid"] + row["reserved_bonus"], expected, preset)   # reservation
            self.assertEqual(row["charged_credits"], expected, preset)                         # capture
            self.assertEqual(sum(row["params"]["quote"]["steps"]), expected, preset)

    async def test_single_and_llm_edits_keep_one_unit_price(self):
        self.backend.edit = mock.AsyncMock(return_value=SimpleNamespace(data=PNG, filename="e.png", api_usd=None))
        self.priced(**{BG: 5})
        for preset, expected in (("rmbg", 5), ("anime", 20)):
            row = await self.run_edit(preset)
            self.assertEqual((row["reserved_paid"], row["charged_credits"]), (expected, expected), preset)

    def test_the_llm_pill_is_hidden_for_vmodel_only_steps(self):
        html = open(os.path.join(os.path.dirname(__file__), "..", "app.html"), encoding="utf-8").read()
        self.assertIn("mp.hidden=L.length>0&&!llm.length", html)
        self.assertIn("Модель для шага „", html)
        self.assertIn("comp.addEventListener('gs-accepted',mpSync)", html)

    def swap_form(self, model, **parts):
        fd = self.form(model=model, prompt="")
        for name, (data, ctype) in parts.items():
            fd.add_field(name, data, filename="f", content_type=ctype)
        return fd

    def leftovers(self):
        return [f for _, _, files in os.walk(self.tmp.name) for f in files]

    async def test_photo_swap_sends_signed_links_stores_a_png_and_deletes_the_inputs(self):
        r = await self.post(self.swap_form(PHOTO, ref_image=(PNG, "image/png"), ref_target=(PNG, "image/png")))
        self.assertEqual(r.status, 202, await r.text())
        gid = (await r.json())["generation_id"]
        await self.settle()
        self.assertEqual(self.seen["model"], mc.FACESWAP_PHOTO_MODEL)
        self.assertEqual(sorted(self.seen["links"]), ["ref_image", "ref_target"])
        self.assertTrue(all(v.startswith("https://example.test/api/public/job-input/") for v in self.seen["links"].values()))
        row = (await (await self.client.get(f"/api/miniapp/history/{gid}")).json())["item"]
        self.assertEqual((row["status"], row["credits"]), ("succeeded", 7))
        self.assertEqual(len(self.leftovers()), 1)   # only the result: both input files are gone

    async def test_video_swap_keeps_the_original_audio_and_measures_the_clip(self):
        r = await self.post(self.swap_form(VIDEO, ref_image=(PNG, "image/png"), ref_video=(mp4(12.4), "video/mp4")))
        self.assertEqual(r.status, 202, await r.text())
        await self.settle()
        self.assertEqual(sorted(self.seen["links"]), ["ref_image", "ref_video"])
        self.assertEqual([q.get("ref_seconds") for q in self.quotes], [13, 13])   # quoted at acceptance and at execution
        self.assertEqual(self.seen["prompt"], "Замена лица (Видео)")

    async def test_trend_card_submission_sends_only_the_selfie_plus_the_cards_clip(self):
        r = await self.post(self.swap_form(VIDEO, ref_image=(PNG, "image/png"), ref_video=(mp4(8), "video/mp4"), trend=(b"7", "text/plain")))
        self.assertIn(r.status, (202, 400))   # the multipart helper sends `trend` as a file part: the real client sends a plain field
        fd = self.form(model=VIDEO, prompt="", trend="7")
        for name, data, ctype in (("ref_image", PNG, "image/png"), ("ref_video", mp4(8), "video/mp4")):
            fd.add_field(name, data, filename="f", content_type=ctype)
        r = await self.post(fd)
        self.assertEqual(r.status, 202, await r.text())
        await self.settle()
        self.assertEqual(self.seen["model"], mc.FACESWAP_VIDEO_MODEL)
        self.assertEqual(sorted(self.seen["links"]), ["ref_image", "ref_video"])

    async def test_try_on_job_passes_both_links_and_the_description(self):
        r = await self.post(self.swap_form(TRY, ref_image=(PNG, "image/png"), ref_target=(PNG, "image/png")))
        self.assertEqual(r.status, 202, await r.text())
        await self.settle()
        self.assertEqual((self.seen["model"], sorted(self.seen["links"]), self.seen["prompt"]), (mc.TRY_ON_MODEL, ["ref_image", "ref_target"], "studio outfit"))

    async def test_empty_vmodel_account_refunds_with_the_neutral_message(self):
        async def empty(*a, **kw):
            error = ai_provider.AIError("Не удалось запустить генерацию. Попробуйте позже.")
            error.raw = "vmodel create HTTP 402: payment required"
            raise error
        self.backend.vmodel = empty
        r = await self.post(self.swap_form(BG, ref_image=(PNG, "image/png")))
        gid = (await r.json())["generation_id"]
        await self.settle()
        row = (await (await self.client.get(f"/api/miniapp/history/{gid}")).json())["item"]
        self.assertEqual(row["status"], "failed")
        self.assertIn("монетки возвращены", row["error"])
        self.assertNotIn("VModel", row["error"])
        self.assertEqual(self.leftovers(), [])

    async def test_talking_photo_job(self):
        r = await self.post(self.swap_form(TALK, ref_image=(PNG, "image/png"), ref_audio=(wav(4), "audio/wav")))
        self.assertEqual(r.status, 202, await r.text())
        await self.settle()
        self.assertEqual(sorted(self.seen["links"]), ["ref_audio", "ref_image"])

    async def test_incomplete_requests_are_400_and_nothing_is_billed(self):
        before = len(self.db.by_id)
        for model, parts in ((PHOTO, {"ref_image": (PNG, "image/png")}), (VIDEO, {"ref_video": (mp4(5), "video/mp4")}), (TALK, {}),
                             (PHOTO, {"ref_image": (PNG, "image/png"), "ref_video": (mp4(5), "video/mp4")})):
            self.assertEqual((await self.post(self.swap_form(model, **parts))).status, 400, (model, list(parts)))
        self.assertEqual((len(self.db.by_id), self.quotes), (before, []))

    async def test_provider_failure_refunds_and_deletes_every_file(self):
        async def broken(*a, **kw):
            raise ai_provider.AIError("boom")
        self.backend.vmodel = broken
        r = await self.post(self.swap_form(PHOTO, ref_image=(PNG, "image/png"), ref_target=(PNG, "image/png")))
        self.assertEqual(r.status, 202)
        await self.settle()
        self.assertTrue(all(j["status"] == "failed" for j in self.db.by_id.values()))
        self.assertEqual(self.leftovers(), [])

    async def test_missing_signing_secret_fails_and_refunds(self):
        with mock.patch.dict(os.environ, {"WEB_SESSION_SECRET": ""}):
            r = await self.post(self.swap_form(PHOTO, ref_image=(PNG, "image/png"), ref_target=(PNG, "image/png")))
            self.assertEqual(r.status, 202)
            await self.settle()
        self.assertTrue(all(j["status"] == "failed" for j in self.db.by_id.values()))
        self.assertEqual(self.leftovers(), [])


class TrendCards(unittest.TestCase):
    def check(self, model, files, seconds):
        data = {"model": model, "kind": "video", "prompt": "swap"}
        with mock.patch.object(mini_app, "check_reference_media", return_value=(b"x", "video/mp4", seconds)) as check:
            error = web_platform.WebPlatform.clean_drive(object(), data, files, None)
        return error, data, check

    def test_faceswap_card_takes_a_preloaded_clip_with_the_faceswap_window(self):
        error, data, check = self.check(VIDEO, {"drive": b"clip"}, 8)
        self.assertIsNone(error)
        self.assertEqual((data["drive_mime"], check.call_args.args[2:]), ("video/mp4", mc.FACESWAP_SECONDS))

    def test_motion_card_keeps_its_window_and_other_models_are_refused(self):
        self.assertEqual(self.check("kling26mc_720", {"drive": b"clip"}, 8)[2].call_args.args[2:], mc.MOTION_SECONDS)
        self.assertIn("Видео движения доступно", self.check("seedance_flash", {"drive": b"clip"}, 8)[0])
        self.assertIn(mc.FACESWAP_VIDEO_MODEL, mc.DRIVE_MODELS)


class BonusEligibility(unittest.TestCase):
    def test_ultra_cheap_photo_utilities_accept_bonus_expensive_slots_do_not(self):
        for key in (BG, UP, PHOTO, WM):
            self.assertFalse(cat_spec(key).paid_only, key)
        for key in (TRY, CLOTH, HAIR, VIDEO, "talking_photo"):
            self.assertTrue(cat_spec(key).paid_only, key)


class BackgroundRemoveSlug(unittest.TestCase):
    def test_bg_remove_uses_published_slug_and_image_field(self):
        self.assertEqual(mc.BG_REMOVE_MODEL, "vmodel/image-background-remove")
        self.assertNotIn("vmodel/background-remover", vmodel_client.VERSIONS)
        self.assertEqual({x.key: x for x in mc.CATALOG}[BG].model, mc.BG_REMOVE_MODEL)
        self.assertEqual(vmodel_client.build_input(mc.BG_REMOVE_MODEL, {"ref_image": "https://x.example/a.png"}), {"image": "https://x.example/a.png"})

    def test_every_vmodel_catalog_model_has_version_and_fields(self):
        for spec in mc.CATALOG:
            key = spec.key
            if spec.provider == "vmodel" and spec.model in vmodel_client.INPUT_FIELDS:
                self.assertIn(spec.model, vmodel_client.VERSIONS, key)


if __name__ == "__main__":
    unittest.main()
