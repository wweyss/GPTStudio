"""Kie.ai gateway (https://api.kie.ai): optional second provider for media and chat, and the Suno music backend.

* Enabled only when KIE_API_KEY (or the legacy SUNO_API_KEY) is set; the key goes only to KIE_BASE_URL and is never logged.
* Media jobs use the generic task API (POST /api/v1/jobs/createTask -> GET /api/v1/jobs/recordInfo). Which catalog model is
  served through which Kie model id is configured explicitly in KIE_MEDIA_MODELS (JSON {"<catalog key>": "<kie model id>"});
  nothing is routed to Kie that is not listed there (ids / payloads are not guessed).
* Kie result links expire after 14 days: every file is downloaded to OUR storage right after the task finishes and only
  bytes / spooled files are returned — a Kie URL is never stored or shown to the user.
* Downloads accept only public https hosts under the Kie / Suno CDN suffixes (SSRF guard), without redirects, with a size cap.
* Polling has a hard deadline; an accepted task that outlives it (or a polling outage / a 5xx inside HTTP 200) raises UnknownOutcome:
  the task may still finish and be charged to us, so the job goes to reconciliation instead of a blind refund (Reserve -> API ->
  Capture / Refund). A task Kie reports as failed is a plain AIError (refund). A POST whose outcome is unknown raises UnknownOutcome
  and is never re-sent.
"""
import asyncio
import json
import logging
import os
import re
import time
from urllib.parse import quote

import aiohttp

import fal_client
from ai_provider import AIError, TransientError, UnknownOutcome, proxy_url, public_https_url, with_retry

DEFAULT_BASE = "https://api.kie.ai"
MEDIA_HOSTS = ("kie.ai", "aiquickdraw.com", "redpandaai.co", "suno.ai", "suno.com")
TASK_PREFIX = "kie:"   # marks a saved provider task id as a Kie task (resume must never reach another provider)
TASK_ID = re.compile(r"[A-Za-z0-9_-]{6,80}")
MODEL_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]{1,80}")
RETRY_STATUSES = {429, 500, 502, 503, 504}
POLL_INTERVAL = 4.0
IMAGE_DEADLINE = 600.0       # photo tasks: 10 minutes
MEDIA_DEADLINE = 900.0       # hard cap for a media task (seconds); afterwards the reservation is refunded
CHAT_DEADLINE = 120
log = logging.getLogger(__name__)
FILE_TYPE_ERROR = "Неподдерживаемый формат файла. Загрузите фото в формате JPG/PNG и видео в формате MP4."


def _file_type_rejected(msg) -> bool:
    return "file type not supported" in str(msg or "").lower()


def api_key() -> str:
    return (os.getenv("KIE_API_KEY") or os.getenv("SUNO_API_KEY") or "").strip()


def enabled() -> bool:
    return bool(api_key())


def base_url() -> str:
    value = (os.getenv("KIE_BASE_URL") or os.getenv("SUNO_API_BASE_URL") or DEFAULT_BASE).strip().rstrip("/")
    return value if value.startswith("https://") else DEFAULT_BASE


def auth() -> dict:
    return {"Authorization": f"Bearer {api_key()}", "Content-Type": "application/json"}


def session(total):
    return aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=total, connect=10, sock_read=60), trust_env=False)


def media_hosts() -> tuple:
    extra = tuple(x.strip().lower().lstrip(".") for x in os.getenv("KIE_MEDIA_HOSTS", "").split(",") if x.strip())
    return MEDIA_HOSTS + extra


def safe_media_url(url) -> bool:
    return public_https_url(url, media_hosts())


def _load_map(name) -> dict:
    try:
        data = json.loads(os.getenv(name) or "{}")
    except ValueError:
        return {}
    if not isinstance(data, dict):
        return {}
    return {str(k): str(v) for k, v in data.items() if isinstance(v, str) and MODEL_ID.fullmatch(v)}


_db_routes: dict = {}   # admin-managed overlay {catalog key: kie model id} (app_settings), wins over the KIE_MEDIA_MODELS env


def set_db_routes(mapping) -> None:
    """Replace the admin overlay; only well-formed `<key>: <model id>` pairs are kept (the same MODEL_ID rule as the env map)."""
    global _db_routes
    _db_routes = {str(k): v for k, v in (mapping or {}).items() if isinstance(v, str) and MODEL_ID.fullmatch(v)} if isinstance(mapping, dict) else {}


def db_routes() -> dict:
    return dict(_db_routes)


# Kie.ai image models whose API ids and tariffs were CONFIRMED on the official Kie.ai pages (2026-12-18, text-to-image). They are the lowest layer
# of the route map (env and the admin's DB map win): Kie is a runtime twin / one-click choice for these slots, the default provider stays OpenRouter.
# Anything not listed here (Nano Banana 3 base route, ...) gets its Kie id only from the admin / env, never from a guess.
KNOWN_IMAGE_ROUTES = {
    "gpt_image": "gpt-image-2-text-to-image",              # kie.ai/gpt-image-2: 1K $0.03 · 2K $0.05 · 4K $0.08
    "grok_image": "grok-imagine-image-2-0/text-to-image",  # kie.ai/grok-imagine-image-2: $0.02 per image
    "gemini_image": "nano-banana-2",                       # kie.ai Nano Banana 2: 1K $0.04 · 2K $0.06 · 4K $0.09
    "banana3": "nano-banana-3",                            # kie.ai/nano-banana-3: 1K $0.02 · 2K $0.03 · 4K $0.045 (8K $0.09 is not sold)
    "banana_pro": "nano-banana-pro",                       # kie.ai/nano-banana-pro 2026-12-19: 1K / 2K $0.09 (18 credits) · 4K $0.12 (24 credits); input: prompt, aspect_ratio, resolution, output_format
    "seedream55": "seedream/5-5-text-to-image",            # live /api/v1/models 2026-12-18: 1K / 1.5K $0.018 · 2K $0.0315 · 3K $0.071 (fal.ai: $0.03 at 1.5 MP)
}
# Verified Kie USD per output (kie.ai pricing pages, 2026-12-18): tier -> USD. The cheapest tier is the reference price of the slot; "from" rows of
# the public price list never replace these figures (see provider_prices.parse_kie_pricing).
KNOWN_KIE_COSTS = {
    "gpt_image": {"1K": "0.03", "2K": "0.05", "4K": "0.08"},
    "grok_image": {"": "0.02"},
    "gemini_image": {"1K": "0.04", "2K": "0.06", "4K": "0.09"},
    "banana3": {"1K": "0.02", "2K": "0.03", "4K": "0.045"},
    "banana_pro": {"1K": "0.09", "2K": "0.09", "4K": "0.12"},
    "seedream55": {"1.5K": "0.018", "2K": "0.0315"},
}
# Kie-only slots (provider="kie" in the catalog), ids confirmed on the Kie.ai model pages 2026-12-18. The admin's Kie id (Admin -> Prices) overrides each.
KNOWN_KIE_ROUTES = {
    **{key: "kling-4.0/reference-to-video" for key in ("kling4omni_5", "kling4omni_10", "kling4omni_1080_5", "kling4omni_1080_10")},
    "kling45p_480": "kling-4.5-preview/text-to-video", "kling45p_5": "kling-4.5-preview/text-to-video", "kling45p_10": "kling-4.5-preview/text-to-video",
    "pixverse7_5": "pixverse-v7/text-to-video", "pixverse7_10": "pixverse-v7/text-to-video",
    **{f"pixverse7_{sec}_{tier}": "pixverse-v7/text-to-video" for sec in (5, 10) for tier in ("480", "1080", "2k")},
    "kling45p_480_10": "kling-4.5-preview/text-to-video",
    "kling26mc_720": "kling-2.6/motion-control", "kling26mc_1080": "kling-2.6/motion-control",   # kie.ai/kling-2-6 (2026-12-21): $0.06/s 720p, $0.09/s 1080p (observed 2026-12-25) by the driving clip's seconds
    "qwen_image3": "qwen3/text-to-image",     # kie.ai/qwen-image-3: ~$0.024 per output image (1K and 2K)
    "wan3_720": "wan/3-0-video", "wan3_1080": "wan/3-0-video",
    "wan3": "wan/3-0-video",                  # live /api/v1/models 2026-12-18: 480P $0.04/s · 720P $0.08/s · 1080P $0.16/s (OpenRouter slot: $0.25 for 5 s)
    "gpt_image25": "gpt-image-2-5-sunburst-text-to-image",   # live /api/v1/models 2026-12-18: 1K $0.03 · 2K $0.05 · 4K $0.08 (we request 1K)
    "ideogram3": "ideogram/v3-text-to-image",   # live /api/v1/models 2026-12-18: TURBO $0.0175 · BALANCED $0.035 · QUALITY $0.05 (we request BALANCED)
    "edit_upscale": "kie/image-upscale",      # kie.ai/image-upscaler: 2K $0.0075 · 4K $0.02 · 8K $0.06 by OUTPUT size
}
QWEN_RATIOS = {"1:1": "1:1", "3:2": "3:2", "2:3": "2:3", "4:3": "4:3", "3:4": "3:4", "16:9": "16:9", "9:16": "9:16", "21:9": "21:9", "4:5": "3:4", "5:4": "4:3"}
VIDEO_RATIO = "16:9"
SEEDREAM_RATIOS = {"1:1": "1:1", "4:3": "4:3", "3:4": "3:4", "16:9": "16:9", "9:16": "9:16", "2:3": "2:3", "3:2": "3:2", "21:9": "21:9", "4:5": "3:4", "5:4": "4:3"}


def motion_payload(prompt, resolution, image_url, video_url) -> dict:
    """`kling-2.6/motion-control` input (kie.ai/kling-2-6, 2026-12-21): `input_urls` = [the character photo], `video_urls` = [the driving clip, 3-30 s],
    `character_orientation` video|image (the clip's orientation is kept) and `mode` 720p|1080p. Both files are signed 15-minute links; the prompt is optional."""
    if not (isinstance(image_url, str) and image_url.startswith("https://") and isinstance(video_url, str) and video_url.startswith("https://")):
        raise AIError("Нужны фото персонажа и видео с движением.")
    payload = {"input_urls": [image_url], "video_urls": [video_url], "character_orientation": "video", "mode": resolution if resolution in ("720p", "1080p") else "720p"}
    if prompt:
        payload["prompt"] = prompt
    return payload


def omni_payload(prompt, duration, resolution, image_url=None, video_url=None, ratio=None) -> dict:
    """`kling-4.0/reference-to-video` input (docs.kie.ai, 2026-12-22): signed links in `image_urls` / `video_urls`, mentioned in the prompt as
    @image_1 / @video_1 (added when the user did not write them). Without `aspect_ratio` the shape follows the materials."""
    payload = {"prompt": prompt, "duration": int(duration), "resolution": resolution or "720p"}
    for url, field, mention in ((image_url, "image_urls", "@image_1"), (video_url, "video_urls", "@video_1")):
        if url:
            payload[field] = [url]
            if mention not in payload["prompt"]:
                payload["prompt"] += " " + mention
    if video_url:
        payload["keep_original_sound"] = True
    if ratio:
        payload["aspect_ratio"] = ratio
    return payload


def video_payload(kie_id, prompt, duration, resolution, audio=False, ratio=None) -> dict:
    """Text-to-video `input` of a Kie model per its documented schema. Kling 4.5 Preview: `resolution` + whole-second `duration` (audio is always on);
    PixVerse V7: `quality` + `aspect_ratio` + `generate_audio_switch`. Any other id keeps the generic fields."""
    kid = str(kie_id or "")
    if kid.startswith("kling-4.5"):
        payload = {"prompt": prompt, "duration": int(duration), "aspect_ratio": ratio or "auto"}
        if resolution:
            payload["resolution"] = resolution
        return payload
    if kid.startswith("wan/3-0"):   # Wan 3.0 Video: UPPERCASE resolution, integer duration, `audio` switch (default on, so it is always sent explicitly)
        return {"prompt": prompt, "duration": int(duration), "resolution": (resolution or "480p").upper(), "aspect_ratio": ratio or "16:9", "audio": bool(audio)}
    if kid.startswith("pixverse-v7"):
        return {"prompt": prompt, "duration": int(duration), "quality": resolution or "720p", "aspect_ratio": ratio or VIDEO_RATIO, "generate_audio_switch": bool(audio)}
    payload = {"prompt": prompt, "duration": str(duration)}
    if resolution:
        payload["resolution"] = resolution
    if audio:
        payload["generate_audio"] = True
    return payload


def upscale_payload(image_url, factor=2) -> dict:
    """`kie/image-upscale` input: a public (signed, short-lived) image URL and the factor as a string: "1" / "2" / "4" / "8" (live schema)."""
    return {"image_url": image_url, "upscale_factor": str(int(factor))}


GPT_IMAGE_RATIOS = ("1:1", "3:2", "2:3", "4:3", "3:4", "5:4", "4:5", "16:9", "9:16", "2:1", "1:2", "3:1", "1:3", "21:9", "9:21")
GROK_IMAGE_RATIOS = {"1:1": "1:1", "2:3": "2:3", "3:2": "3:2", "16:9": "16:9", "9:16": "9:16", "4:5": "2:3", "3:4": "2:3", "4:3": "3:2"}  # nearest supported
STD_IMAGE_RATIOS = ("1:1", "4:5", "3:4", "4:3", "16:9", "9:16")


SUNBURST_RATIOS = ("auto", "1:1", "3:2", "2:3", "4:3", "3:4", "16:9", "9:16", "21:9", "27:16", "16:27", "9:8", "8:9")   # live schema of gpt-image-2-5-sunburst
IDEOGRAM_SIZES = {"1:1": "square_hd", "4:3": "landscape_4_3", "3:4": "portrait_4_3", "16:9": "landscape_16_9", "9:16": "portrait_16_9",
                  "3:2": "landscape_4_3", "2:3": "portrait_4_3", "4:5": "portrait_4_3", "5:4": "landscape_4_3"}   # nearest supported (live schema image_size enum)


def image_payload(kie_id, prompt, ratio="auto", resolution="") -> dict:
    """Text-to-image `input` of a Kie model, per its documented schema (the field sets differ: Nano Banana takes output_format, GPT Image takes
    `auto` ratios and a resolution, Grok takes only a prompt and one of five ratios)."""
    kie_id = str(kie_id or "")
    if kie_id.startswith("seedream/5-5"):   # aspect_ratio is REQUIRED and the default size is the dearer 2K: ask the priced 1.5K tier explicitly
        return {"prompt": prompt, "aspect_ratio": SEEDREAM_RATIOS.get(ratio, "1:1"), "size": "1.5K", "output_format": "png"}
    if kie_id.startswith("qwen3/"):
        return {"prompt": prompt, "image_size": QWEN_RATIOS.get(ratio, "1:1"), "resolution": "1K", "output_format": "png"}
    if kie_id.startswith("grok-imagine"):
        return {"prompt": prompt, "aspect_ratio": GROK_IMAGE_RATIOS.get(ratio, "1:1")}
    if kie_id.startswith("ideogram/v3"):
        return {"prompt": prompt, "rendering_speed": "BALANCED", "style": "AUTO", "image_size": IDEOGRAM_SIZES.get(ratio, "square_hd")}
    if kie_id.startswith("gpt-image-2-5-"):
        return {"prompt": prompt, "aspect_ratio": ratio if ratio in SUNBURST_RATIOS else "auto", "resolution": "1K"}
    if kie_id.startswith("gpt-image"):
        return {"prompt": prompt, "aspect_ratio": ratio if ratio in GPT_IMAGE_RATIOS else "auto", "resolution": resolution or "1K"}
    if "seedream" in kie_id:   # operator-set id (admin / KIE_MEDIA_MODELS): the minimal prompt + ratio body; tiers are not sent (the schema is not confirmed)
        return {"prompt": prompt, **({"aspect_ratio": ratio} if ratio in STD_IMAGE_RATIOS else {})}
    payload = {"prompt": prompt, "output_format": "png"}
    if resolution:
        payload["resolution"] = resolution   # the tier that was priced (Kie: 1K / 2K / 4K)
    if ratio in STD_IMAGE_RATIOS:
        payload["aspect_ratio"] = ratio
    return payload


def configured_routes() -> dict:
    """Routes set by the operator (env map overlaid by the admin's DB map), without the built-in confirmed defaults."""
    return {**_load_map("KIE_MEDIA_MODELS"), **_db_routes}


def media_routes() -> dict:
    """Effective {catalog key: kie model id}: the confirmed image defaults, overlaid by the env map, overlaid by the admin's DB map."""
    return {**KNOWN_IMAGE_ROUTES, **KNOWN_KIE_ROUTES, **configured_routes()}


def media_route(catalog_key: str):
    """Kie model id for a catalog key (admin DB map, then KIE_MEDIA_MODELS), or None when Kie is off / the model is not routed through it."""
    return media_routes().get(catalog_key) if enabled() else None


def chat_route(model: str):
    """Kie chat model for an OpenRouter model id (KIE_CHAT_ROUTES), or None."""
    return _load_map("KIE_CHAT_ROUTES").get(model) if enabled() else None


async def download(sess, url, label, *, to_disk=False):
    """Copy a Kie file onto this server at once (links live 14 days). Refuses hosts outside the Kie / Suno CDNs."""
    if not safe_media_url(url):
        log.warning("kie download refused: host is not allowed")
        raise AIError(f"Сервис не вернул {label}. Попробуйте позже.")
    return await fal_client._download(sess, url, label, to_disk=to_disk)


CREDITS_ALERT_EVERY = 1800   # one loud log line per 30 minutes while the Kie balance is empty
_credits = {"at": 0.0, "logged": 0.0}


def credits_exhausted_at() -> float:
    """Unix time of the last Kie `402 insufficient credits` answer (0.0 = never since start): lets an admin screen show the state."""
    return _credits["at"]


def _safe_msg(value) -> str:
    """Kie's own message for the SERVER log only: whitespace collapsed, the API key removed, 200 characters at most."""
    text = " ".join(str(value or "").split())
    key = api_key()
    if key:
        text = text.replace(key, "***")
    return text[:200]


def _note_rejection(method, path, code, msg):
    log.warning("kie %s %s rejected: code=%s msg=%s", method, path.split("?")[0], code, _safe_msg(msg))
    if code == 402:
        now = time.time()
        _credits["at"] = now
        if now - _credits["logged"] >= CREDITS_ALERT_EVERY:   # Telegram stays reserved for top-ups / daily reports: the alert is an ERROR log line
            _credits["logged"] = now
            log.error("ALERT kie credits exhausted (code 402): top up the Kie.ai balance, Kie-routed generations are failing")


async def _json_request(sess, method, path, **kw):
    try:
        async with sess.request(method, base_url() + path, proxy=proxy_url(), headers=auth(), allow_redirects=False, **kw) as response:
            if response.status in (429, 455):
                raise TransientError("Сервис перегружен. Попробуйте позже.")
            if response.status in RETRY_STATUSES:
                raise (UnknownOutcome if method == "POST" else TransientError)("Сервис не подтвердил запрос.")
            if response.status != 200:
                _note_rejection(method, path, response.status, "")
                raise AIError("Сервис временно недоступен. Попробуйте позже." if response.status == 402 else "Сервис недоступен. Попробуйте позже.")
            payload = await response.json()
    except aiohttp.ClientConnectorError:
        raise TransientError("Не удалось связаться с сервисом. Попробуйте позже.") from None
    except (aiohttp.ClientError, TimeoutError):
        raise (UnknownOutcome if method == "POST" else TransientError)("Сервис не ответил.") from None
    if not isinstance(payload, dict):
        raise AIError("Сервис вернул некорректный ответ.")
    code = payload.get("code")
    if code in (429, 455):
        raise TransientError("Сервис перегружен. Попробуйте позже.")
    if code in RETRY_STATUSES:   # a server error INSIDE an HTTP 200: a task may exist and may still be charged
        raise (UnknownOutcome if method == "POST" else TransientError)("Сервис не подтвердил запрос.")
    if code is not None and code != 200:
        _note_rejection(method, path, code, payload.get("msg"))
        if code == 402:   # insufficient Kie credits: our balance problem, never the user's request
            raise AIError("Сервис временно недоступен. Попробуйте позже.")
        error = AIError(FILE_TYPE_ERROR if _file_type_rejected(payload.get("msg")) else "Сервис отклонил запрос.")
        error.status, error.raw = code, _safe_msg(payload.get("msg"))   # lets an image caller drop an optional field the schema rejects
        raise error
    return payload.get("data")


async def create_task(sess, model_id, payload) -> str:
    data = await _json_request(sess, "POST", "/api/v1/jobs/createTask", json={"model": model_id, "input": payload})
    task = data.get("taskId") if isinstance(data, dict) else None
    if not isinstance(task, str) or not TASK_ID.fullmatch(task):
        raise AIError("Не удалось запустить генерацию. Попробуйте позже.")
    return task


def result_urls(data) -> list:
    raw = (data or {}).get("resultJson")
    try:
        parsed = json.loads(raw) if isinstance(raw, str) else raw
    except ValueError:
        return []
    urls = (parsed or {}).get("resultUrls") if isinstance(parsed, dict) else None
    return [u for u in urls if isinstance(u, str)] if isinstance(urls, list) else []


class ResultUrls(list):
    """Result URLs of a finished task; `.api_usd` = the actual USD of the task (credits consumed x $0.005) when Kie reported it."""
    api_usd = None


async def wait_task(sess, task_id, deadline=MEDIA_DEADLINE, interval=POLL_INTERVAL, slot_key=None) -> list:
    """Poll until success -> result URLs. A task Kie reports as failed raises AIError (the caller refunds). An expired deadline or a
    polling outage raises UnknownOutcome: the accepted task may still finish and be charged to us, so it is never refunded blindly
    (the job goes to reconciliation, like fal.ai). The credits Kie reports as consumed are converted by provider_prices.kie_task_usd
    and become the observed live rate of the catalog SLOT `slot_key` (not of the shared Kie model id)."""
    waited, errors = 0.0, 0
    while True:
        try:
            data = await _json_request(sess, "GET", "/api/v1/jobs/recordInfo?taskId=" + quote(task_id, safe=""))
            errors = 0
        except TransientError:
            errors += 1
            if errors >= 10:
                raise UnknownOutcome("Сервис не отвечает. Задача может ещё выполняться.") from None
            data = None
        state = str((data or {}).get("state") or "").lower() if isinstance(data, dict) else ""
        if state == "success":
            urls = result_urls(data)
            if not urls:
                raise AIError("Сервис не вернул файл. Попробуйте позже.")
            found = ResultUrls(urls)
            try:
                import provider_prices
                found.api_usd = provider_prices.kie_task_usd(data)
                if found.api_usd and slot_key:
                    provider_prices.record_kie_usd(slot_key, found.api_usd)
            except Exception:
                log.warning("kie task cost was not recorded")
            return found
        if state == "fail":
            raise AIError(FILE_TYPE_ERROR if _file_type_rejected(data.get("failMsg")) else "Не удалось выполнить генерацию. Попробуйте позже.")
        if waited >= deadline:
            raise UnknownOutcome("Генерация занимает больше обычного.")
        await asyncio.sleep(interval)
        waited += interval


async def run_media(catalog_key, payload, label, *, deadline=MEDIA_DEADLINE, interval=POLL_INTERVAL, to_disk=False, usd_out=None,
                    on_request=None, resume=None):
    """Generic Kie media task -> downloaded file (bytes or Spooled). Raises AIError when the model is not routed / on any failure.
    `usd_out` (a list) receives the actual USD of the task so the caller can store it in ledger.api_usd.
    `on_request` (async) receives the new task id right after createTask, so the job can persist it; `resume` is a saved task id:
    nothing is created again, the existing task is polled."""
    model_id = media_route(catalog_key)
    if not model_id:
        raise AIError("Сервис временно недоступен.")
    try:
        async with session(deadline + 120) as sess:
            if resume and TASK_ID.fullmatch(str(resume)):
                task = str(resume)
            else:
                payload = dict(payload)
                for attempt in range(fal_client.MAX_FIELD_DROPS + 1):
                    try:
                        task = await create_task(sess, model_id, payload)
                        break
                    except AIError as exc:   # validation rejection of an IMAGE task (nothing was created): retry without the named optional field
                        dropped = fal_client.drop_rejected_field(payload, getattr(exc, "raw", "")) if (
                            label == "изображение" and getattr(exc, "status", None) in (400, 422) and attempt < fal_client.MAX_FIELD_DROPS) else None
                        if not dropped:
                            raise
                        log.warning("kie %s rejected optional field %r: retrying without it", catalog_key, dropped)
                if on_request is not None:
                    await on_request(task)
            urls = await wait_task(sess, task, deadline, interval, slot_key=catalog_key)
            if usd_out is not None and getattr(urls, "api_usd", None):
                usd_out.append(urls.api_usd)
            return await with_retry(lambda: download(sess, urls[0], label, to_disk=to_disk), attempts=2)
    except (aiohttp.ClientError, TimeoutError):
        raise UnknownOutcome("Не удалось выполнить генерацию. Попробуйте позже.") from None
