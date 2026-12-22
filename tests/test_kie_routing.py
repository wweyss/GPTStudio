"""Kie.ai: Suno payload, SSRF guard, routing order, fallback without double work, hard polling deadline. No real HTTP."""
import asyncio
import os
import unittest
from unittest.mock import patch

import kie_client
import music_provider as mp
import provider_routing as pr
from ai_provider import AIError, TransientError, UnknownOutcome, public_https_url


class SsrfTests(unittest.TestCase):
    def test_public_https_url(self):
        for bad in ("http://tempfile.aiquickdraw.com/a.mp3", "https://127.0.0.1/a", "https://10.0.0.5/a", "https://[::1]/a", "https://localhost/a",
                    "https://user:pw@kie.ai/a", "https://kie.ai:8443/a", "https://intranet/a", "https://db.internal/a", "file:///etc/passwd", "", None, 5):
            self.assertFalse(public_https_url(bad), bad)
        self.assertTrue(public_https_url("https://v3.fal.media/files/a.png"))

    def test_kie_host_allowlist(self):
        self.assertTrue(kie_client.safe_media_url("https://tempfile.aiquickdraw.com/a.mp3"))
        self.assertTrue(kie_client.safe_media_url("https://cdn1.suno.ai/a.mp3"))
        for bad in ("https://evil.example/a.mp3", "https://kie.ai.evil.example/a", "https://notkie.ai/a", "https://169.254.169.254/latest"):
            self.assertFalse(kie_client.safe_media_url(bad), bad)
        with patch.dict(os.environ, {"KIE_MEDIA_HOSTS": "files.example.org"}):
            self.assertTrue(kie_client.safe_media_url("https://a.files.example.org/x"))

    def test_download_refuses_foreign_host_before_any_request(self):
        class Boom:
            def get(self, *a, **k):
                raise AssertionError("must not be called")
        with self.assertRaises(AIError):
            asyncio.run(kie_client.download(Boom(), "https://evil.example/a.mp3", "трек"))


class SunoPayloadTests(unittest.TestCase):
    def test_modes(self):
        with patch.dict(os.environ, {}, clear=True):
            custom = mp.suno_body("pop, female vocal", "строка 1\nстрока 2")
            self.assertEqual((custom["customMode"], custom["instrumental"], custom["style"], custom["prompt"]), (True, False, "pop, female vocal", "строка 1\nстрока 2"))
            self.assertTrue(custom["title"] and custom["callBackUrl"].startswith("https://"))
            auto = mp.suno_body("song about the sea", "")
            self.assertEqual((auto["customMode"], auto["instrumental"], auto["prompt"]), (False, False, "song about the sea"))
            self.assertNotIn("style", auto)
            inst = mp.suno_body("lo-fi instrumental beat", "")
            self.assertEqual((inst["customMode"], inst["instrumental"]), (True, True))
            self.assertEqual(len(mp.suno_body("x" * 900, "")["prompt"]), 500)
            self.assertEqual(auto["model"], "V5")
        with patch.dict(os.environ, {"SUNO_MODEL": "V4_5"}):
            self.assertEqual(mp.suno_body("a", "")["model"], "V4_5")

    def test_enabled_with_either_key_and_base_url(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertFalse(mp.suno_enabled())
            self.assertEqual(kie_client.base_url(), "https://api.kie.ai")
        for name in ("KIE_API_KEY", "SUNO_API_KEY"):
            with patch.dict(os.environ, {name: "k"}, clear=True):
                self.assertTrue(mp.suno_enabled())
        with patch.dict(os.environ, {"KIE_BASE_URL": "http://insecure.example"}, clear=True):
            self.assertEqual(kie_client.base_url(), "https://api.kie.ai")  # plain http is never accepted


class RoutingTests(unittest.TestCase):
    def setUp(self):
        pr._down.clear()

    def test_order_by_verified_cost_then_default(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(pr.order("k", ["openrouter", "kie"], "openrouter"), ["openrouter", "kie"])
        with patch.dict(os.environ, {"PROVIDER_COSTS_JSON": '{"k": {"kie": 0.04, "openrouter": 0.06}}'}):
            self.assertEqual(pr.order("k", ["openrouter", "kie"], "openrouter"), ["kie", "openrouter"])
        with patch.dict(os.environ, {"PROVIDER_COSTS_JSON": "not json"}):
            self.assertEqual(pr.order("k", ["fal", "kie"], "fal"), ["fal", "kie"])

    def test_transient_failure_falls_back_once_and_cools_down(self):
        calls = []

        async def first():
            calls.append("kie")
            raise TransientError("429")

        async def second():
            calls.append("native")
            return "ok"
        res, who = asyncio.run(pr.run_chain("k", {"kie": first, "native": second}, "kie"))
        self.assertEqual((res, who, calls), ("ok", "native", ["kie", "native"]))  # each provider tried at most once
        self.assertTrue(pr.is_down("kie"))
        calls.clear()
        asyncio.run(pr.run_chain("k", {"kie": first, "native": second}, "kie"))
        self.assertEqual(calls, ["native"])  # the overloaded provider is skipped while cooling down

    def test_unknown_outcome_is_never_re_sent_elsewhere(self):
        calls = []

        async def first():
            calls.append("a")
            raise UnknownOutcome("maybe running")

        async def second():
            calls.append("b")
            return "x"
        with self.assertRaises(UnknownOutcome):
            asyncio.run(pr.run_chain("k", {"a": first, "b": second}, "a"))
        self.assertEqual(calls, ["a"])

    def test_all_fail_raises_last_error(self):
        async def bad():
            raise AIError("no")
        with self.assertRaises(AIError):
            asyncio.run(pr.run_chain("k", {"a": bad, "b": bad}, "a"))

    def test_media_route_needs_key_and_explicit_mapping(self):
        with patch.dict(os.environ, {"KIE_MEDIA_MODELS": '{"banana3": "google/nano-banana"}'}, clear=True):
            self.assertIsNone(kie_client.media_route("banana3"))  # no key -> off
        with patch.dict(os.environ, {"KIE_API_KEY": "k", "KIE_MEDIA_MODELS": '{"banana3": "google/nano-banana", "x": "bad id!"}'}, clear=True):
            self.assertEqual(kie_client.media_route("banana3"), "google/nano-banana")
            self.assertIsNone(kie_client.media_route("x"))
            self.assertIsNone(kie_client.media_route("veo31"))


class MusicFallbackTests(unittest.TestCase):
    def setUp(self):
        pr._down.clear()
        self.env = patch.dict(os.environ, {"KIE_API_KEY": "k", "FAL_KEY": "f"}, clear=True)
        self.env.start()

    def tearDown(self):
        self.env.stop()

    def run_music(self, suno, minimax, ace=None, **kw):
        calls = []

        async def wrap(name, fn, *a, **k):
            calls.append((name, sorted(k)))
            return await fn()
        with patch.object(mp, "_generate_suno", lambda *a, **k: wrap("suno", suno, *a, **k)), \
                patch.object(mp, "_generate_minimax", lambda *a, **k: wrap("minimax", minimax, *a, **k)), \
                patch.object(mp, "_generate_ace", lambda *a, **k: wrap("ace", ace or minimax, *a, **k)):
            try:
                return asyncio.run(mp.generate_music("pop", "", "suno", **kw)), calls
            except AIError as exc:
                return exc, calls

    def test_failed_model_never_hands_the_job_to_another_one(self):
        async def failing():
            raise AIError("x")

        async def ok():
            return mp.MusicResult(b"mp3")
        for error in (AIError("x"), TransientError("429")):
            async def suno(error=error):
                raise error
            res, calls = self.run_music(suno, ok, ok, on_request=lambda r: None, resume="oldtask123")
            self.assertIsInstance(res, type(error))
            self.assertEqual([c[0] for c in calls], ["suno"])   # no MiniMax, no ACE-Step: the job fails (the caller refunds in full)
        self.assertEqual(mp.FALLBACKS, {})

    def test_without_fal_key_suno_failure_is_returned(self):
        async def suno():
            raise TransientError("429")
        with patch.dict(os.environ, {"KIE_API_KEY": "k"}, clear=True):
            res, calls = self.run_music(suno, suno)
        self.assertIsInstance(res, TransientError)
        self.assertEqual([c[0] for c in calls], ["suno"])


class PollingDeadlineTests(unittest.TestCase):
    def setUp(self):   # these tests pin the legacy /api/v1/generate record shape
        patcher = patch.dict(os.environ, {"SUNO_API": "legacy"})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_suno_poll_deadline_is_an_unknown_outcome_not_a_blind_refund(self):
        async def pending(*a, **k):
            return {"status": "PENDING"}
        with patch.object(kie_client, "_json_request", pending):
            with self.assertRaises(UnknownOutcome):   # the accepted Suno task may still finish and be charged: reconciliation, no refund
                asyncio.run(mp._suno_poll(None, "task1234", 0.0, interval=0))

    def test_suno_poll_outage_is_an_unknown_outcome(self):
        async def down(*a, **k):
            raise TransientError("502")
        with patch.object(kie_client, "_json_request", down), self.assertRaises(UnknownOutcome):
            asyncio.run(mp._suno_poll(None, "task1234", 5, interval=0))

    def test_suno_poll_failed_status_and_success(self):
        async def failed(*a, **k):
            return {"status": "GENERATE_AUDIO_FAILED"}
        with patch.object(kie_client, "_json_request", failed), self.assertRaises(AIError):
            asyncio.run(mp._suno_poll(None, "task1234", 5, interval=0))

        async def ok(*a, **k):
            return {"status": "SUCCESS", "response": {"sunoData": [{"audioUrl": "https://musicfile.kie.ai/a.mp3", "imageUrl": "https://musicfile.kie.ai/a.jpg"}]}}
        with patch.object(kie_client, "_json_request", ok):
            track = asyncio.run(mp._suno_poll(None, "task1234", 5, interval=0))
        self.assertEqual(track["audioUrl"], "https://musicfile.kie.ai/a.mp3")

    def test_media_task_deadline_is_an_unknown_outcome_and_fail_is_a_refundable_error(self):
        async def pending(*a, **k):
            return {"state": "generating"}
        with patch.object(kie_client, "_json_request", pending), self.assertRaises(UnknownOutcome):
            asyncio.run(kie_client.wait_task(None, "task1234", deadline=0, interval=0))

        async def failed(*a, **k):
            return {"state": "fail"}
        with patch.object(kie_client, "_json_request", failed), self.assertRaises(AIError) as cm:
            asyncio.run(kie_client.wait_task(None, "task1234", 5, 0))
        self.assertNotIsInstance(cm.exception, UnknownOutcome)   # Kie says the task failed: Reserve is refunded by the caller

        async def done(*a, **k):
            return {"state": "success", "resultJson": '{"resultUrls": ["https://tempfile.aiquickdraw.com/a.png"]}'}
        with patch.object(kie_client, "_json_request", done):
            self.assertEqual(asyncio.run(kie_client.wait_task(None, "task1234", 5, 0)), ["https://tempfile.aiquickdraw.com/a.png"])

    def test_media_polling_outage_is_an_unknown_outcome(self):
        calls = []

        async def down(*a, **k):
            calls.append(1)
            raise TransientError("Kie code 500")
        with patch.object(kie_client, "_json_request", down), self.assertRaises(UnknownOutcome):
            asyncio.run(kie_client.wait_task(None, "task1234", 900, 0))
        self.assertEqual(len(calls), 10)

    def test_server_error_code_inside_http_200(self):
        class Reply:
            status = 200

            def __init__(self, code):
                self.code = code

            async def json(self):
                return {"code": self.code, "msg": "x", "data": None}

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

        class Sess:
            def __init__(self, code):
                self.code = code

            def request(self, *a, **k):
                return Reply(self.code)
        with patch.dict(os.environ, {"KIE_API_KEY": "k"}, clear=True):
            for code in (500, 502, 503, 504):
                with self.assertRaises(UnknownOutcome, msg=code):    # a POST that may have created a paid task: never re-sent, never refunded blindly
                    asyncio.run(kie_client._json_request(Sess(code), "POST", "/api/v1/jobs/createTask", json={}))
                with self.assertRaises(TransientError, msg=code) as cm:   # a poll: retried
                    asyncio.run(kie_client._json_request(Sess(code), "GET", "/api/v1/jobs/recordInfo"))
                self.assertNotIsInstance(cm.exception, UnknownOutcome)
            for code in (429, 455):
                with self.assertRaises(TransientError):
                    asyncio.run(kie_client._json_request(Sess(code), "POST", "/api/v1/jobs/createTask", json={}))
            with self.assertRaises(AIError) as cm:   # a plain rejection (bad input / balance) stays a refundable error
                asyncio.run(kie_client._json_request(Sess(422), "POST", "/api/v1/jobs/createTask", json={}))
            self.assertNotIsInstance(cm.exception, (UnknownOutcome, TransientError))

    def test_rejection_is_logged_with_code_and_message_but_users_get_a_generic_text(self):
        class Reply:
            status = 200

            def __init__(self, code, msg):
                self.code, self.msg = code, msg

            async def json(self):
                return {"code": self.code, "msg": self.msg, "data": None}

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

        class Sess:
            def __init__(self, code, msg):
                self.code, self.msg = code, msg

            def request(self, *a, **k):
                return Reply(self.code, self.msg)
        with patch.dict(os.environ, {"KIE_API_KEY": "sekret-key"}, clear=True):
            with self.assertLogs("kie_client", "WARNING") as logs, self.assertRaises(AIError) as cm:
                asyncio.run(kie_client._json_request(Sess(422, "model sekret-key not supported " + "x" * 400), "POST", "/api/v1/generate", json={}))
            text = "\n".join(logs.output)
            self.assertIn("code=422", text)
            self.assertNotIn("sekret-key", text)
            self.assertLess(len(text), 600)
            self.assertEqual(str(cm.exception), "Сервис отклонил запрос.")
            kie_client._credits.update(at=0.0, logged=0.0)
            with self.assertLogs("kie_client", "ERROR") as logs, self.assertRaises(AIError) as cm:
                asyncio.run(kie_client._json_request(Sess(402, "Credits insufficient"), "POST", "/api/v1/generate", json={}))
            self.assertTrue(any("credits exhausted" in line for line in logs.output))
            self.assertGreater(kie_client.credits_exhausted_at(), 0)
            for hidden in ("Kie", "kie", "402", "credits"):
                self.assertNotIn(hidden, str(cm.exception))
            with self.assertLogs("kie_client", "WARNING") as logs, self.assertRaises(AIError):   # second 402 inside the window: no second ALERT line
                asyncio.run(kie_client._json_request(Sess(402, "Credits insufficient"), "POST", "/api/v1/generate", json={}))
            self.assertFalse(any("credits exhausted" in line for line in logs.output))

    def test_run_media_persists_the_task_id_and_resumes_without_creating_a_second_task(self):
        env = {"KIE_API_KEY": "k", "KIE_MEDIA_MODELS": '{"kling_5": "kling/v2"}'}
        created, saved = [], []

        async def create(sess, model_id, payload):
            created.append(model_id)
            return "task-new-1"

        async def wait(sess, task, deadline, interval, slot_key=None):
            self.assertEqual(slot_key, "kling_5")     # observed prices are recorded per slot
            raise UnknownOutcome("still running")

        async def on_request(task):
            saved.append(task)

        class Sess:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False
        with patch.dict(os.environ, env, clear=True), patch.object(kie_client, "create_task", create), patch.object(kie_client, "wait_task", wait), \
                patch.object(kie_client, "session", lambda total: Sess()):
            with self.assertRaises(UnknownOutcome):
                asyncio.run(kie_client.run_media("kling_5", {"prompt": "x"}, "видео", on_request=on_request))
            self.assertEqual((created, saved), (["kling/v2"], ["task-new-1"]))
            with self.assertRaises(UnknownOutcome):
                asyncio.run(kie_client.run_media("kling_5", {"prompt": "x"}, "видео", resume="task-new-1"))
            self.assertEqual(created, ["kling/v2"])     # resumed: no second paid task

    def test_wait_task_records_the_observed_price_under_the_slot_key(self):
        async def done(*a, **k):
            return {"state": "success", "resultJson": '{"resultUrls": ["https://tempfile.aiquickdraw.com/a.mp4"]}', "creditsConsumed": 50}
        import provider_prices
        with patch.object(kie_client, "_json_request", done):
            asyncio.run(kie_client.wait_task(None, "task1234", 5, 0, slot_key="kling_10"))
        self.assertEqual(provider_prices._memory["observed"].pop("kling_10"), "0.250")
        self.assertNotIn("kling_5", provider_prices._memory["observed"])


class WebBackendRoutingTests(unittest.TestCase):
    """Fallback inside WebBackend: the provider chain is one backend call, so the job is reserved / captured once."""
    def setUp(self):
        pr._down.clear()

    def test_image_kie_failure_uses_native_once_and_refs_skip_kie(self):
        import main
        backend = main.WebBackend()
        native_calls, kie_calls = [], []

        async def native(model, prompt, ratio, refs=None):
            native_calls.append(refs)
            return "native-image"

        async def kie(slot, payload, label, **kw):
            kie_calls.append(slot)
            raise TransientError("429")
        env = {"KIE_API_KEY": "k", "KIE_MEDIA_MODELS": '{"banana3": "google/nano-banana"}', "PROVIDER_COSTS_JSON": '{"image:banana3": {"kie": 0.01, "openrouter": 0.09}}'}
        model = main.mc.ALL["banana3"].model
        with patch.dict(os.environ, env), patch.object(backend, "_image_native", native), patch.object(main.kie_client, "run_media", kie):
            self.assertEqual(asyncio.run(backend.image(model, "cat", "1:1")), "native-image")
            self.assertEqual((kie_calls, len(native_calls)), (["banana3"], 1))  # Kie was cheaper -> first; one native fallback
            asyncio.run(backend.image(model, "cat", "1:1", refs=[b"x"]))
            self.assertEqual(kie_calls, ["banana3"])  # references stay with the native provider
        with patch.dict(os.environ, {}, clear=True), patch.object(backend, "_image_native", native), patch.object(main.kie_client, "run_media", kie):
            asyncio.run(backend.image(model, "cat", "1:1"))
            self.assertEqual(kie_calls, ["banana3"])  # no Kie key: never routed

    def test_video_slot_follows_duration_and_kie_task_is_saved_with_a_prefix_and_resumed(self):
        import main
        backend = main.WebBackend()
        model = main.mc.ALL["kling_10"].model
        self.assertEqual((backend._slot(model, 5), backend._slot(model, 10)), ("kling_5", "kling_10"))   # variants never collapse into one slot
        seen, native_calls, saved = [], [], []

        async def kie(slot, payload, label, **kw):
            seen.append((slot, kw.get("resume")))
            if kw.get("on_request"):
                await kw["on_request"]("kietask1234")
            return b"mp4"

        async def native(*a, **k):
            native_calls.append(k.get("resume"))
            return "native-video"

        async def remember(task):
            saved.append(task)
        env = {"KIE_API_KEY": "k", "KIE_MEDIA_MODELS": '{"kling_5": "kling/v2", "kling_10": "kling/v2"}',
               "PROVIDER_COSTS_JSON": '{"video:kling_10": {"kie": 0.01, "fal": 0.9}}'}   # Kie is the cheaper first choice
        with patch.dict(os.environ, env, clear=True), patch.object(main.kie_client, "run_media", kie), patch.object(main, "video_for", native):
            pr._down.clear()
            asyncio.run(backend.video(model, "p", 10, "", on_request=remember))
            self.assertEqual((seen[0][0], saved), ("kling_10", ["kie:kietask1234"]))   # persisted with the prefix: a restart polls the SAME Kie task
            seen.clear()
            native_calls.clear()
            asyncio.run(backend.video(model, "p", 10, "", on_request=remember, resume="kie:kietask1234"))
            self.assertEqual((seen, native_calls), ([("kling_10", "kietask1234")], []))   # resumed on Kie only; the native provider never sees it


if __name__ == "__main__":
    unittest.main()


class SunoUnifiedApiTests(unittest.TestCase):
    """Kie unified Market API (docs.kie.ai/suno-api): createTask `ai-music-api/*` + recordInfo state / response.data[]."""

    def test_inputs_follow_the_documented_snake_case_schema(self):
        with patch.dict(os.environ, {}, clear=True):
            custom = mp.suno_v2_input("pop, female vocal", "строка 1\nстрока 2")
            self.assertEqual((custom["model"], custom["custom_mode"], custom["instrumental"], custom["lyrics"], custom["style"]),
                             ("V6", True, False, "строка 1\nстрока 2", "pop, female vocal"))
            self.assertLessEqual(len(custom["title"]), 80)
            auto = mp.suno_v2_input("x" * 900, "")
            self.assertEqual((auto["custom_mode"], auto["instrumental"], len(auto["prompt"])), (False, False, 500))
            inst = mp.suno_v2_input("lo-fi instrumental beat", "")
            self.assertEqual((inst["custom_mode"], inst["instrumental"], bool(inst["title"]), "prompt" in inst), (True, True, True, False))
            cover = mp.suno_v2_cover_input("поп", "", "https://gptstudioai.ru/x")
            self.assertEqual((cover["upload_url"], cover["instrumental"], "custom_mode" in cover, "callBackUrl" in cover), ("https://gptstudioai.ru/x", False, False, False))
            with self.assertRaises(AIError):
                mp.suno_v2_cover_input("поп", "", "http://insecure/x")

    def test_discontinued_v5_from_an_old_env_is_replaced_and_legacy_is_opt_in(self):
        with patch.dict(os.environ, {"SUNO_MODEL": "V5"}, clear=True):
            self.assertEqual(mp.suno_v2_model(), "V6")
            self.assertTrue(mp.suno_v2())
        with patch.dict(os.environ, {"SUNO_MODEL": "V6_1", "SUNO_API": "legacy"}, clear=True):
            self.assertEqual(mp.suno_v2_model(), "V6_1")
            self.assertFalse(mp.suno_v2())

    def test_poll_reads_state_and_response_data(self):
        seen = []

        async def ok(sess, method, path, **kw):
            seen.append(path)
            return {"state": "success", "creditsConsumed": 12, "response": {"data": [
                {"audio_url": "https://musicfile.kie.ai/a.mp3", "image_url": "https://musicfile.kie.ai/a.jpg", "title": "T"},
                {"audio_url": "https://musicfile.kie.ai/b.mp3"}]}}
        out = []
        with patch.dict(os.environ, {}, clear=True), patch.object(kie_client, "_json_request", ok):
            first = asyncio.run(mp._suno_poll(None, "task1234", 5, interval=0, tracks_out=out))
        self.assertTrue(seen[0].startswith("/api/v1/jobs/recordInfo?taskId="))
        self.assertEqual((first["audio_url"], len(out)), ("https://musicfile.kie.ai/a.mp3", 2))

    def test_poll_fail_is_refundable_and_pending_deadline_is_unknown(self):
        async def fail(*a, **k):
            return {"state": "fail", "failMsg": "x"}
        async def pending(*a, **k):
            return {"state": "generating"}
        with patch.dict(os.environ, {}, clear=True):
            with patch.object(kie_client, "_json_request", fail), self.assertRaises(AIError):
                asyncio.run(mp._suno_poll(None, "task1234", 5, interval=0))
            with patch.object(kie_client, "_json_request", pending), self.assertRaises(UnknownOutcome):
                asyncio.run(mp._suno_poll(None, "task1234", 0.0, interval=0))

    def test_submit_goes_through_create_task(self):
        calls = []

        async def create(sess, model_id, payload):
            calls.append((model_id, payload))
            return "task1234"
        with patch.object(kie_client, "create_task", create):
            task = asyncio.run(mp._suno_submit(None, {"model": "V6"}, mp.SUNO_V2_GENERATE))
        self.assertEqual((task, calls), ("task1234", [("ai-music-api/generate", {"model": "V6"})]))
