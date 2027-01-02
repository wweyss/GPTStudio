"""Studio generations: durable job -> Reserve -> provider -> private save -> Capture / Refund -> optional Telegram copy.

The provider backend (main.py) is injected, so every step is testable with mocks and paid APIs are never called in tests.
State machine: queued -> running -> succeeded | failed(refunded) ; unknown outcome -> reconciliation (never refunded blindly,
never re-sent to the provider). A saved result whose capture failed is finalised again WITHOUT another provider call.
"""
import asyncio
import copy
import dataclasses
import datetime
import hashlib
import math
import inspect
import json
import logging
import os
import re
import shutil
import tempfile
import uuid
from decimal import Decimal

import video_stitch
from spool import Spooled

import anti_abuse as aa
import attachments
import chat_context as cc
import chat_roles
import cost_watch
import fal_client
import models_catalog as mc
import music_provider
import reel
from pricing import LENGTH_MIN, NET_RUB_PER_CREDIT, fixed_price, length_price
import moderation
import signed_input
from web_storage import ResultStorage
import vmodel_client
from ai_provider import PROVIDER_USED, AIError, TransientError, UnknownOutcome

log = logging.getLogger(__name__)
# PostgreSQL is the queue (generation_jobs.status='queued'); the asyncio queues are unbounded wake-up hints, so nothing can fail
# with QueueFull after the credits were reserved. Queue capacity is enforced inside create_job, in the reserving transaction.
def _fast_workers():
    try:
        return max(1, min(32, int(os.getenv("WEB_FAST_WORKERS", "10"))))
    except ValueError:
        return 10
FAST_WORKERS = _fast_workers()   # text / single photos: never wait behind video (WEB_FAST_WORKERS, 1..32, default 10)
HEAVY_WORKERS = 2         # video (also chained 20/30/60 s), music, photo batches: bounded RAM / disk / ffmpeg pressure
POLL_SECONDS = 5.0        # DB poll when no wake-up hint arrived (missed hint, restart)
RECONCILE_EVERY = 300.0
RUNNING_STALE_AGE = 6 * 3600   # a 'running' job untouched this long lost its worker (an exception escaped): moved to manual review, never refunded blindly
TRIAL_MAX_USD = Decimal("0.10")   # fallback ceiling of the free trial (it reserves nothing)
RECONCILE_MAX_AGE = 2 * 3600   # an unknown outcome unresolved for this long is settled (finished video parts) or refunded
MIN_SEGMENT_SECONDS = 1.0
MUSIC_TRIAL_MODEL = "suno"   # one free Suno generation (2 tracks, ~$0.06) per real identity, apart from the photo trial
TRIAL_MODEL = mc.NANO_BANANA_LITE   # the light image model of the free watermarked trial (Nano Banana Lite; its slot key is the historic "flux")
SAFE_ERROR = "Временный сбой на стороне нейросети — монетки автоматически возвращены на баланс"
ERROR_SAFETY = "Нейросеть отклонила запрос по правилам безопасности, так бывает и с безобидными. Попробуйте другое фото или текст, либо «Nano Banana 3» / «Качество» — монетки возвращены"
ERROR_CONTENT_CHECKER = "Запрос отклонён фильтром безопасности модели — попробуйте переформулировать промпт без упоминания брендов или защищённых имён"
_CHECKER_RE = re.compile(r"content[_ -]?checker", re.I)
ERROR_COPYRIGHT = "В референс-видео звучит музыка с авторскими правами. Переключите звук на «Без звука» и повторите — монеты возвращены."
_COPYRIGHT_RE = re.compile(r"copyright|авторск", re.I)
ERROR_REFERENCE = "Нейросеть не смогла обработать прикреплённое фото (попробуйте другой формат или размер) — монетки возвращены на баланс"
ERROR_EMPTY_IMAGE = "Нейросеть не вернула изображение — такое бывает на спорные описания. Измените запрос и попробуйте снова — монетки возвращены на баланс"
ERROR_PROVIDER_FUNDS = "Эта функция временно недоступна — монетки возвращены на баланс. Мы уже занимаемся этим, попробуйте позже"
ERROR_OVERLOAD = "Нейросеть перегружена и не успела ответить вовремя — монетки возвращены на баланс"
TEXT_REASONS = ("Недостаточно монеток для ответа", "Модель вернула пустой ответ", "Выбранная модель недоступна", "GPTStudio не смог выполнить запрос", "Ответ сервиса слишком большой")
RAW_SEP = "\n§ "   # jobs.error = "<user text>§ <raw provider reason>"; only the first part is ever shown to the user
_SAFETY_RE = re.compile(r"safety|nsfw|content[_ ]?policy|policy[_ ]violation|moderat|flagged|sensitive|prohibited|filter|completed with no output|безопасн|фильтр|модерац", re.I)
_REFERENCE_RE = re.compile(r"image[_ ]?(url|size|format|dimension)|unsupported|invalid image|file[_ ]?(size|format)|too large|aspect|reference|фото|формат|размер|изображени", re.I)
ERROR_REAL_PERSON = "Модель Seedance не принимает фото реальных людей. Выберите Kling 2.6 или Kling 4.0 — монеты возвращены."
_REAL_PERSON_RE = re.compile(r"may contain real person|real person", re.I)
_OVERLOAD_RE = re.compile(r"timeout|timed out|overload|rate limit|too many|\b(429|503|504)\b|перегруж|не отвечает|не успела|занят", re.I)


def classify_error(exc):
    """(user text in Russian, raw technical reason) for a failed generation. The raw text is for diagnostics / complaints only."""
    raw = " ".join(str(getattr(exc, "raw", "") or "").split())
    text = " ".join(str(exc).split())
    tech = (f"{type(exc).__name__}: {text}" + (f" | {raw}" if raw else ""))[:500]
    haystack = f"{text} {raw}"
    if isinstance(exc, (asyncio.TimeoutError, TimeoutError)) or isinstance(exc, TransientError):
        return ERROR_OVERLOAD, tech
    if getattr(exc, "empty", False):   # the provider answered 200 with no image: often a silent content refusal; never blame the user's photo ("изображение" would match the reference pattern)
        return ERROR_EMPTY_IMAGE, tech
    if vmodel_client.is_funds_error(exc):   # our VModel account is empty: nothing the user did; refunded, the admins are alerted by the backend
        return ERROR_PROVIDER_FUNDS, tech
    if _REAL_PERSON_RE.search(haystack):   # before the reference / safety patterns: those would only say «try another photo»
        return ERROR_REAL_PERSON, tech
    if _CHECKER_RE.search(haystack):
        return ERROR_CONTENT_CHECKER, tech
    if _COPYRIGHT_RE.search(haystack):
        return ERROR_COPYRIGHT, tech
    if _SAFETY_RE.search(haystack):
        return ERROR_SAFETY, tech
    if _OVERLOAD_RE.search(haystack):
        return ERROR_OVERLOAD, tech
    if _REFERENCE_RE.search(haystack):
        return ERROR_REFERENCE, tech
    if type(exc) is AIError and text.startswith(TEXT_REASONS):
        # the chat's own safe, user-facing reasons (see ai_provider / main.text) are shown as they are instead of the generic stub
        return text.rstrip(".") + ("" if "возвращен" in text else " — монетки возвращены на баланс"), tech
    return SAFE_ERROR, tech


def pack_error(user_text, raw=""):
    return user_text + (RAW_SEP + raw if raw else "")


def split_error(stored):
    user, _, raw = (stored or "").partition(RAW_SEP)
    return user, raw
# Hard ceilings per provider call (slightly above the provider's own timeouts).
# A timeout never refunds: the provider may still finish and bill, so the job goes to manual review (needs_review) with its reserve held.
LIVE_WAIT = 1800
JOB_TIMEOUTS = {"text": 330, "image": 600, "edit": 600, "video": LIVE_WAIT, "music": 600, "voice": 600}   # video keeps 30 min
NEEDS_REVIEW = "needs_review"
MAX_PROVIDER_CALLS = max(1, int(os.getenv("MAX_PROVIDER_CALLS", "6") or 6)) if os.getenv("MAX_PROVIDER_CALLS", "6").strip().isdigit() else 6
BATCH_TIMEOUT = 600   # a photo batch waits this long for its images; the finished ones are kept and charged, the rest are not
REFUND_RETRIES, REFUND_RETRY_DELAY = 3, 0.2  # a failed-job refund that hits a database error is retried before it falls back to reconciliation
STITCH_TIMEOUT = 300  # extra time for ffmpeg frame extraction / concatenation of a long video


def fingerprint(form, image_hashes=(), doc_hashes=(), ref_hashes=None):
    keys = ("action", "model", "prompt", "edit_tier", "edit_preset")
    body = {k: form.get(k) for k in keys}
    if form.get("_telegram_copy"):
        body["telegram_copy"] = True
    if form.get("lyrics"):
        body["lyrics"] = form["lyrics"]
    if form.get("ratio"):
        body["ratio"] = form["ratio"]
    if form.get("resolution"):
        body["resolution"] = form["resolution"]
    if form.get("voice"):
        body["voice"] = form["voice"]
    for extra in ("count", "duration", "continue", "length", "reasoning", "role", "audio", "keep_ref_audio", "trend", "draft", "narrations", "genre", "variants", "picks", "silent"):
        if form.get(extra) or (extra == "audio" and form.get(extra) is False):   # a muted request must not share a fingerprint with an unmuted one
            body[extra] = form[extra]
    body["images"] = list(image_hashes)
    if doc_hashes:
        body["docs"] = list(doc_hashes)
    if ref_hashes:
        body["refs"] = dict(ref_hashes)   # video reference media: role -> sha256
    return hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


StitchPending = video_stitch.StitchPending   # everything paid is stored, only ffmpeg failed: retried later without calling the AI


def _transparent_png(data) -> bool:
    """A real PNG with an alpha channel holding both removed and kept pixels."""
    try:
        from PIL import Image
        import io
        with Image.open(io.BytesIO(data)) as im:
            if im.format != "PNG" or im.mode not in ("RGBA", "LA"):
                return False
            low, high = im.getchannel("A").getextrema()
        return low < 16 and high > 239
    except Exception:
        return False


class WebJobs:
    def __init__(self, db, storage, backend, guard=None, telegram_delivery=None, alert=None):
        self.telegram_delivery = telegram_delivery
        self.alert = alert   # async (text): one short Telegram message to the admins (cost_watch: loss / unknown outcome); None = silent
        self.db, self.storage, self.backend, self.guard = db, storage, backend, guard
        self.queue = asyncio.Queue()        # wake-up hints for fast jobs (ids); unbounded on purpose
        self.heavy_queue = asyncio.Queue()  # hints for video / music / batches
        self.tasks = []
        self.live_texts = {}  # in-flight visible answer text (same lifetime and keys as live_explanations)
        self.live_explanations = {}  # In-flight only, keyed by owner and job. Other workers see final results.
        self._degrade_ids = set()  # jobs whose unfinished video must be delivered as the finished part
        self._api_slots = asyncio.Semaphore(MAX_PROVIDER_CALLS)  # real paid image calls in flight, across all jobs and workers

    # ------------------------------------------------------------------ lifecycle
    async def start(self):
        for row in await self.db.unfinished_jobs():
            await self.recover(row)
        self.tasks = [asyncio.create_task(self._worker()) for _ in range(FAST_WORKERS)]
        self.tasks += [asyncio.create_task(self._worker(heavy=True)) for _ in range(HEAVY_WORKERS)]
        self.tasks += [asyncio.create_task(self._sweeper()), asyncio.create_task(self._reconciler())]

    async def stop(self):
        """Graceful shutdown: workers are cancelled; a job caught mid-call stays 'running' in PostgreSQL and is recovered
        (resumed / reconciled, never lost, never re-sent) by the next start."""
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        self.tasks = []

    async def recover(self, job):
        """After a restart: queued jobs never reached the provider (safe to run); a stored result is only re-settled;
        a running job with a persisted provider request id or finished video segments is resumed (polling continues, nothing
        is paid twice); any other running job has an unknown provider outcome -> reconciliation (no resend, no blind refund)."""
        result = job.get("result") if isinstance(job.get("result"), dict) else None
        if job["status"] == "queued":
            self._enqueue(job)
        elif result and "final" in result:
            await self._settle(job, result)
        elif job["status"] in ("running", "reconciliation") and self._resumable(job):
            if await self.db.resume_job(job["id"]):
                job = {**job, "status": "queued"}
                self._enqueue(job)
        elif job["status"] == "running" and await self._has_subjobs(job):
            if await self.db.resume_job(job["id"]):  # finished images of a batch are kept; only the untouched ones run again
                self._enqueue({**job, "status": "queued"})
        elif job["status"] == "running":
            await self.db.mark_reconciliation(job["id"])

    RECHECK_MIN_AGE = 1800   # a still «running» job is touched only after this many seconds (a live worker is never raced)

    async def recheck(self, job_id):
        """Admin «Проверить и прикрепить результат». 'succeeded' (a stored result was settled / is already delivered) | 'queued' (the saved
        provider task is being polled again) | 'failed' | 'pending' | 'unknown' (no provider task id: nothing to poll) | 'missing'."""
        job = await self.db.job_by_id(job_id)
        if job is None:
            return "missing"
        if job["status"] in ("succeeded", "failed"):
            return job["status"]
        result = job.get("result") if isinstance(job.get("result"), dict) else None
        if result and "final" in result:
            return "succeeded" if await self._settle(job, result) else "pending"
        age = (datetime.datetime.now(datetime.timezone.utc) - job["created_at"]).total_seconds()
        if job["status"] == "queued" or (job["status"] == "running" and age < self.RECHECK_MIN_AGE):
            return "pending"
        if self._resumable(job) or await self._has_subjobs(job):
            if await self.db.resume_job(job["id"]):
                self._enqueue({**job, "status": "queued"})
                return "queued"
            return "pending"
        return "unknown"

    async def _has_subjobs(self, job):
        """A photo batch with stored subjob rows can be resumed: finished images are kept, nothing started is re-sent."""
        params = job.get("params") if isinstance(job.get("params"), dict) else {}
        reader = getattr(self.db, "subjobs", None)
        if reader is None or (params.get("count") or 1) < 2:
            return False
        try:
            return bool(await reader(job["id"]))
        except Exception:
            return False

    @staticmethod
    def _resumable(job):
        progress = job.get("progress") if isinstance(job.get("progress"), list) else []
        return bool(job.get("provider_task_id") or progress)

    async def _sweeper(self):
        while True:
            try:
                keep = await self.db.approved_trend_keys()   # published trends (and their «До» copies) are permanent; if this fails the sweep is skipped
                await asyncio.get_running_loop().run_in_executor(None, lambda: self.storage.sweep(keep=keep))
                await asyncio.get_running_loop().run_in_executor(None, fal_client.sweep_spool)
            except Exception:
                log.warning("storage sweep failed")
            try:  # reservations that no process owns any more (crash between Reserve and Capture) go back to the user
                recover = getattr(self.db, "recover_stale_reservations", None)
                if recover is not None and await recover():
                    log.warning("refunded stale reservations")
            except Exception:
                log.warning("stale reservation recovery failed")
            await asyncio.sleep(6 * 3600 if self.storage.root else 3600)

    async def _reconciler(self):
        while True:
            await asyncio.sleep(RECONCILE_EVERY)
            try:
                await self.reconcile()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("reconciliation pass failed")

    async def reconcile(self, now=None):
        """Jobs with an unknown provider outcome: resume polling the saved request id (or the missing stitch) while they are
        young; past RECONCILE_MAX_AGE settle the finished video parts, otherwise refund. Returns the number of jobs touched."""
        now = now or datetime.datetime.now(datetime.timezone.utc)
        touched = 0
        for job in await self.db.unfinished_jobs():
            if job["status"] == "running":
                stamp = job.get("updated_at") or job["created_at"]
                if (now - stamp).total_seconds() > RUNNING_STALE_AGE:
                    log.error("job %s stuck in 'running' for hours: moved to manual review (no refund)", job["id"])
                    await self.db.mark_reconciliation(job["id"], pack_error(NEEDS_REVIEW, "stale running job"))
                    touched += 1
                continue
            if job["status"] != "reconciliation":
                continue
            if isinstance(job.get("result"), dict) and "final" in job["result"]:
                if await self._settle(job, dict(job["result"])):   # the provider result is stored: only the capture is retried (idempotent)
                    touched += 1
                continue
            if (job.get("error") or "").startswith(NEEDS_REVIEW) and (now - (job.get("updated_at") or job["created_at"])).total_seconds() > RECONCILE_MAX_AGE:
                log.error("job %s waits for manual review since %s (reserve held)", job["id"], job.get("updated_at") or job["created_at"])
            old = (now - job["created_at"]).total_seconds() > RECONCILE_MAX_AGE
            if self._resumable(job) and not old:
                if await self.db.resume_job(job["id"]):
                    self._enqueue({**job, "status": "queued"})
                    touched += 1
            elif await self._has_subjobs(job):
                if await self.db.resume_job(job["id"]):  # deliver / charge the finished images instead of refunding them
                    self._enqueue({**job, "status": "queued"})
                    touched += 1
            elif old and any(p.get("key") for p in (job.get("progress") or [])):
                if await self.db.resume_job(job["id"]):
                    self._enqueue({**job, "status": "queued", "_degrade": True, "progress": job["progress"]})  # deliver what is finished
                    touched += 1
            elif old and not (job.get("error") or "").startswith(NEEDS_REVIEW):  # a job waiting for a manual check is never refunded by the clock
                params = job["params"] if isinstance(job["params"], dict) else {}
                spec = mc.ALL.get(job["model_slot"]) or mc.TEXT_BY_KEY.get(job["model_slot"]) or mc.EDIT_TIERS.get(job["model_slot"])
                await self.db.finalize_job_failure(job, SAFE_ERROR, self.label(spec, {"action": job["action"], **params}) if spec else "AI")
                self._cleanup_inputs(params)
                touched += 1
        return touched

    def _enqueue(self, job):
        """Wake a worker. Never raises (unbounded queue); the row in PostgreSQL is what makes the job real."""
        params = job.get("params") if isinstance(job, dict) and isinstance(job.get("params"), dict) else {}
        job_id = str(job["id"] if isinstance(job, dict) else job)
        (self.heavy_queue if params.get("lane") == "heavy" else self.queue).put_nowait(job_id)
        if isinstance(job, dict) and job.get("_degrade"):
            self._degrade_ids.add(job_id)

    async def _worker(self, heavy=False):
        queue, lane = (self.heavy_queue, "heavy") if heavy else (self.queue, "fast")
        while True:
            hinted = False
            try:
                try:
                    job_id = await asyncio.wait_for(queue.get(), POLL_SECONDS)
                    hinted = True
                    job = await self.db.claim_job(job_id)
                except asyncio.TimeoutError:
                    claim = getattr(self.db, "claim_next_job", None)
                    job = await claim(lane) if claim else None  # PostgreSQL poll: a missed hint never strands a paid job
                if job:
                    if str(job["id"]) in self._degrade_ids:
                        self._degrade_ids.discard(str(job["id"]))
                        job = {**job, "_degrade": True}
                    await self.execute(job)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("web job crashed")  # stays 'running' -> resumed / reconciled after restart
                await asyncio.sleep(1)
            finally:
                if hinted:
                    queue.task_done()

    # ------------------------------------------------------------------ submit
    def resolve(self, form):
        action = form["action"]
        if action == "photo_edit":
            return mc.resolved_edit_spec(form), True
        if action == "generate":
            return mc.ALL[form["model"]], True
        return mc.TEXT_BY_KEY[form["model"]], mc.TEXT_BY_KEY[form["model"]].paid_only

    async def submit(self, uid, form, *, telegram_id=None, max_credits=None):
        if not self.backend.available() or not self.storage.root:
            return 503, {"ok": False, "error": "Генерация временно недоступна."}
        if form["action"] in reel.ACTIONS:
            return await reel.submit(self, uid, form)
        prompt = form.get("prompt") or ""
        length = form.get("length") if form["action"] == "text_request" else None
        if length is not None and length not in aa.TEXT_LENGTH_LIMITS:
            return 400, {"ok": False, "error": "Некорректная длина ответа."}
        limit = aa.prompt_limit(form["action"], length)
        if len(prompt) > limit:
            return 400, {"ok": False, "error": f"Слишком длинный запрос (до {limit} символов)." + (
                " Выберите длину ответа «Средний» или «Длинный»." if form["action"] == "text_request" and length != "long" else "")}
        spec, paid_only = self.resolve(form)
        role = None
        if form["action"] == "text_request" and form.get("role"):
            role = chat_roles.BUILTIN_BY_ID.get(form["role"]) or await self.db.get_chat_role(uid, form["role"])   # the prompt is always looked up here, by the owner's id
            if role is None:
                return 400, {"ok": False, "error": "Роль не найдена."}
        model_cap = mc.prompt_cap(spec) if getattr(spec, "kind", None) in ("image", "video", "edit") else None
        if model_cap and len(prompt) > model_cap:  # the model's own limit (e.g. Kling ~2500): nothing is stored or billed
            return 400, {"ok": False, "error": f"Для модели «{spec.title}» запрос — до {model_cap} символов.", "max_prompt": model_cap}
        if form["action"] == "generate" and getattr(spec, "kind", None) in ("image", "video") and len(form.get("images") or []) > (len(spec.inputs) if spec.kind == "video" else mc.ref_limit(spec)):
            limit_refs = len(spec.inputs) if spec.kind == "video" else mc.ref_limit(spec)  # the audited per-model limit (models_catalog.ref_limit): nothing is stored or billed
            return 400, {"ok": False, "error": f"Эта модель принимает не больше {limit_refs} фото." if limit_refs else "Эта модель не принимает фото."}
        if form["action"] == "generate" and getattr(spec, "model", None) == mc.OMNI_MODEL and form.get("images"):
            return 400, {"ok": False, "error": "Эта модель принимает фото только как референс."}
        if form.get("refs") and (getattr(spec, "kind", None) != "video" and getattr(spec, "provider", "") != "vmodel" or any(name not in spec.inputs for name in form["refs"])):
            return 400, {"ok": False, "error": "Эта модель не принимает такой референс."}   # the catalog `inputs` is the one source of truth; nothing is stored or billed
        resolution = form.get("resolution") or ""
        if resolution:   # a resolution tier exists only for the image models that sell it, never with another tariff or provider swap
            if form["action"] != "generate" or getattr(spec, "kind", None) != "image" or resolution not in getattr(spec, "resolutions", ()) or not mc.tier_route_ready(spec):
                return 400, {"ok": False, "error": "Это разрешение недоступно для выбранной модели."}
            if getattr(spec, "res_route", "") == "kie" and form.get("images"):
                return 400, {"ok": False, "error": "Для этого разрешения фото-референс не поддерживается: уберите фото или выберите другое разрешение."}
        if mc.needs_fal(spec) and not fal_client.enabled():
            return 503, {"ok": False, "error": fal_client.UNAVAILABLE}
        if form["action"] == "photo_edit" and (form.get("edit_tier") == "upscale" or getattr(spec, "provider", "") == "vmodel") and not signed_input.sign("probe"):
            return 503, {"ok": False, "error": "Апскейл временно недоступен."}   # Kie fetches the photo by a signed link: no WEB_SESSION_SECRET, no link
        if getattr(spec, "provider", "") == "suno" and not mc.suno_enabled():
            return 503, {"ok": False, "error": "Suno временно недоступна. Выберите другую модель."}
        if getattr(spec, "kind", None) == "music":  # the model's own lyrics limit: nothing is stored or billed
            style_cap = music_provider.STYLE_LIMIT.get(spec.key, 1000)
            if len(prompt.strip()) > style_cap:
                return 400, {"ok": False, "error": f"Описание стиля для «{spec.title}» — до {style_cap} символов."}
            cap = music_provider.LYRICS_LIMIT.get(spec.key, 600)
            if len((form.get("lyrics") or "").strip()) > cap:
                return 400, {"ok": False, "error": f"Текст песни для «{spec.title}» — до {cap} символов.", "max_lyrics": cap}
        heavy = form["action"] == "photo_edit" or getattr(spec, "kind", None) in (*aa.AbuseGuard.HEAVY_KINDS, "music", "voice")  # costs API budget
        if heavy and self.guard is not None and await self.guard.heavy_paused():
            return 503, {"ok": False, "error": aa.ERR_OVERLOAD}
        if not await moderation.is_allowed((form.get("prompt") or "") + "\n" + (form.get("lyrics") or ""), visual=form["action"] in ("generate", "photo_edit"), has_photo=bool(form.get("images"))):
            return 422, {"ok": False, "error": moderation.BLOCK_MESSAGE}
        units = self.units(spec, form)
        if units is None:
            return 400, {"ok": False, "error": "Эта длительность недоступна для выбранной модели."}
        if units > 1 and getattr(spec, "kind", None) == "video" and not video_stitch.available():
            return 503, {"ok": False, "error": "Длинное видео временно недоступно."}
        voice = getattr(spec, "kind", None) == "voice"
        paid_refs = len(form.get("images") or []) if getattr(spec, "ref_input_usd", 0) else 0  # per-photo provider fee (Seedream 5.5)
        tier = {"resolution": resolution} if resolution else {}
        ref = (form.get("refs") or {}).get("ref_video")
        if getattr(spec, "model", None) == mc.TALKING_MODEL:
            ref = (form.get("refs") or {}).get("ref_audio")   # Talking Photo is billed by the speech's length (read from the file on the server)
        ref_seconds = self._ref_seconds(ref)
        if ref_seconds and not form.get("duration") and getattr(spec, "model", None) != mc.TALKING_MODEL:   # no explicit length: the output follows the reference clip (nearest slot that fits), so price, reserve and provider call agree
            spec = mc.snap_slot(spec, ref[2])
        q = await self._quote(spec, uid, voice, prompt, paid_refs, tier, ref_seconds)
        if not q.available:
            return 409, {"ok": False, "error": "Эта модель сейчас недоступна. Выбери другую."}
        chain = mc.parse_edit_chain(form.get("edit_preset")) if form["action"] == "photo_edit" else None
        step_credits, api_total = None, q.api_usd * units
        if chain and len(chain) > 1:   # a chain is priced per step: a VModel step by its own slot, an LLM step by the chosen tier
            step_credits, api_total = await self._chain_prices(chain, q, uid, prompt)
            if step_credits is None:
                return 409, {"ok": False, "error": "Эта модель сейчас недоступна. Выбери другую."}
        total = sum(step_credits) if step_credits else q.credits * units
        if (telegram_id is not None and form["action"] == "photo_edit" and form.get("offered_slot")
                and (form["offered_slot"] != spec.key or total > max_credits)):
            return 409, {"ok": False, "code": "edit_requote", "slot": spec.key, "credits": total,
                         "error": "Стоимость или модель изменились."}
        if max_credits is not None and total > max_credits:
            return 409, {"ok": False, "error": "Цена изменилась. Выберите модель и подтвердите запрос заново."}
        trial_candidate = False  # the free trial: one light image (no photos) or one Suno generation (no voice recording), only for an account that cannot pay for it
        trial_kind = None
        if telegram_id is None and not form.get("_telegram") and form["action"] == "generate" and units == 1:
            if getattr(spec, "kind", None) == "image" and spec.key == TRIAL_MODEL and not form.get("images"):
                trial_kind = "image"
            elif getattr(spec, "kind", None) == "music" and spec.key == MUSIC_TRIAL_MODEL and not form.get("sample"):
                trial_kind = "music"
        if trial_kind:
            balances = getattr(self.db, "balances", None)
            row = await balances(uid) if balances is not None else None
            trial_candidate = row is not None and int(row["paid_credits"]) < total and hasattr(self.db, "trial_identity")
        text_budget = None
        doc_blocks = []
        if form["action"] == "text_request":
            try:  # photos / documents of a text request: text is extracted here, once, with hard size limits
                doc_blocks = await asyncio.to_thread(attachments.extract_all, form.get("docs") or [])
            except attachments.AttachmentError as error:
                return 400, {"ok": False, "error": str(error)}
            if len(prompt) + sum(len(d["text"]) for d in doc_blocks) > limit:  # the attached text counts toward the same limit
                return 400, {"ok": False, "error": f"Запрос вместе с вложениями длиннее {limit} символов." + (
                    " Выберите длину ответа «Средний» или «Длинный»." if length != "long" else " Сократите текст.")}
            if doc_blocks and not await moderation.is_allowed("\n".join(d["text"][:3000] for d in doc_blocks)):
                return 422, {"ok": False, "error": moderation.BLOCK_MESSAGE}
            text_budget = await self._text_budget(uid, spec, q, prompt, doc_blocks, len(form.get("images") or []), paid_only, length or aa.DEFAULT_TEXT_LENGTH, thinking=mc.thinking_on(spec, form.get("reasoning")), role_prompt=role["prompt"] if role else "")
            if text_budget is None:
                return 402, {"ok": False, "error": "Не хватает 🪙 на ответ выбранной длины для такого запроса. Выберите длину «Средний» или «Длинный», пополните баланс или сократите запрос."}
            total = max(total, int(text_budget["credits"]))  # the WHOLE ceiling is reserved up front (never above the balance): concurrent requests cannot overspend, the unused tail returns on capture
        if self.guard is not None and await self.guard.user_over_limit(uid, total):
            return 429, {"ok": False, "error": aa.ERR_USER_LIMIT.format(limit=self.guard.user_cr_per_hour)}
        images = []
        for data, _ in form.get("images") or []:
            try:  # real signature (JPEG/PNG/WEBP), <=10 MB, longer side <=2048 px — before anything is stored or billed
                images.append(await asyncio.to_thread(aa.shrink_image, data))
            except aa.ImageRejected as error:
                return 400, {"ok": False, "error": str(error)}
        sample = form.get("sample")  # voice cloning: the reference recording (already validated: real MP3 / WAV, size, length)
        if sample:
            images = [*images, tuple(sample)]
        refs, ref_hashes = [], {}
        for slot, (data, mime, seconds) in (form.get("refs") or {}).items():   # reference media of a video: validated by the form; the photo is shrunk like any input
            if slot in ("ref_image", "ref_target"):
                try:
                    data, mime = await asyncio.to_thread(aa.shrink_image, data)
                except aa.ImageRejected as error:
                    self._drop_inputs(refs)
                    return 400, {"ok": False, "error": str(error)}
            ref_hashes[slot] = hashlib.sha256(data).hexdigest()
            refs.append({"key": self.storage.save(data, mime), "mime": mime, "role": slot, **({"seconds": seconds} if seconds else {})})
        hashes = [hashlib.sha256(data).hexdigest() for data, _ in images]
        doc_hashes = [hashlib.sha256(d["text"].encode()).hexdigest() for d in doc_blocks]
        keys = [{"key": self.storage.save(data, mime), "mime": mime} for data, mime in images]
        lane = "heavy" if units > 1 or getattr(spec, "kind", None) in ("video", "music", "voice") else "fast"
        fingerprint_form = {**form, "_telegram_copy": True} if telegram_id else form
        job = {"id": str(uuid.uuid4()), "request_id": form["request_id"], "fingerprint": fingerprint(fingerprint_form, hashes, doc_hashes, ref_hashes),
               "action": form["action"], "model_slot": spec.key, "actual_model": q.model, "prompt": form["prompt"],
               "params": {**({"telegram_id": telegram_id} if telegram_id else {}), "inputs": keys, **({"refs": refs} if refs else {}), "voice": form.get("voice") or None, "chars": len(prompt.strip()) if voice else None, "edit_tier": form.get("edit_tier"), "edit_preset": form.get("edit_preset"), "ratio": form.get("ratio"), "trend": form.get("trend") or None, "audio": False if form.get("audio") is False else None, "keep_ref_audio": True if form.get("keep_ref_audio") else None, "resolution": resolution or None,
                          "lyrics": form.get("lyrics") or None, "count": form.get("count") or 1, "duration": form.get("duration") or None,
                          "cover": True if form.get("sample") and getattr(spec, "kind", None) == "music" else None,
                          "continue": bool(form.get("continue")) or None, "silent": True if form.get("silent") else None, "length": length, "reasoning": (form.get("reasoning") if isinstance(form.get("reasoning"), str) else "low") if form.get("reasoning") else None,
                          "docs": doc_blocks or None, "role": {"id": role["id"], "prompt": role["prompt"]} if role else None,
                          # the price and model the user was shown are frozen with the job: execution never charges above them
                          "quote": {"model": q.model, "credits": q.credits, "units": units,
                                     **({"steps": step_credits} if step_credits else {}),
                                     "ceiling": text_budget["credits"] if text_budget else getattr(q, "ceiling", None),
                                     **({"exp": q.exp, "arm": q.arm} if getattr(q, "exp", None) else {}),   # cohort price test: the arm is frozen with the job
                                     "by_balance": bool(text_budget and text_budget["by_balance"])},
                          "lane": lane}}
        budget = self.guard.budget(total, api_total, heavy) if self.guard is not None else None
        trial = None
        if trial_candidate:
            trial = await self._claim_trial(uid, form, trial_kind)
            if isinstance(trial, tuple):
                self._drop_inputs(keys + refs)
                return trial
        if trial:
            job["params"]["trial"] = True
            if trial_kind == "music":
                job["params"]["trial_kind"] = "music"
            total = 0
        if not trial and form["action"] != "text_request" and mc.bonus_media(spec, total):   # a photo / music / voice job that fits the 250-coin welcome pack may spend bonus coins
            paid_only = False
            job["params"]["bonus_media"] = True   # frozen with the job: settlement must split the capture the same way
        try:
            state, row = await self.db.create_job(uid, job, total, self.label(spec, form), paid_only=paid_only, budget=budget, **({"trial": "music" if trial_kind == "music" else True} if trial else {}))
        except Exception:
            self._drop_inputs(keys + refs)
            if trial:
                await self.db.release_trial(uid, *(("music",) if trial_kind == "music" else ()))
            raise
        if state != "created":
            self._drop_inputs(keys + refs)
            if trial and state != "existing":
                await self.db.release_trial(uid, *(("music",) if trial_kind == "music" else ()))
        refusal = self._refusal(state, total)
        if refusal:
            if state == "funds":
                await self._log_funds_refusal(uid, form, spec, total)
            return refusal
        if state == "created":
            if form["action"] == "text_request" and not form.get("silent") and hasattr(self.db, "save_user_message"):
                try:   # the question is committed on receipt: a refresh / timeout never loses it (the answer joins it when the job settles)
                    await self.db.save_user_message(uid, row["id"], form["prompt"], model_slot=spec.key)
                except Exception:
                    log.warning("web chat question was not saved on receipt (it is saved with the answer)", exc_info=True)
            self._enqueue(row)
        return 202, {"ok": True, "generation_id": str(row["id"]), "status": row["status"]}

    async def _log_funds_refusal(self, uid, form, spec, total):
        """Admin bookkeeping only (what was asked, which model, how many coins were missing). A failure here never changes the answer the user gets."""
        try:
            wallet = await self.db.balances(uid) or {}
            have = int(wallet.get("paid_credits") or 0) + int(wallet.get("bonus_credits") or 0)
            await self.db.record_funds_refusal(uid, form["action"], spec.key, int(total), have, form.get("prompt") or "")
        except Exception:
            log.warning("funds refusal was not logged", exc_info=True)

    def _refusal(self, state, total):
        """(status, body) for a job the database did not accept, else None."""
        if state == "funds":
            return 402, {"ok": False, "need": int(total), "error": f"Недостаточно монеток: нужно {total}."}
        if state == "conflict":
            return 409, {"ok": False, "error": "Этот запрос уже принят с другими параметрами."}
        if state == "busy":
            return 429, {"ok": False, "error": aa.ERR_BUSY}
        if state == "limit":
            return 429, {"ok": False, "error": aa.ERR_USER_LIMIT.format(limit=self.guard.user_cr_per_hour)}
        if state in ("budget", "overload"):
            return 503, {"ok": False, "error": aa.ERR_OVERLOAD if state == "budget" else "Сервис перегружен, попробуйте позже."}
        return None

    @staticmethod
    def _ref_seconds(ref):
        """Whole seconds (rounded up) of a reference VIDEO: the provider bills them as input; 0 without one."""
        return math.ceil(ref[2]) if ref and ref[2] else 0

    async def _quote(self, spec, uid, voice, prompt, paid_refs, tier, ref_seconds=0):
        """The price of one unit: voice per character, photos billed per reference, an image tier; `uid` selects the price-test arm when the backend takes it."""
        kw = {"chars": len(prompt.strip())} if voice else {"refs": paid_refs, **tier} if paid_refs else dict(tier)
        if ref_seconds:
            kw["ref_seconds"] = ref_seconds   # input-video seconds of a reference clip (priced before the margin)
        parameters = inspect.signature(self.backend.quote).parameters
        if "uid" in parameters or any(p.kind is p.VAR_KEYWORD for p in parameters.values()):
            kw["uid"] = uid
        return await self.backend.quote(spec, **kw)

    async def _chain_prices(self, steps, q, uid, prompt):
        """Coins per step of a photo-editor chain and the summed API cost: a VModel step (rmbg / erase) is priced by its own catalog slot, every other step by
        the chosen tier quote `q`. (None, None) when a step's slot is unavailable."""
        credits, usd = [], Decimal(0)
        for key in steps:
            slot = mc.VMODEL_EDIT_SLOTS.get(key)
            sq = await self._quote(mc.ALL[slot], uid, False, prompt, 0, {}) if slot else q
            if not sq.available:
                return None, None
            credits.append(int(sq.credits))
            usd += sq.api_usd
        return credits, usd

    async def _claim_trial(self, uid, form, kind="image"):
        """The free watermarked trial: a real (Telegram / Google / Yandex) identity that never used it, never paid, within the per-IP cap.
        True = claimed; a (status, body) tuple = refusal; None = not eligible (the normal 'not enough coins' answer follows)."""
        key = await self.db.trial_identity(uid)
        if key is None or await self.db.has_paid(uid):
            return None
        ip = form.get("_ip") or ""
        if not ip:   # the per-IP cap cannot be applied: no free trial rather than an uncapped one
            return None
        ip_hash = hashlib.sha256(("trial:" + ip).encode()).hexdigest()[:40]
        state = await self.db.claim_trial(uid, key, ip_hash, *(("music",) if kind == "music" else ()))   # the photo trial keeps its old call shape
        if state == "ok":
            return True
        if state == "ip":
            return 429, {"ok": False, "error": "С этого адреса уже использованы пробные генерации. Пополните баланс, чтобы продолжить."}
        return None

    @staticmethod
    def length_ceiling(q, length, tokens_in=None, thinking=False, cbr=None):
        """Price ceiling of an answer length at the model's live rates: the input tokens of this very request plus the worst-case answer
        (Короткий ~400, Средний ~1800, Длинный ~4500 tokens, chain of thought added for a thinking model), never below the start price
        and never above the model's own ceiling. Without live rates it falls back to start price x a fixed factor."""
        top = max(int(getattr(q, "ceiling", None) or 0), q.credits)
        rates = getattr(q, "rates", None)
        if not rates or tokens_in is None or cbr is None:
            return max(q.credits, min(top, max(q.credits * aa.TEXT_LENGTH_FACTORS.get(length, 1), LENGTH_MIN.get(length, 0) if getattr(getattr(q, "spec", None), "category", "") == "flagship_text" else 0)))
        price = length_price(rates, getattr(q, "extra_usd", 0), cbr, q.spec.category, tokens_in, length, thinking)
        return max(q.credits, min(top, price))

    async def _history_tokens(self, uid, spec, q, prompt):
        """Input tokens of the dialog history this request will carry (the same plan the backend builds); a lookup failure reserves for the
        category's largest base history, so the reserve is never too small."""
        policy = cc.POLICIES[spec.category]
        history = getattr(self.db, "ai_history", None)
        if history is None:
            return 0
        try:
            rows = await history(uid)
            while rows and rows[-1]["role"] == "user":
                rows = rows[:-1]
            if not rows or cc.is_idle(rows[-1]["created_at"], datetime.datetime.now(datetime.timezone.utc), spec.category):
                return 0
            plan = cc.plan(rows, spec.category, extension_priceable=False, window=getattr(q, "window", None), prompt=prompt)
            return 0 if plan.over_base else cc.history_tokens(plan.base)   # over the base limits: the backend starts a fresh dialog
        except Exception:
            log.warning("history size for the reserve is unknown: reserving the largest base history", exc_info=True)
            return policy.base.tokens

    async def _text_budget(self, uid, spec, q, prompt, docs, photos, paid_only, length=aa.DEFAULT_TEXT_LENGTH, thinking=False, role_prompt=""):
        """The most this text answer may cost: the ceiling of the chosen length, cut to what the account can pay (paid balance for
        paid-only models). max_tokens is derived from it minus the input. None = the budget cannot pay for a useful answer
        of this length. -> {'credits': Y, 'by_balance': bool}."""
        tokens_in = cc.SYSTEM_TOKENS + await self._history_tokens(uid, spec, q, prompt) + cc.estimate_tokens(prompt) + sum(cc.estimate_tokens(d["text"]) for d in docs) + 2000 * photos + cc.estimate_tokens(role_prompt or "")
        try:
            cbr = await mc.get_usd_rub()
        except Exception:
            cbr = None
        ceiling = self.length_ceiling(q, length, tokens_in, thinking, cbr)
        available = None
        balances = getattr(self.db, "balances", None)
        if balances is not None:
            row = await balances(uid)
            if row:
                available = int(row["paid_credits"] if paid_only else row["balance"])
        limit = ceiling if available is None else max(min(ceiling, available), 0)
        if limit < q.credits:
            return {"credits": q.credits, "by_balance": True}  # create_job answers 'funds' for a balance below the start price
        try:
            capable = getattr(q, "rates", None) and mc.completion_token_cap(q, cbr if cbr is not None else await mc.get_usd_rub(), limit, tokens_in, length=length)
        except Exception:
            capable = None
        if getattr(q, "rates", None) and not capable:
            return None
        return {"credits": limit, "by_balance": limit < ceiling}

    @staticmethod
    def units(spec, form):
        """How many priced units the request holds: photos in a batch (1..4) or 10 s segments of a long video; None = invalid."""
        kind = getattr(spec, "kind", None)
        if form["action"] == "photo_edit":
            steps = mc.parse_edit_chain(form.get("edit_preset"))
            if steps is None:
                return None
            if len(steps) > 1 or steps == ["upscale"]:   # a chain: each step is one priced unit (one reservation); an upscale is a single unit
                return len(steps) if not (form.get("count") or 1) > 1 else None
        if form["action"] == "photo_edit" or kind == "image":
            count = form.get("count") or 1
            return count if 1 <= count <= mc.MAX_IMAGE_COUNT else None
        if kind == "video":
            return mc.video_units(spec, form.get("duration"))
        return 1 if not form.get("count") and not form.get("duration") else None

    @staticmethod
    def label(spec, form):
        if form["action"] in reel.ACTIONS:
            return reel.label(form)
        if spec is None:
            return "AI"
        if form["action"] == "photo_edit":
            steps = mc.parse_edit_chain(form["edit_preset"]) or [form["edit_preset"]]
            return f"Фоторедактор · {spec.title} · " + " + ".join(mc.BROWSER_EDIT_ACTIONS[k][0] for k in steps if k in mc.BROWSER_EDIT_ACTIONS)
        name = {"image": "Фото", "video": "Видео", "music": "Музыка", "voice": "Голос"}.get(spec.kind, "AI-запрос") + f" · {spec.title}"
        if spec.kind == "image" and (form.get("count") or 1) > 1:
            name += f" ×{form['count']}"
        if spec.kind == "video" and (form.get("duration") or 0) > 10:
            name += f" · {form['duration']} сек"
        return name

    def _drop_inputs(self, keys):
        for item in keys:
            self.storage.delete(item["key"])

    # ------------------------------------------------------------------ execution
    async def _fail(self, job, stored, label):
        """Refund the whole reservation and mark the job failed (one DB transaction that also writes the refund ledger row).
        A provider refusal — moderation, a safety filter, a rejected reference — must never leave coins reserved: a transient database
        error is retried; if it still fails the job goes to reconciliation, which refunds it (RECONCILE_MAX_AGE) instead of keeping the coins."""
        last = None
        for attempt in range(REFUND_RETRIES):
            try:
                refunded = await self.db.finalize_job_failure(job, stored, label)
                if refunded:
                    await self._deliver_copy(job, None)
                return refunded
            except asyncio.CancelledError:
                raise
            except Exception as caught:
                last = caught
                await asyncio.sleep(REFUND_RETRY_DELAY * (attempt + 1))
        log.error("refund of a failed job did not commit (%s): reconciliation will refund it", type(last).__name__)
        await self.db.mark_reconciliation(job["id"], "refund pending")
        return False

    async def execute(self, job):
        """Run one job. Whatever happens (success, refusal, crash) the user's input photos leave the server and the job row loses
        their storage keys — except when the outcome is unknown / the process is shutting down: then a resume or a manual
        review may still need them."""
        keep = False
        try:
            keep = await self._execute(job) == "keep"
        except asyncio.CancelledError:
            keep = True
            raise
        finally:
            if not keep:
                params = job["params"] if isinstance(job.get("params"), dict) else {}
                try:
                    self._cleanup_inputs(params)
                    if params.get("inputs") or params.get("refs"):
                        await self.db.scrub_job_inputs(job["id"])
                except Exception:
                    log.warning("job inputs were not scrubbed", exc_info=True)

    async def _execute(self, job):
        spec = mc.ALL.get(job["model_slot"]) or mc.TEXT_BY_KEY.get(job["model_slot"]) or mc.EDIT_TIERS.get(job["model_slot"])
        params = job["params"] if isinstance(job["params"], dict) else {}
        form = {"action": job["action"], "edit_preset": params.get("edit_preset"), "edit_tier": params.get("edit_tier"),
                "count": params.get("count"), "duration": params.get("duration")}
        label = self.label(spec, form) if spec or job["action"] in reel.ACTIONS else "AI"   # reel_stitch has no model slot of its own
        unknown_kind = getattr(spec, "kind", None) in ("video", "music", "voice")
        expected = None   # USD the quote assumed for the whole job (cost_watch drift); unknown for text, chains, presets and reels
        try:
            if params.get("preset"):
                import video_presets
                result = await asyncio.wait_for(video_presets.run(self, job, params), 3 * reel.STEP_TIMEOUT + 60)
            elif job["action"] in reel.ACTIONS:   # many priced steps and models: reel.py quotes, records and settles them itself
                result = await asyncio.wait_for(reel.run(self, job, params), self._timeout(job, spec))
            else:
                paid_refs = len(params.get("inputs") or []) if getattr(spec, "ref_input_usd", 0) else 0
                tier = {"resolution": params["resolution"]} if params.get("resolution") else {}
                billed_role = "ref_audio" if getattr(spec, "model", None) == mc.TALKING_MODEL else "ref_video"
                ref_seconds = math.ceil(sum(r.get("seconds") or 0 for r in params.get("refs") or [] if r.get("role") == billed_role))
                q = await self._quote(spec, job["user_id"], getattr(spec, "kind", None) == "voice", job.get("prompt") or "", paid_refs, tier, ref_seconds)
                pinned = params.get("quote") or {}
                steps = mc.parse_edit_chain(params.get("edit_preset")) if job["action"] == "photo_edit" else None
                if getattr(spec, "kind", None) in ("image", "video", "edit", "music", "voice") and not (steps and len(steps) > 1):
                    expected = Decimal(str(q.api_usd)) * int(pinned.get("units") or 1)
                keep = self._resumable(job) or await self._has_subjobs(job)
                if not keep and (not q.available or (pinned.get("model") and q.model != pinned["model"])):
                    raise AIError("model changed since the quote")  # never a silent substitution: the reservation goes back
                held = int(job.get("reserved_paid") or 0) + int(job.get("reserved_bonus") or 0)
                holder = {}
                try:
                    if held:   # a fallback link may not cost more than the reserved coins are worth
                        holder["max_usd"] = Decimal(held) * NET_RUB_PER_CREDIT / Decimal(str(await mc.get_usd_rub()))
                except Exception:
                    log.warning("fallback ceiling unavailable: only operator-verified link costs are enforced")
                if not held and params.get("trial"):   # the free trial reserves nothing, yet a fallback must not cost more than a light image
                    holder["max_usd"] = TRIAL_MAX_USD
                PROVIDER_USED.set(holder)   # the provider layers record the link that really served the job (a fallback included)
                result = await asyncio.wait_for(self._provide(job, spec, q, params), self._timeout(job, spec))
                result["provider"], result["fallback"] = holder.get("provider"), bool(holder.get("fallback"))
        except (UnknownOutcome, StitchPending, asyncio.TimeoutError) as caught:
            # the provider may have accepted (and may still finish) the request: never re-send, never refund blindly
            log.warning("web job outcome unknown (%s): needs review", type(caught).__name__)
            await self.db.mark_reconciliation(job["id"], "stitch pending" if isinstance(caught, StitchPending) else pack_error(NEEDS_REVIEW, classify_error(caught)[1]))
            if not isinstance(caught, StitchPending):   # the provider may have billed the request: the admins hear about it once
                await self._alert_unknown(job, caught)
            return "keep"
        except AIError as error:
            log.warning("web job provider error: %s", error)
            await self._fail(job, pack_error(*classify_error(error)), label)
            self._cleanup_inputs(params)
            return
        except asyncio.CancelledError:
            raise  # shutdown mid-call: outcome unknown -> resumed / reconciled on restart
        except Exception:
            log.exception("web job failed before a result existed")
            await self._fail(job, pack_error(SAFE_ERROR, "unexpected failure before a result existed"), label)
            self._cleanup_inputs(params)
            return
        await asyncio.to_thread(self._keep_before, spec, params, result)
        self._cleanup_inputs(params)
        await self._watch_cost(job, result, expected)
        if await self._settle(job, result["stored"], api=result):
            for key in result.get("segments") or []:
                self.storage.delete(key)  # the stitched file is delivered: the parts are no longer needed

    async def _watch_cost(self, job, result, expected):
        """A cost the provider REPORTED above the reserve alerts the admins once; above the quote it is counted for the daily summary. Never raises."""
        if result.get("estimated") or not result.get("usd"):
            return
        try:
            held = int(job.get("reserved_paid") or 0) + int(job.get("reserved_bonus") or 0)
            await cost_watch.watch(self.db, self.alert, job_id=job["id"], slot=job["model_slot"], provider=result.get("provider"), usd=result["usd"],
                                   held=held, usd_rub=await mc.get_usd_rub(), expected=expected)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.warning("cost watch failed", exc_info=True)

    async def _alert_unknown(self, job, caught):
        held = int(job.get("reserved_paid") or 0) + int(job.get("reserved_bonus") or 0)
        if not held:
            return
        try:
            await cost_watch.send_once(self.db, self.alert, cost_watch.kind("unk", job["id"]),
                                       cost_watch.unknown_text(job["id"], job["model_slot"], held, type(caught).__name__))
        except asyncio.CancelledError:
            raise
        except Exception:
            log.warning("unknown-outcome alert failed", exc_info=True)

    @staticmethod
    def _timeout(job, spec):
        if job["action"] in reel.ACTIONS:
            return reel.timeout(job)
        if job["action"] == "photo_edit":
            return JOB_TIMEOUTS["edit"] * max(1, len(mc.parse_edit_chain((job.get("params") or {}).get("edit_preset")) or []))
        if ((job.get("params") or {}).get("count") or 1) > 1 and (job["action"] == "photo_edit" or getattr(spec, "kind", None) == "image"):
            return BATCH_TIMEOUT + 30  # the batch settles its own finished images before this ceiling
        if getattr(spec, "kind", None) == "video":
            segments = mc.video_units(spec, (job.get("params") or {}).get("duration")) or 1
            return JOB_TIMEOUTS["video"] * segments + (STITCH_TIMEOUT if segments > 1 else 0)
        return JOB_TIMEOUTS.get(getattr(spec, "kind", None), JOB_TIMEOUTS["text"])

    @staticmethod
    def _pin(q, params):
        """Price frozen at acceptance: a quote that rose meanwhile is never charged (a lower one is: the user pays less)."""
        pinned = int((params.get("quote") or {}).get("credits") or 0)
        if not pinned or pinned >= q.credits:
            return q
        try:
            return dataclasses.replace(q, credits=pinned)
        except TypeError:
            clone = copy.copy(q)
            clone.credits = pinned
            return clone

    async def _call(self, fn, *args, on_request=None, resume=None, **kw):
        """Call a provider coroutine; the persistence hook / resume id are passed only when the backend accepts them."""
        parameters = inspect.signature(fn).parameters
        takes = lambda name: name in parameters or any(p.kind is p.VAR_KEYWORD for p in parameters.values())
        if on_request is not None and takes("on_request"):
            kw["on_request"] = on_request
        if resume is not None and takes("resume"):
            kw["resume"] = resume
        if takes("to_disk") and "to_disk" not in kw:
            kw["to_disk"] = True  # browser jobs: big provider files stream straight to disk
        return await fn(*args, **kw)

    def _read_inputs(self, params, missing, limit=None):
        """[(bytes, mime)] of the job's stored input files; a vanished file fails the job with `missing`."""
        out = []
        for item in (params.get("inputs") or [])[:limit]:
            data = self.storage.read(item["key"])
            if data is None:
                raise AIError(missing)
            out.append((data, item["mime"]))
        return out

    async def _provide(self, job, spec, q, params):
        """Route one job to the provider call of its mode; every mode reads only its own parameters."""
        q = self._pin(q, params)
        action = job["action"]
        if action == "generate" and getattr(spec, "provider", "") == "vmodel":
            handler = self._provide_vmodel
        elif action == "generate":
            handler = {"image": self._provide_image, "voice": self._provide_voice,
                       "music": self._provide_music}.get(spec.kind, self._provide_video)
        elif action == "photo_edit":
            handler = self._provide_photo_edit
        else:
            handler = self._provide_text
        return await handler(job, spec, q, params)

    async def _provide_vmodel(self, job, spec, q, params):
        """VModel.ai suite (face swap photo / video, talking photo), generic from the slot's `inputs`: every stored input goes to the provider as a
        signed 15-minute link (deleted with the job's files in execute's `finally`), the output is stored privately. Restore missing swap audio from the private reference.
        One provider: a lost task is reconciliation, never another provider."""
        links = {}
        for item in params.get("refs") or []:
            link = signed_input.url(item["key"])
            if not link:
                raise AIError("Сервис временно недоступен.")
            links[item["role"]] = link
        if any(role not in links for role in spec.inputs):
            raise AIError("Файлы запроса недоступны.")
        out = await self._call(self.backend.vmodel, spec.model, links, job["prompt"], on_request=self._remember(job), resume=job.get("provider_task_id") or None)
        reported = getattr(out, "api_usd", None)
        mime, name = ("image/png", "gpt-studio.png") if spec.kind == "image" else ("video/mp4", "gpt-studio.mp4")
        data = out.data
        if spec.model == mc.FACESWAP_VIDEO_MODEL:
            data = await video_stitch.restore_swap_audio(data, self.storage, params["refs"])
        return self._media(data, mime, name, q, reported, await self.actual_credits(spec, q, reported))

    async def _provide_image(self, job, spec, q, params):
        refs = self._read_inputs(params, "Фото-референс недоступно.")
        extra = {"refs": refs} if refs else {}  # text-to-image backends are called exactly as before
        if params.get("resolution"):
            extra["resolution"] = params["resolution"]   # the tier that was quoted and reserved
        ratio = params.get("ratio") or "auto"   # auto: the model keeps the reference's proportions
        prompt, count = job["prompt"], params.get("count") or 1
        if count > 1:
            return await self._batch(job, q, count, lambda: self.backend.image(q.model, prompt, ratio, **extra))
        async with self._api_slots:
            out = await self.backend.image(q.model, prompt, ratio, **extra)
        reported = getattr(out, "api_usd", None)
        return self._media(out.data, "image/png", out.filename, q, reported, await self.actual_credits(spec, q, reported))

    async def _provide_upscale(self, job, spec, q, params):
        """One-click upscale (Kie.ai): the stored photo is handed over as a short-lived signed link (deleted with the job's inputs afterwards)."""
        inputs = params.get("inputs") or []
        link = signed_input.url(inputs[0]["key"]) if len(inputs) == 1 else None
        if not link:
            raise AIError("Сервис временно недоступен.")   # no signing secret / no photo: nothing was sent, the reservation goes back
        async with self._api_slots:
            out = await self.backend.upscale(link)
        reported = getattr(out, "api_usd", None)
        return self._media(out.data, "image/png", out.filename, q, reported, await self.actual_credits(spec, q, reported))

    async def _step_usd(self, job, key, q):
        """API USD of one chain step: a VModel step (rmbg / erase) by its own catalog slot, every other step by the chosen tier's quote."""
        slot = mc.VMODEL_EDIT_SLOTS.get(key)
        if not slot:
            return q.api_usd
        try:
            return (await self._quote(mc.ALL[slot], job["user_id"], False, job.get("prompt") or "", 0, {})).api_usd
        except Exception:
            log.warning("chain step cost unknown: the tier cost is recorded", exc_info=True)
            return q.api_usd

    async def _edit_chain(self, job, q, steps, photos):
        """Several scenarios in ONE job: step 1 edits the photo, every next step edits the previous result. The whole price (one unit per step) was
        reserved up front and is captured once; any failing step fails the job, so the reservation is refunded in full (no partial charge)."""
        current = photos[:1]
        out = None
        usd, estimated = Decimal(0), False
        for key in steps:
            system = mc.EDIT_ACTIONS[key][1]
            async with self._api_slots:
                if key in ("rmbg", "erase"):
                    out = await self._vmodel_step(mc.VMODEL_EDIT_SLOTS[key], current[0])   # VModel: a true transparent cutout / watermark removal
                else:
                    out = await self.backend.edit(q.model, system, current)
            reported = getattr(out, "api_usd", None)
            usd += reported or await self._step_usd(job, key, q)   # actual cost of the step when the provider reports it, else the step's own quote
            estimated = estimated or not reported
            current = [(out.data, self._sniff(out.data, "image/png"))]
        frozen = [int(c) for c in ((job.get("params") or {}).get("quote") or {}).get("steps") or []]
        final = sum(frozen) if len(frozen) == len(steps) else q.credits * len(steps)   # the price shown at acceptance; older jobs: one tier unit per step
        result = self._media(out.data, "image/png", out.filename, q, None, final)
        result["usd"], result["estimated"] = usd, estimated
        return result

    async def _provide_photo_edit(self, job, spec, q, params):
        if spec.provider == "local":
            return self._provide_local_cutout(q, params)
        if spec.provider == "vmodel":
            return await self._provide_vmodel_edit(job, spec, q, params)
        steps = mc.parse_edit_chain(params["edit_preset"]) or []
        if steps == ["upscale"]:
            return await self._provide_upscale(job, spec, q, params)
        if len(steps) > 1:
            return await self._edit_chain(job, q, steps, self._read_inputs(params, "Исходное фото недоступно."))
        label, system, _ = mc.EDIT_ACTIONS[params["edit_preset"]]
        if job["prompt"]:
            system += "\n\nUser instruction: " + job["prompt"]
        photos = self._read_inputs(params, "Исходное фото недоступно.")
        if len(photos) > 1:
            system += "\n\nTwo images are provided: the first is the main one; use the second as the user's instruction requires."
        count = params.get("count") or 1
        if count > 1:
            return await self._batch(job, q, count, lambda: self.backend.edit(q.model, system, photos))
        async with self._api_slots:
            out = await self.backend.edit(q.model, system, photos)
        return self._media(out.data, "image/png", out.filename, q, getattr(out, "api_usd", None), q.credits)

    async def _provide_vmodel_edit(self, job, spec, q, params):
        """A single-scenario photo-editor job served by VModel: the stored photos (upload order = spec.inputs) go out as signed 15-minute links. A one-click
        upscale falls back to Kie.ai when VModel failed BEFORE the task was created (nothing was paid); after that a lost task is reconciliation."""
        inputs = params.get("inputs") or []
        links = {}
        for role, item in zip(spec.inputs, inputs):
            link = signed_input.url(item["key"])
            if not link:
                raise AIError("Сервис временно недоступен.")
            links[role] = link
        if len(inputs) != len(spec.inputs):
            raise AIError("Исходное фото недоступно.")
        created = []

        async def remember(task_id):
            created.append(task_id)
            await self._remember(job)(task_id)
        try:
            out = await self._call(self.backend.vmodel, spec.model, links, job["prompt"], on_request=remember, resume=job.get("provider_task_id") or None)
        except (AIError, TransientError) as error:
            if params.get("edit_preset") != "upscale" or created or isinstance(error, UnknownOutcome) or not signed_input.sign("probe"):
                raise
            log.warning("vmodel upscale failed before a task existed (%s): Kie upscale fallback", type(error).__name__)
            return await self._provide_upscale(job, mc.UPSCALE, q, params)
        reported = getattr(out, "api_usd", None)
        return self._media(out.data, self._sniff(out.data, "image/png"), "gpt-studio.png", q, reported, await self.actual_credits(spec, q, reported))

    async def _vmodel_step(self, slot, photo):
        """One VModel scenario inside a chain: the previous result is stored for a signed link, processed, and the temporary file removed."""
        spec = mc.ALL[slot]
        key = self.storage.save(photo[0], photo[1])
        try:
            link = signed_input.url(key)
            if not link:
                raise AIError("Сервис временно недоступен.")
            return await self.backend.vmodel(spec.model, {"ref_image": link}, "")
        finally:
            self.storage.delete(key)

    def _provide_local_cutout(self, q, params):
        """The browser already cut the photo out: check it really is a transparent PNG and keep it. No provider call, actual cost 0."""
        photos = self._read_inputs(params, "Исходное фото недоступно.")
        if len(photos) != 1 or not _transparent_png(photos[0][0]):
            raise AIError("Не получилось вырезать фон. Попробуйте другое фото.")   # the reservation is refunded in full
        result = self._media(photos[0][0], "image/png", "gpt-studio-cutout.png", q, None, q.credits)
        result["usd"], result["estimated"] = Decimal(0), False
        return result

    async def _provide_voice(self, job, spec, q, params):
        samples = self._read_inputs(params, "Образец голоса недоступен.", 1)
        sample = samples[0] if samples else None
        mode = "clone" if spec.key == "voice_clone" else "tts"
        out = await self._call(self.backend.voice, mode, job["prompt"].strip(), params.get("voice") or "", sample,
                               on_request=self._remember(job), resume=job.get("provider_task_id") or None)
        reported = getattr(out, "api_usd", None)
        return self._media(out.data, "audio/mpeg", out.filename, q, reported, await self.actual_credits(spec, q, reported))

    async def _provide_music(self, job, spec, q, params):
        extra = {"model": spec.key} if "model" in inspect.signature(self.backend.music).parameters else {}
        if params.get("cover"):   # Upload & Cover: Kie fetches the user's recording from a short-lived signed link; the file is deleted when the job ends
            inputs = params.get("inputs") or []
            link = signed_input.url(inputs[0]["key"]) if len(inputs) == 1 and spec.key == "suno" else None
            if not link or "cover_url" not in inspect.signature(self.backend.music).parameters:
                raise AIError("Запись вокала недоступна.")
            extra["cover_url"] = link
        out = await self._call(self.backend.music, job["prompt"], params.get("lyrics") or "", spec.duration,
                               on_request=self._remember(job), resume=job.get("provider_task_id") or None, **extra)
        reported = getattr(out, "api_usd", None)
        result = self._media(out.data, "audio/mpeg", out.filename, q, reported, await self.actual_credits(spec, q, reported))
        tracks = [{"title": getattr(out, "title", "") or "", "lyrics": getattr(out, "lyrics", "") or ""}]
        self._add_cover(result, getattr(out, "cover", None), getattr(out, "cover_mime", "image/jpeg"))   # history files[1]
        for other in getattr(out, "extra", ()) or ():   # Suno's second track of the same generation: files [audio2, cover2?] after the first pair
            mime = self._sniff(other.data, "audio/mpeg")
            if not mime.startswith("audio/"):
                continue
            result["stored"]["files"].append({"key": self._store(other.data, mime), "mime": mime, "name": "track-2.mp3"})
            self._add_cover(result, other.cover, other.cover_mime)
            tracks.append({"title": other.title or "", "lyrics": other.lyrics or ""})
        if len(tracks) > 1 or tracks[0]["title"] or tracks[0]["lyrics"]:
            result["stored"]["tracks"] = tracks   # track i <-> the i-th audio file
        return result

    def _add_cover(self, result, cover, mime):
        if cover:
            mime = self._sniff(cover, mime or "image/jpeg")
            if mime.startswith("image/"):
                result["stored"]["files"].append({"key": self._store(cover, mime), "mime": mime, "name": "cover.jpg"})

    async def _provide_video(self, job, spec, q, params):
        frames = self._read_inputs(params, "Стартовый кадр недоступен.", 2)
        extra = {"first_frame": frames[0]} if frames else {}
        if len(frames) > 1:
            extra["last_frame"] = frames[1]
        work = tempfile.mkdtemp(prefix="gs-trendref-") if params.get("trend") or params.get("keep_ref_audio") else None
        try:
            return await self._provide_video_with(job, spec, q, params, extra, work)
        finally:
            params.pop("_ref_audio", None)
            if work:
                shutil.rmtree(work, ignore_errors=True)

    async def _provide_video_with(self, job, spec, q, params, extra, work):
        if work:
            await self._extract_ref_audio(params, work)   # before the strip: the clip's own sound is muxed back onto the result
        await self._strip_ref_audio(params, spec)
        refs = self._reference_links(params, spec)
        if refs:
            extra["references"] = refs
        if params.get("ratio") in ("16:9", "9:16", "1:1"):   # also with a start frame (a 4:3 photo for 9:16 Reels); the saved prompt is never changed
            extra["ratio"] = params["ratio"]
        units = mc.video_units(spec, params.get("duration")) or 1
        if units > 1:
            return await self._mux_trend_audio(params, await self._long_video(job, spec, q, job["prompt"], extra, units))
        muted = params.get("audio") is False or (bool(params.get("trend")) and getattr(spec, "audio_toggle", False))   # a trend's sound is muxed afterwards; muted only where sound is free
        sound = {"audio": not muted} if spec.audio else {}  # priced with audio, so audio is requested (never an unpriced extra); only a free-sound model may be muted
        call = lambda: self._call(self.backend.video, q.model, job["prompt"], spec.duration, spec.resolution,
                                  on_request=self._remember(job), resume=job.get("provider_task_id") or None, **sound, **extra)
        bridged = Decimal(0)
        try:
            out = await call()
        except AIError as error:
            if isinstance(error, UnknownOutcome) or not self._real_person_refusal(q, error, extra):
                raise
            bridged = await self._bridge_real_person(extra)   # one retry with Seedream re-rendered photos; a repeated refusal -> ERROR_REAL_PERSON
            out = await call()
        reported = getattr(out, "api_usd", None)
        if bridged:   # the extra Seedream call is a real cost of this job: it goes into api_usd (margin_watchdog) next to the video
            reported = Decimal(str(reported if reported else q.api_usd)) + bridged
        return await self._mux_trend_audio(params, self._media(out.data, "video/mp4", out.filename, q, reported, await self.actual_credits(spec, q, reported)))

    @staticmethod
    def _real_person_refusal(q, error, extra):
        """Seedance 400 «may contain real person» and there is a photo to re-render (start / end frame or ref_image)."""
        if not str(getattr(q, "model", "")).startswith("bytedance/seedance") or not _REAL_PERSON_RE.search(f"{error} {getattr(error, 'raw', '')}"):
            return False
        return bool(extra.get("first_frame") or extra.get("last_frame") or any(role == "ref_image" for role, _ in extra.get("references") or ()))

    async def _bridge_real_person(self, extra):
        """Re-render every photo of the request with Seedream (OpenRouter) and put the UNMODIFIED result in its place; -> USD spent."""
        spent = Decimal(0)

        async def one(photo):
            nonlocal spent
            data, mime = photo[0], photo[1]
            bridged = await self.backend.real_person_bridge(data, mime)
            spent += Decimal(str(bridged[3]))
            return tuple(bridged[:3])
        try:
            for key in ("first_frame", "last_frame"):
                if extra.get(key):
                    extra[key] = await one(extra[key])
            if extra.get("references"):
                extra["references"] = [(role, await one(value)) if role == "ref_image" else (role, value) for role, value in extra["references"]]
        except AIError as error:
            log.warning("real-person bridge failed: %s", error)
            raise AIError("may contain real person") from None   # the original refusal stands -> ERROR_REAL_PERSON, full refund
        return spent

    async def _mux_trend_audio(self, params, result):
        """A video made from a trend card that has an audio track: the track replaces the clip's sound. Best effort - the video is already paid
        for, so ANY failure (no track, no ffmpeg, bad file) delivers the plain video unchanged."""
        if not params.get("trend") and not params.get("keep_ref_audio"):
            return result
        work = None
        try:
            row = await self.db.get_site_trend(int(params["trend"])) if params.get("trend") else {"enabled": True, "audio_key": None}   # «Сохранить звук»: only the reference clip's own track
            files = (result.get("stored") or {}).get("files") or []
            fallback = params.get("_ref_audio")   # the reference clip's own track, used when the card has no separate audio file
            if not row or not row.get("enabled") or not (row.get("audio_key") or fallback) or not files or not str(files[0].get("mime", "")).startswith("video/"):
                return result
            audio = ResultStorage(os.path.join(self.storage.root, "site")).path(row["audio_key"]) if row.get("audio_key") else fallback
            video = self.storage.path(files[0]["key"])
            if not audio or not video or not os.path.isfile(audio) or not os.path.isfile(video):
                return result
            work = tempfile.mkdtemp(prefix="gs-trendmux-")
            out = os.path.join(work, "out.mp4")
            await asyncio.wait_for(video_stitch.mux_audio(video, audio, out), STITCH_TIMEOUT)
            with open(out, "rb") as fh:
                data = fh.read()
            if not data:
                return result
            old_key = files[0]["key"]
            files[0]["key"] = self._store(data, "video/mp4")
            self.storage.delete(old_key)
        except Exception:
            log.warning("trend audio was not muxed; the plain video is delivered", exc_info=True)
        finally:
            if work:
                shutil.rmtree(work, ignore_errors=True)
        return result

    async def _extract_ref_audio(self, params, work):
        """Best effort: the reference clip's sound goes to params['_ref_audio'] (a file in `work`), or nothing if it has none / ffmpeg fails."""
        if params.get("keep_ref_audio"):   # a reference recording wins over the clip's own sound; it is muxed afterwards and never sent upstream
            for item in params.get("refs") or []:
                if item.get("role") == "ref_audio":
                    path = self.storage.path(item["key"])
                    if path and os.path.isfile(path):
                        params["_ref_audio"] = path
                        return
        for item in params.get("refs") or []:
            if item.get("role") != "ref_video":
                continue
            path = self.storage.path(item["key"])
            if not path or not os.path.isfile(path):
                continue
            try:
                out = await asyncio.wait_for(video_stitch.extract_audio(path, os.path.join(work, "ref.m4a")), STITCH_TIMEOUT)
            except Exception:
                log.warning("reference audio was not extracted", exc_info=True)
                return
            if out:
                params["_ref_audio"] = out
            return

    async def _strip_ref_audio(self, params, spec):
        """A muted request (audio=False, a model without sound) or a trend job (its own track is muxed later) must not send the reference clip's
        music: the provider rejects copyrighted audio even when no sound is requested. Fails closed: if the clip cannot be stripped the job fails (full refund) instead of sending the music upstream."""
        if not (params.get("audio") is False or not getattr(spec, "audio", True) or params.get("trend") or params.get("keep_ref_audio")):
            return
        for item in params.get("refs") or []:
            if item.get("role") != "ref_video":
                continue
            path = self.storage.path(item["key"])
            if not path or not os.path.isfile(path):
                continue
            work = tempfile.mkdtemp(prefix="gs-refstrip-")
            try:
                out = await asyncio.wait_for(video_stitch.strip_audio(path, os.path.join(work, "silent.mp4")), STITCH_TIMEOUT)
                await asyncio.to_thread(shutil.copyfile, out, path)   # same key: cleanup and resume keep working
            except Exception as exc:
                log.warning("reference audio was not stripped; the job fails and is refunded", exc_info=True)
                raise AIError("Не удалось подготовить референс-видео. Монеты возвращены.") from exc
            finally:
                shutil.rmtree(work, ignore_errors=True)

    def _reference_links(self, params, spec=None):
        """[(role, value)] of a video's reference media for the provider: the photo as bytes (data URL), a clip / recording as a signed 15-minute
        link (the file is deleted when the job ends). A vanished file or a missing signing secret fails the job: the reservation goes back."""
        out = []
        for item in params.get("refs") or []:
            role = item.get("role")
            if role == "ref_audio" and params.get("keep_ref_audio"):
                continue   # «Сохранить звук»: the recording is muxed onto the result, not sent to the provider
            if role == "ref_image" and getattr(spec, "model", None) not in (mc.V2V_MODEL, mc.MOTION_MODEL, mc.OMNI_MODEL):
                data = self.storage.read(item["key"])
                if data is None:
                    raise AIError("Референс недоступен.")
                out.append((role, (data, item["mime"])))
            elif role in ("ref_image", "ref_video", "ref_audio"):   # video-to-video: fal fetches the optional photo by link too
                link = signed_input.url(item["key"])
                if not link:
                    raise AIError("Сервис временно недоступен.")
                out.append((role, link))
        return out

    def _remember(self, job):
        return lambda rid: self.db.set_provider_task(job["id"], rid)

    async def _provide_text(self, job, spec, q, params):
        extra = {"continue_last": True} if params.get("continue") else {}  # only a real continuation passes the flag
        pinned = params.get("quote") or {}
        wanted = {"budget": int(pinned.get("ceiling") or 0) or None, "by_balance": bool(pinned.get("by_balance")) or None,
                  "docs": params.get("docs") or None, "role_prompt": (params.get("role") or {}).get("prompt") or None,
                  "reasoning": (params.get("reasoning") if isinstance(params.get("reasoning"), str) else "low") if params.get("reasoning") else None, "length": params.get("length") or None}
        photos = self._read_inputs(params, "Фото недоступно.") if getattr(spec, "vision", False) else []
        wanted["images"] = photos or None
        parameters = inspect.signature(self.backend.text).parameters
        wide = any(p.kind is p.VAR_KEYWORD for p in parameters.values())
        extra.update({k: v for k, v in wanted.items() if v is not None and (wide or k in parameters)})
        key = None
        if "on_explanation" in parameters and job.get("id"):
            key = (job["user_id"], str(job["id"]))
            def preview(value):
                self.live_explanations[key] = value[:20000]
            extra["on_explanation"] = preview
        if "on_text" in parameters and key is None and job.get("id"):
            key = (job["user_id"], str(job["id"]))
        if "on_text" in parameters and key is not None:
            def visible(value):
                self.live_texts[key] = value[:60000]
            extra["on_text"] = visible
        try:
            text, usd, estimated, final, *rest = await self.backend.text(job["user_id"], spec, q, job["prompt"], **extra)
        finally:
            if key is not None:
                self.live_explanations.pop(key, None)
                self.live_texts.pop(key, None)
        meta = rest[0] if rest and isinstance(rest[0], dict) else {}
        ceiling = int((params.get("quote") or {}).get("ceiling") or 0)
        if ceiling:
            final = min(final, ceiling)  # a text answer is never charged above the ceiling the user was shown
        stored = {"text": text, "final": final}
        if meta.get("reasoning"):
            stored["reasoning"] = str(meta["reasoning"])[:20000]
        if meta.get("truncated"):
            stored["truncated"] = True
        stored["stop_reason"] = meta.get("stop_reason") or ("budget_cap" if meta.get("truncated") else "completed")
        return {"stored": stored, "usd": usd, "estimated": estimated, "model": q.model}

    @staticmethod
    def _cap(job, credits):
        """Never settle above what was reserved for this job (the price may have moved since submit)."""
        return min(credits, int(job["reserved_paid"]) + int(job["reserved_bonus"]))

    async def _batch(self, job, q, count, make):
        """`count` (1..4) images of one model, one durable subjob row each. Every image is stored on disk and its row is
        written the moment it arrives (cost, provider request id), so a timeout or a restart never loses a finished image.
        Reserved for all, charged only for the finished ones (the capture returns the rest); nothing finished -> full refund.
        An image whose call started but never finished (restart) has an unknown outcome: it is NOT re-sent and NOT charged."""
        await self.db.subjobs_init(job["id"], count)
        await self.db.subjobs_abandon_started(job["id"])  # leftovers of a previous process
        todo = [r["idx"] for r in await self.db.subjobs(job["id"]) if r["status"] == "pending"]

        async def one(idx):
            if not await self.db.subjob_start(job["id"], idx):
                return
            try:
                async with self._api_slots:
                    out = await make()
                mime = self._sniff(out.data, "image/png")
                key = self.storage.save(out.data, mime)
                reported = getattr(out, "api_usd", None)
                await self.db.subjob_done(job["id"], idx, key=key, mime=mime, filename=getattr(out, "filename", None),
                                          api_usd=reported or q.api_usd, estimated=not reported,
                                          request_id=getattr(out, "request_id", None))
            except asyncio.CancelledError:
                raise
            except BaseException as error:
                await self.db.subjob_failed(job["id"], idx, type(error).__name__)
                raise

        tasks = [asyncio.create_task(one(i)) for i in todo]
        failure = None
        if tasks:
            try:
                done, pending = await asyncio.wait(tasks, timeout=BATCH_TIMEOUT)
            except asyncio.CancelledError:  # shutdown: nothing may keep calling the paid provider in the background
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
                raise
            for task in pending:  # a slow image is given up: the others are kept (it stays unfinished and is not charged)
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
            for task in pending:
                log.warning("web batch: an image timed out")
            for task in done:
                if task.cancelled():
                    continue
                error = task.exception()
                if isinstance(error, AIError) and failure is None:
                    failure = error
        rows = [r for r in await self.db.subjobs(job["id"]) if r["status"] == "done"]
        if not rows:
            raise failure or AIError("batch failed")
        if len(rows) < count:
            log.warning("web batch: %s of %s photos finished", len(rows), count)
        files = [{"key": r["storage_key"], "mime": r["mime"], "name": r["filename"]} for r in rows]
        usd = sum(Decimal(str(r["api_usd"] or q.api_usd)) for r in rows)
        estimated = any(r["usd_estimated"] for r in rows)
        return {"stored": {"files": files, "final": self._cap(job, q.credits * len(rows))}, "usd": usd, "estimated": estimated, "model": q.model}

    async def _check_segment(self, key):
        """ffprobe a stored segment: a real video stream and a sane duration, or the file is removed and the segment is not charged."""
        path = self.storage.path(key)
        try:
            info = await video_stitch.probe(path)
        except video_stitch.StitchError:
            self.storage.delete(key)
            raise AIError("bad video segment") from None
        if not info.get("video") or info.get("duration", 0) < MIN_SEGMENT_SECONDS:
            self.storage.delete(key)
            raise AIError("bad video segment")
        return info

    async def _long_video(self, job, spec, q, prompt, extra, units):
        """20/30/60 s = 2/3/6 chained 10 s segments: the last frame of a segment starts the next one, ffmpeg joins the result.
        Every finished segment is a file on disk plus a row in generation_jobs.progress (cost, provider request id): after a restart
        the chain continues with the next segment, never repeating a finished one. A definite failure after >=1 finished segment
        delivers the finished part and charges only for it; an unknown outcome or a failed ffmpeg join is kept and retried later."""
        progress = [dict(p) for p in (job.get("progress") or []) if isinstance(p, dict)]
        segments = sorted((p for p in progress if p.get("key")), key=lambda p: p["i"])
        valid = []
        for number, item in enumerate(segments):
            path = self.storage.path(item["key"])
            if item["i"] != number or not path or not os.path.isfile(path):
                break
            valid.append(item)
        stopped = next((p["stopped"] for p in progress if "stopped" in p), None)
        degrade = bool(job.get("_degrade"))
        target = len(valid) if degrade and valid else min(units, stopped or units)
        progress = valid + [p for p in progress if "stopped" in p or (not p.get("key") and p.get("i") == len(valid))]
        error = None

        async def save():
            await self.db.save_progress(job["id"], progress)

        for index in range(len(valid), target):
            pending = next((p for p in progress if p.get("i") == index and not p.get("key")), None)

            async def remember(request_id, index=index):
                progress[:] = [p for p in progress if p.get("i") != index or p.get("key")] + [{"i": index, "request_id": request_id}]
                await save()
                await self.db.set_provider_task(job["id"], request_id)
            try:
                if index:
                    extra = {"first_frame": await video_stitch.last_frame_file(self.storage.path(valid[-1]["key"]))}
                out = await asyncio.wait_for(self._call(self.backend.video, q.model, prompt, spec.duration, spec.resolution,
                                                        on_request=remember, resume=(pending or {}).get("request_id"), **extra),
                                             JOB_TIMEOUTS["video"])
                reported = getattr(out, "api_usd", None)
                key = self._store(out.data, "video/mp4")  # straight to disk: the bytes are released before the next segment
                del out
                info = await self._check_segment(key)
                entry = {"i": index, "key": key, "usd": float(reported or q.api_usd), "est": not reported,
                         "seconds": round(info["duration"], 2), "audio": info["audio"],
                         "request_id": (pending or {}).get("request_id")}
                valid.append(entry)
                progress[:] = [p for p in progress if p.get("i") != index] + [entry]
                await save()
            except (UnknownOutcome, asyncio.TimeoutError, asyncio.CancelledError):
                raise  # unknown outcome: reconciliation; finished segments stay on disk and in PostgreSQL
            except Exception as caught:  # a definite failure of a segment (or its frame extraction)
                error = caught
                log.warning("long video stopped at segment %s of %s: %s", index + 1, units, type(caught).__name__)
                break
        if not valid:
            raise error if isinstance(error, AIError) else AIError("video failed")
        done = len(valid)
        if error is not None and not any("stopped" in p for p in progress):
            progress.append({"stopped": done})  # the chain is over: a restart must not generate the missing segments
            await save()
        usd = sum(p.get("usd") or 0 for p in valid)
        estimated = any(p.get("est") for p in valid)
        segments_keys = [p["key"] for p in valid]
        if done == 1:
            key, segments_keys = valid[0]["key"], []
        else:
            key, tmp = self.storage.new_target("video/mp4")
            try:
                await video_stitch.concat_files([self.storage.path(k) for k in segments_keys], tmp)
                self.storage.commit(key, tmp)
            except Exception:
                try:
                    os.remove(tmp)
                except OSError:
                    pass
                if not degrade:
                    log.warning("long video join failed; %s finished segments are kept for a retry without the AI", done)
                    raise StitchPending() from None
                log.warning("long video join still failing; delivering the first segment")
                key, done, segments_keys = valid[0]["key"], 1, [k for k in segments_keys[1:]]
        seconds = round(sum(p.get("seconds") or 0 for p in valid[:done]), 2)
        stored = {"files": [{"key": key, "mime": "video/mp4", "name": "video.mp4"}], "final": self._cap(job, q.credits * done), "seconds": seconds}
        return {"stored": stored, "usd": usd, "estimated": estimated, "model": q.model, "segments": segments_keys}

    def _store(self, data, mime):
        """Private storage key for provider bytes, or for a download already spooled on disk (moved, never loaded into RAM)."""
        if isinstance(data, Spooled):
            return self.storage.adopt(data, mime)
        return self.storage.save(data, mime)

    @staticmethod
    async def actual_credits(spec, q, reported_usd, refs=0) -> int:
        """Coins for ONE media / audio output. `q.credits` (the hold) unless the provider reported its real USD cost for it: then the
        category's live formula (CBR + margin, a hidden provider discount still withheld) prices that figure, never above the hold, so
        a cheaper run refunds the difference and nothing can be overcharged. Absent / zero / invalid cost -> the quoted price."""
        try:
            usd = Decimal(str(reported_usd)) if reported_usd is not None else Decimal(0)
        except ArithmeticError:
            usd = Decimal(0)
        if not usd.is_finite() or usd <= 0 or spec.kind == "text":
            return q.credits
        try:
            import provider_prices
            cbr = await mc.get_usd_rub()
            usd = usd * provider_prices.charge_factor(spec.key)
            actual = fixed_price(usd, cbr, spec.category)
        except Exception:
            actual = None
        return q.credits if not actual else max(1, min(int(q.credits), int(actual)))

    def _media(self, data, mime, filename, q, reported_usd, final):
        mime = self._sniff(data, mime)
        if mime == "audio/wav" and filename.endswith(".mp3"):
            filename = filename[:-4] + ".wav"
        key = self._store(data, mime)
        usd = reported_usd or q.api_usd
        return {"stored": {"files": [{"key": key, "mime": mime, "name": filename}], "final": final},
                "usd": usd, "estimated": not reported_usd, "model": q.model}

    @staticmethod
    def _sniff(data, default):
        if isinstance(data, Spooled):
            data = data.head(16)
        if data[:8] == b"\x89PNG\r\n\x1a\n":
            return "image/png"
        if data[:3] == b"\xff\xd8\xff":
            return "image/jpeg"
        if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
            return "image/webp"
        if data[4:8] == b"ftyp":
            return "video/mp4"
        if data[:4] == b"RIFF" and data[8:12] == b"WAVE":
            return "audio/wav"
        return default

    BEFORE_SIDE = 768

    def _keep_before(self, spec, params, result):
        """Image-to-image: a small private copy of the FIRST photo reference (<=768 px, WEBP) stays with the result so an author's «Предложить в тренды»
        can show «До / После». It is stored like any result (same retention sweep) and is public only after a moderator approves the trend."""
        try:
            stored = result.get("stored")
            if isinstance(stored, dict) and stored.get("files") and getattr(spec, "kind", None) == "video":
                if (params.get("preset") or {}).get("operation") == vmodel_client.MULTIPLE:
                    return  # Local audio source only. Never retain the admin clip with a user result.
                # a video made from a reference clip (motion / v2v): keep a private copy so «Использовать со своим фото» can restore it; public only once approved
                clip = next((r for r in (params.get("refs") or []) if r.get("role") == "ref_video" and r.get("key")), None)
                data = self.storage.read(clip["key"]) if clip else None
                if data and len(data) <= 50 * 1024 * 1024:
                    stored["ref_video"] = {"key": self._store(data, "video/mp4"), "mime": "video/mp4", **({"seconds": clip["seconds"]} if clip.get("seconds") else {})}
                return
            inputs = [i for i in (params.get("inputs") or []) if i and str(i.get("mime", "")).startswith("image/")]
            if not isinstance(stored, dict) or not stored.get("files") or not inputs:
                return
            if getattr(spec, "kind", None) not in ("image", "edit") or spec.provider == "local":   # a cutout's input IS the result: no «До»
                return
            from PIL import Image
            import io

            def small(entry):
                data = self.storage.read(entry["key"])
                if not data:
                    return None
                with Image.open(io.BytesIO(data)) as im:
                    im = im.convert("RGB")
                    im.thumbnail((self.BEFORE_SIDE, self.BEFORE_SIDE))
                    out = io.BytesIO()
                    im.save(out, "WEBP", quality=82)
                return {"key": self._store(out.getvalue(), "image/webp"), "mime": "image/webp"}
            if len(inputs) >= 2:
                # 2+ references: the order is the user's, so nothing is published as «До» on its own. Small private copies of EVERY input stay with the
                # result (normal retention) only so the author can pick the public «Референс стиля» in the suggestion dialog; the rest stay private.
                copies = [small(i) for i in inputs[:4]]
                if all(copies):
                    stored["input_refs"] = copies
                return
            before = small(inputs[0])
            if before:
                stored["before"] = before
        except Exception:
            log.warning("before-reference copy skipped", exc_info=True)

    def _cleanup_inputs(self, params):
        self._drop_inputs([*params.get("inputs", []), *params.get("refs", [])])

    async def _deliver_copy(self, job, stored):
        # Only the worker that committed the terminal transition may send a copy.
        # Delivery failure cannot undo capture or send a finished job to reconciliation.
        tid = (job.get("params") or {}).get("telegram_id")
        if tid and self.telegram_delivery:
            try:
                await self.telegram_delivery(tid, job, stored, self.storage)
            except Exception:
                log.warning("Telegram copy unavailable for settled job %s", job["id"])

    async def _notify_done(self, job, label):
        """«Generation finished» row for the notification bell (idempotent per job); never allowed to affect the settlement."""
        try:
            created = job.get("created_at")
            if not isinstance(created, datetime.datetime):
                return
            if created.tzinfo is None:
                created = created.replace(tzinfo=datetime.timezone.utc)
            if (datetime.datetime.now(datetime.timezone.utc) - created).total_seconds() < 90:
                return
            is_chat = job["action"] == "text_request"
            await self.db.add_notification(job["user_id"], "generation_done",
                                           "Ответ готов" if is_chat else "Генерация завершена",
                                           label, "#chat" if is_chat else "#library", ref=str(job["id"]))
        except Exception:
            log.warning("generation notification was not saved", exc_info=True)

    async def _save_answer(self, job, stored):
        """Commit the assistant message of a text job (idempotent per job); 3 attempts, then the error reaches _settle -> reconciliation retries it."""
        last = None
        for attempt in range(3):
            try:
                return await self.db.save_assistant_message(job["user_id"], job["id"], job["prompt"], stored["text"], model_slot=job["model_slot"],
                                                            reasoning=stored.get("reasoning"))
            except asyncio.CancelledError:
                raise
            except Exception as caught:
                last = caught
                await asyncio.sleep(0.5 * (attempt + 1))
        log.error("web chat answer did not commit (%s): the job goes to reconciliation", type(last).__name__)
        raise last

    async def _settle(self, job, stored, api=None):
        """Persist the outcome, then capture + 'succeeded' atomically. A failure here leaves a reconciliation job whose
        stored result is settled again later; the provider is never called twice."""
        label = self.label(mc.ALL.get(job["model_slot"]) or mc.TEXT_BY_KEY.get(job["model_slot"]) or mc.EDIT_TIERS.get(job["model_slot"]),
                           {"action": job["action"], "edit_preset": (job["params"] or {}).get("edit_preset"),
                            "count": (job["params"] or {}).get("count"), "duration": (job["params"] or {}).get("duration")})
        paid_only = (not (job.get("params") or {}).get("bonus_media")) if job["action"] != "text_request" else mc.TEXT_BY_KEY[job["model_slot"]].paid_only
        held = int(job.get("reserved_paid") or 0) + int(job.get("reserved_bonus") or 0)
        if held and isinstance(stored.get("final"), int):
            stored["final"] = max(1, min(stored["final"], held))   # every kind of job: never settle above what the user was shown and reserved
        try:
            if api is not None:
                await self.db.save_job_result(job["id"], stored, api_usd=api["usd"], estimated=api["estimated"], actual_model=api["model"], provider_used=api.get("provider"), provider_fallback=api.get("fallback"))
            if job["action"] == "text_request" and stored.get("text") and not (job.get("params") or {}).get("silent"):
                await self._save_answer(job, stored)   # BEFORE the capture: a failure leaves the job in reconciliation, which settles it again (idempotent)
            charged = await self.db.finalize_job_success(job, stored["final"], label, paid_only=paid_only)
            if charged is not None:
                await self._notify_done(job, label)
                await self._deliver_copy(job, stored)
            return charged is not None
        except Exception:
            log.exception("web job settlement failed; reconciliation")
            await self.db.mark_reconciliation(job["id"], "settlement pending")
            return False
