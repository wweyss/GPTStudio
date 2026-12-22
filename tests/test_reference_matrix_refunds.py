"""Audited reference matrix (max photos / portraits), server-side limit, guaranteed refunds when a provider refuses a request
and the prices of the 2026-12-15 models. In-memory DB + mocked providers; no network."""
import inspect
import unittest
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

import database
import models_catalog as mc
import web_jobs
from ai_provider import AIError
from pricing import fixed_price, text_price
from test_sprint6_jobs import REAL_PNG, Backend, JobCase


class ReferenceMatrixTests(unittest.TestCase):
    def test_every_photo_and_video_model_has_audited_limits(self):
        matrix = mc.ref_matrix()
        for spec in mc.CATALOG:
            if spec.kind in ("image", "video", "edit"):
                self.assertIn(spec.key, matrix)
        for key, (limit, portrait) in matrix.items():
            spec = mc.ALL[key]
            self.assertTrue(0 <= limit <= mc.MAX_IMAGE_COUNT, key)
            self.assertIsInstance(portrait, bool)
            if spec.kind == "image":
                self.assertEqual(limit > 0, spec.ref_image, key)   # a model takes photos exactly when it is sold with references
            if spec.kind == "video":
                self.assertEqual(limit, 0 if spec.provider == "kie" else 1, key)   # one start frame; Kie-only video is text-to-video
            if spec.kind == "edit":
                self.assertEqual(limit, mc.MAX_EDIT_IMAGES, key)

    def test_known_provider_restrictions(self):
        for key in ("veo", "veo31_fast", "veo31"):
            self.assertFalse(mc.ALL[key].supports_portrait_refs, key)   # Google Veo refuses start frames with people
        for key in ("kling_5", "seedance_flash", "wan3", "runway45", "banana_pro", "seedream", "gpt_image26", "edit_speed", "edit_quality"):
            self.assertTrue(mc.ALL[key].supports_portrait_refs, key)
        self.assertEqual(mc.ref_limit(mc.ALL["flux_dev"]), 1)       # FLUX.1 Dev image-to-image takes ONE source image
        for key in ("flux", "gemini_image"):
            self.assertEqual(mc.ref_limit(mc.ALL[key]), 0, key)
        self.assertGreaterEqual(mc.ref_limit(mc.ALL["seedream55"]), 3)   # fal.ai edit endpoint: up to 10 inputs, the product sends 4
        self.assertGreaterEqual(mc.ref_limit(mc.ALL["seedream"]), 3)
        self.assertTrue(mc.ALL["seedream55"].supports_portrait_refs)

    def test_suggested_alternative_really_fits(self):
        for spec in mc.CATALOG:
            if spec.kind not in ("image", "video", "edit"):
                continue
            for refs in range(1, mc.MAX_IMAGE_COUNT + 1):
                alt = mc.suggest_alternative(spec, refs)
                if alt is None:
                    continue
                other = mc.ALL[alt]
                self.assertNotEqual(alt, spec.key)
                self.assertEqual(other.kind, spec.kind)
                self.assertGreaterEqual(mc.ref_limit(other), refs)
                self.assertTrue(other.supports_portrait_refs)
        self.assertEqual(mc.suggest_alternative(mc.ALL["veo31_fast"]), "seedance_flash")
        self.assertEqual(mc.suggest_alternative(mc.ALL["flux"]), "banana_pro")
        self.assertEqual(mc.suggest_alternative(mc.ALL["flux_dev"], 3), "banana_pro")
        self.assertIsNone(mc.suggest_alternative(mc.ALL["flux"], 5))
        self.assertEqual(mc.suggest_alternative(mc.ALL["veo"], 1, available={"wan"}), "wan")   # only a sellable model is suggested
        self.assertIsNone(mc.suggest_alternative(mc.ALL["veo"], 1, available=set()))
        for kind, keys in mc.ALT_PREFERENCE.items():
            self.assertTrue(all(k in mc.ALL and mc.ALL[k].kind == kind for k in keys), kind)

    def test_storefront_fields(self):
        self.assertEqual(mc.ref_caps(mc.ALL["veo31"]), {"maxrefs": 1, "portrait": False, "audio": True})
        self.assertEqual(mc.ref_caps(mc.ALL["banana_pro"]), {"maxrefs": 4, "portrait": True})
        self.assertEqual(mc.ref_caps(mc.ALL["primary"]), {})


class ReferenceLimitFlowTests(JobCase):
    async def test_more_photos_than_the_model_takes_is_refused_before_anything_is_billed(self):
        fd = self.form(model="flux_dev")
        fd.add_field("images[]", REAL_PNG, filename="a.png", content_type="image/png")
        fd.add_field("images[]", REAL_PNG, filename="b.png", content_type="image/png")
        r = await self.post(fd)
        self.assertEqual(r.status, 400)
        self.assertIn("не больше 1 фото", (await r.json())["error"])
        self.assertEqual((self.db.wallet["paid"], self.db.ledger, self.backend.calls), (100, [], 0))


class RecordingBackend(Backend):
    async def video(self, *a, **kw):
        self.video_args, self.video_kw = a, kw
        return await self._out()


class VideoWithSoundTests(JobCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.backend = self.jobs.backend = RecordingBackend()

    async def test_veo_asks_the_provider_for_the_audio_it_was_priced_with(self):
        gid = (await (await self.post(self.form(model="veo31_fast"))).json())["generation_id"]
        await self.settle()
        self.assertEqual(self.db.by_id[gid]["status"], "succeeded")
        self.assertTrue(self.backend.video_kw["audio"])
        self.assertEqual(self.backend.video_args[3:], ("720p",))
        await self.post(self.form(model="runway45"))
        await self.settle()
        self.assertNotIn("audio", self.backend.video_kw)   # silent models are called exactly as before


class GuaranteedRefundTests(JobCase):
    SAFETY = ("content_policy_violation", "Content flagged by safety system", "finish_reason=content_filter", "moderation_blocked")

    def refusal(self, raw):
        error = AIError("GPTStudio не смог выполнить запрос.")
        error.raw = raw
        return error

    async def test_every_provider_refusal_returns_the_whole_reservation_with_the_safety_notice(self):
        forms = {"image": lambda: self.form(model="flux"),
                 "video": lambda: self.form(model="veo31_fast"),
                 "edit": lambda: self.form(action="photo_edit", model=None, edit_tier="quality", edit_preset="face", prompt="сделай улыбку")}
        backend = RecordingBackend()
        self.backend = self.jobs.backend = backend
        for mode, make in forms.items():
            for raw in self.SAFETY:
                self.db.wallet["paid"] = 100
                backend.error = self.refusal(raw)
                fd = make()
                if mode == "edit":
                    fd.add_field("images[]", REAL_PNG, filename="a.png", content_type="image/png")
                gid = (await (await self.post(fd)).json())["generation_id"]
                await self.settle()
                row = self.db.by_id[gid]
                self.assertEqual((row["status"], row["refunded"], self.db.wallet["paid"]), ("failed", True, 100), (mode, raw))
                self.assertEqual(web_jobs.split_error(row["error"])[0], web_jobs.ERROR_SAFETY, (mode, raw))
                self.assertIn(raw, web_jobs.split_error(row["error"])[1])

    async def test_an_unexpected_exception_also_refunds(self):
        self.backend.error = RuntimeError("provider returned garbage")
        gid = (await (await self.post(self.form())).json())["generation_id"]
        await self.settle()
        self.assertEqual((self.db.by_id[gid]["status"], self.db.wallet["paid"]), ("failed", 100))

    async def test_a_database_hiccup_during_the_refund_is_retried(self):
        original = self.db.finalize_job_failure
        calls = []

        async def flaky(job, error, label):
            calls.append(1)
            if len(calls) < 3:
                raise ConnectionError("db down")
            return await original(job, error, label)
        self.db.finalize_job_failure = flaky
        self.backend.error = self.refusal("nsfw")
        with patch.object(web_jobs, "REFUND_RETRY_DELAY", 0):
            gid = (await (await self.post(self.form())).json())["generation_id"]
            await self.settle()
        self.assertEqual((len(calls), self.db.by_id[gid]["status"], self.db.wallet["paid"]), (3, "failed", 100))

    async def test_a_refund_that_cannot_commit_is_left_to_reconciliation_not_forgotten(self):
        async def broken(job, error, label):
            raise ConnectionError("db down")
        self.db.finalize_job_failure = broken
        self.backend.error = self.refusal("nsfw")
        with patch.object(web_jobs, "REFUND_RETRY_DELAY", 0):
            gid = (await (await self.post(self.form())).json())["generation_id"]
            await self.settle()
        self.assertEqual(self.db.by_id[gid]["status"], "reconciliation")   # the reconciler refunds it (RECONCILE_MAX_AGE); the job is not lost

    def test_the_real_refund_writes_the_ledger_row_in_the_same_transaction(self):
        source = inspect.getsource(database.Database.finalize_job_failure)
        self.assertIn("_refund(conn", source)
        self.assertIn("status='failed', refunded=TRUE", source)
        self.assertIn("INSERT INTO ledger", inspect.getsource(database.Database._refund))


class NewModelPriceTests(unittest.IsolatedAsyncioTestCase):
    CBR = Decimal(90)
    # SKUs copied from the live GET /api/v1/videos/models of 2026-12-15 (USD per second)
    MEDIA = {
        "google/veo-3.1-fast": {"kind": "video", "usd5": None, "ok5": False, "durs": [4, 6, 8], "res": ["720p", "1080p", "4K"],
                                "skus": {"duration_seconds_with_audio": "0.12", "duration_seconds_with_audio_4k": "0.30", "duration_seconds_without_audio": "0.10",
                                         "duration_seconds_with_audio_720p": "0.10", "duration_seconds_without_audio_4k": "0.25", "duration_seconds_without_audio_720p": "0.08"}},
        "google/veo-3.1": {"kind": "video", "usd5": None, "ok5": False, "durs": [4, 6, 8], "res": ["720p", "1080p", "4K"],
                           "skus": {"duration_seconds_with_audio": "0.40", "duration_seconds_with_audio_4k": "0.60",
                                    "duration_seconds_without_audio": "0.20", "duration_seconds_without_audio_4k": "0.40"}},
        "runway/gen-4.5": {"kind": "video", "usd5": "0.6", "ok5": True, "durs": list(range(2, 11)), "res": ["720p"], "skus": {"cents_per_second_output": "12"}},
        "openai/gpt-image-2.6-flare": {"kind": "image"},
    }

    async def test_veo_is_priced_with_audio_from_the_live_per_second_sku(self):
        fast = await mc.quote(mc.ALL["veo31_fast"], {}, self.CBR, self.MEDIA)
        full = await mc.quote(mc.ALL["veo31"], {}, self.CBR, self.MEDIA)
        self.assertTrue(fast.available and full.available)
        self.assertEqual(fast.api_usd, Decimal("0.40"))     # $0.10 x 4 s at 720p WITH audio (not the cheaper silent $0.08)
        self.assertEqual(full.api_usd, Decimal("1.60"))     # $0.40 x 4 s with audio
        self.assertEqual((fast.credits, full.credits), (fixed_price(Decimal("0.40"), self.CBR, "video"), fixed_price(Decimal("1.60"), self.CBR, "video")))
        self.assertGreater(full.credits, fast.credits)

    async def test_runway_and_gpt_image_prices(self):
        runway = await mc.quote(mc.ALL["runway45"], {}, self.CBR, self.MEDIA)
        self.assertEqual((runway.api_usd, runway.available), (Decimal("0.60"), True))   # $0.12 x 5 s
        gpt = await mc.quote(mc.ALL["gpt_image26"], {}, self.CBR, self.MEDIA)
        self.assertEqual((gpt.api_usd, gpt.credits, gpt.available), (Decimal("0.034"), fixed_price(Decimal("0.034"), self.CBR, "image"), True))

    async def test_a_model_missing_from_the_live_lists_is_never_sold(self):
        for key in ("veo31_fast", "veo31", "runway45", "gpt_image26"):
            q = await mc.quote(mc.ALL[key], {}, self.CBR, {})
            self.assertFalse(q.available, key)

    async def test_perplexity_sonar_is_priced_with_the_search_surcharge(self):
        catalog = {"perplexity/sonar": {"prompt": "0.000001", "completion": "0.000001", "web_search": "0.005", "context": "128000"},
                   "perplexity/sonar-pro": {"prompt": "0.000003", "completion": "0.000015", "web_search": "0.005", "context": "200000"}}
        for key, extra in (("sonar_web", "0.012"), ("sonar_pro_web", "0.014")):
            spec = mc.ALL[key]
            q = await mc.quote(spec, catalog, self.CBR, {})
            self.assertTrue(q.available and q.live_rates, key)
            self.assertEqual(q.extra_usd, Decimal(extra))    # the conservative search tier, not the 0.005 list value
            self.assertGreaterEqual(q.credits, text_price(Decimal(extra), self.CBR, spec.category))
        self.assertTrue(mc.ALL["sonar_web"].web_search and mc.ALL["sonar_web"].web_only)
        self.assertIn("поиск в интернете", mc.ALL["sonar_web"].hint)
        gone = await mc.quote(mc.ALL["sonar_web"], {"deepseek/deepseek-chat": {"prompt": "0.1", "completion": "0.1"}}, self.CBR, {})
        self.assertFalse(gone.available)

    def test_catalog_entries_match_the_live_ids(self):
        ids = {"gpt_image26": "openai/gpt-image-2.6-flare", "veo31_fast": "google/veo-3.1-fast", "veo31": "google/veo-3.1",
               "runway45": "runway/gen-4.5", "sonar_web": "perplexity/sonar", "sonar_pro_web": "perplexity/sonar-pro"}
        for key, model in ids.items():
            self.assertEqual(mc.ALL[key].model, model)
            self.assertTrue(mc.ALL[key].web_only and (mc.ALL[key].kind != "video" or not mc.ALL[key].is_new))
        self.assertTrue(mc.ALL["veo31_fast"].audio and mc.ALL["veo31"].audio and not mc.ALL["runway45"].audio)


if __name__ == "__main__":
    unittest.main()
