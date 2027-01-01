"""fal.ai Queue API client: submit -> poll status -> fetch result -> download the file.

Used for ACE-Step music and Kling video. Enabled only when FAL_KEY is set; without it every call raises FalUnavailable
(a safe Russian message) and the app keeps working. Requests go through the same explicit Xray proxy (HTTPS_PROXY) as all
other external AI traffic, with timeouts and retries; the key is only ever sent to queue.fal.run and never logged.
Any failure raises AIError, so the caller (Reserve -> API -> Capture/Refund) always returns the reservation.
"""
import asyncio
import logging
import os
import re
import shutil
import tempfile
from dataclasses import dataclass
from decimal import Decimal
from urllib.parse import urlsplit

import aiohttp

from spool import Spooled
from ai_provider import AIError, TransientError, UnknownOutcome, compress_reference, proxy_url, public_https_url, with_retry

QUEUE_URL = "https://queue.fal.run"
QUEUE_HOST = "queue.fal.run"
MAX_FILE = 49 * 1024 * 1024
IMAGE_DEADLINE = MUSIC_DEADLINE = 600.0   # photo / music / voice: 10 minutes
DEADLINE = 1800.0       # seconds a live queue job is awaited (no earlier give-up, no time-based refund)
POLL_INTERVAL = 3.0
MAX_POLL_ERRORS = 15    # consecutive transient status failures tolerated ...
POLL_ERROR_GRACE = 600.0  # ... AND only after the status has been failing for this long (15 quick 5xx used to give up in ~45 s)
RETRY_STATUSES = {429, 500, 502, 503, 504}
UNAVAILABLE = "Модели fal.ai временно недоступны. Попробуйте позже."
ENDPOINT = re.compile(r"[a-z0-9][a-z0-9._-]*(/[a-z0-9][a-z0-9._-]*){1,5}")
REQUEST_ID = re.compile(r"[A-Za-z0-9_-]{6,80}")
log = logging.getLogger(__name__)


class FalUnavailable(AIError):
    """FAL_KEY is not configured: fal.ai models are temporarily unavailable."""


def api_key() -> str:
    return os.getenv("FAL_KEY", "").strip()


def enabled() -> bool:
    return bool(api_key())


def _session(total):
    # trust_env=False: no implicit env proxies; the Xray proxy is passed explicitly per request.
    return aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=total, connect=10, sock_read=60), trust_env=False)


def _auth():
    return {"Authorization": f"Key {api_key()}"}


def _queue_url(value) -> str | None:
    """Only https URLs on queue.fal.run are trusted (the key is sent there)."""
    if isinstance(value, str):
        parts = urlsplit(value)
        if parts.scheme == "https" and parts.hostname == QUEUE_HOST and not parts.username:
            return value
    return None


def _fallback_urls(endpoint, request_id):
    # fal addresses status/result by "owner/app" even for sub-paths (e.g. fal-ai/kling-video/v2.1/...)
    app = "/".join(endpoint.split("/")[:2])
    base = f"{QUEUE_URL}/{app}/requests/{request_id}"
    return base + "/status", base


async def _submit(session, endpoint, body):
    """POST the paid job. Only an explicit refusal (429/503) or a failure to connect is retried; once the request may have
    reached fal (timeout, dropped connection, 500/502/504) the outcome is UNKNOWN and the POST is never repeated."""
    try:
        async with session.post(f"{QUEUE_URL}/{endpoint}", proxy=proxy_url(), headers=_auth(), json=body,
                                allow_redirects=False) as response:
            if response.status in (429, 503):
                raise TransientError("Сервис генерации перегружен. Попробуйте позже.")
            if response.status in RETRY_STATUSES:
                log.warning("fal submit HTTP %s endpoint=%s: outcome unknown", response.status, endpoint)
                raise UnknownOutcome("Сервис генерации не подтвердил запуск.")
            if response.status not in (200, 201, 202):
                detail = await _body_text(response, 600)   # 422 = validation ("Field required: reference_audio_url" ...) / content_policy_violation
                log.warning("fal submit HTTP %s endpoint=%s: %s", response.status, endpoint, detail)
                # the provider's reason goes to `raw` (classifier -> refund notice); never shown to users as-is
                raise _raw_error("Не удалось запустить генерацию. Попробуйте позже.", f"fal submit HTTP {response.status}: {detail}", response.status)
            job = await response.json()
    except aiohttp.ClientConnectorError:
        raise TransientError("Не удалось запустить генерацию. Попробуйте позже.") from None  # never connected: nothing was sent
    except (aiohttp.ClientError, TimeoutError) as exc:
        log.warning("fal submit endpoint=%s: outcome unknown (%s)", endpoint, type(exc).__name__)
        raise UnknownOutcome("Сервис генерации не подтвердил запуск.") from None
    request_id = job.get("request_id") if isinstance(job, dict) else None
    if not isinstance(request_id, str) or not REQUEST_ID.fullmatch(request_id):
        raise AIError("Не удалось запустить генерацию. Попробуйте позже.")
    status_url, result_url = _fallback_urls(endpoint, request_id)
    return request_id, _queue_url(job.get("status_url")) or status_url, _queue_url(job.get("response_url")) or result_url


def _tech(detail, limit=300):
    """Bounded raw provider reason (diagnostics / complaint tickets only; never shown to users as-is)."""
    return " ".join(str(detail).split())[:limit]


async def _body_text(response, limit=300) -> str:
    """The error body of a fal reply (JSON {"detail": ...} / {"error": ...}) as bounded plain text; never raises."""
    try:
        return _tech(await response.text(), limit)
    except Exception:
        return ""


def _raw_error(message, raw, status=None):
    error = AIError(message)
    error.raw = _tech(raw)
    error.status = status   # HTTP / API code of a validation rejection (422); None for other failures
    return error


# Optional image fields a provider may reject on a schema it does not list; a rejection (nothing was queued, so nothing was charged) is retried
# without the named field. Never droppable: prompt, image_urls / image_url, image_size (it fixes the billed tier of Seedream / FLUX.1).
IMAGE_OPTIONAL = ("aspect_ratio", "output_format", "enable_safety_checker", "num_images", "strength", "resolution")
MAX_FIELD_DROPS = 2


def drop_rejected_field(body: dict, raw, optional=IMAGE_OPTIONAL) -> str | None:
    """A validation error (422) that NAMES an optional field: remove that one field from `body` and return its name; None when nothing safe
    can be dropped. `resolution` is dropped only at the base 1K tier (the provider default): a dearer tier that was priced and reserved must
    never be silently served at another tier, so that rejection still fails and refunds."""
    text = str(raw or "").lower()
    for name in optional:
        if name in body and re.search(rf"(?<![a-z_]){name}(?![a-z_])", text):
            if name == "resolution" and str(body[name]).lower() != "1k":
                return None
            body.pop(name)
            return name
    return None


async def _wait(session, status_url, deadline, interval):
    errors, waited, failing_since = 0, 0.0, None
    while True:
        try:
            async with session.get(status_url, proxy=proxy_url(), headers=_auth(), allow_redirects=False) as response:
                if response.status in RETRY_STATUSES:
                    raise TransientError("status")
                if response.status == 202:  # Accepted: still IN_QUEUE / IN_PROGRESS, keep polling
                    status = {"status": "IN_PROGRESS"}
                elif response.status != 200:
                    log.warning("fal status HTTP %s", response.status)
                    raise AIError("Не удалось получить статус генерации.")
                else:
                    status = await response.json()
            errors, failing_since = 0, None
        except (TransientError, aiohttp.ClientError, TimeoutError):
            errors += 1
            failing_since = waited if failing_since is None else failing_since
            if errors >= MAX_POLL_ERRORS and waited - failing_since >= POLL_ERROR_GRACE:
                raise UnknownOutcome("Сервис генерации не отвечает.") from None  # the paid job may still be running
            status = {}
        state = str(status.get("status", "")).upper() if isinstance(status, dict) else ""
        if state == "COMPLETED":
            if isinstance(status, dict) and status.get("error"):
                raise _raw_error("Не удалось выполнить генерацию. Попробуйте позже.", f"fal COMPLETED with error: {status.get('error')} {status.get('detail') or ''}")
            return
        if state in ("FAILED", "ERROR", "CANCELLED", "CANCELED"):
            raise _raw_error("Не удалось выполнить генерацию. Попробуйте позже.", f"fal {state}: {status.get('error') or status.get('detail') or ''}")
        if waited >= deadline:
            # the job was accepted and may still finish and be billed: never a blind refund -> manual review
            raise UnknownOutcome("Генерация занимает больше обычного.")
        await asyncio.sleep(interval)
        waited += interval


async def _result(session, result_url):
    async with session.get(result_url, proxy=proxy_url(), headers=_auth(), allow_redirects=False) as response:
        if response.status in RETRY_STATUSES:
            raise TransientError("Сервис генерации перегружен. Попробуйте позже.")
        if response.status != 200:
            log.warning("fal result HTTP %s", response.status)
            try:
                body = (await response.text())[:300]
            except Exception:
                body = ""
            raise _raw_error("Не удалось получить результат генерации.", f"fal result HTTP {response.status}: {body}")
        payload = await response.json()
    if not isinstance(payload, dict):
        raise AIError("Не удалось получить результат генерации.")
    return payload


SPOOL_MIN_FREE = 256 * 1024 * 1024  # never fill the disk: keep at least this much free after the largest allowed download


def spool_dir():
    path = os.getenv("FAL_SPOOL_DIR", "").strip() or tempfile.gettempdir()
    os.makedirs(path, exist_ok=True)
    return path


def sweep_spool(max_age=3600):
    """Remove spool files left behind by a crash (older than max_age seconds). Returns the count."""
    import time
    removed, folder = 0, spool_dir()
    for name in os.listdir(folder):
        path = os.path.join(folder, name)
        if name.startswith("fal-") and name.endswith(".part"):
            try:
                if time.time() - os.path.getmtime(path) > max_age:
                    os.remove(path)
                    removed += 1
            except OSError:
                pass
    return removed


async def _download(session, url, label, *, to_disk=False):
    """Bytes of the provider file; with to_disk=True a Spooled temp file: chunks go straight to disk (no whole file in RAM),
    the free disk space is checked first and the temp file is removed on every failure."""
    if not public_https_url(url):  # https + a public DNS name only (no IP literals / localhost / credentials): SSRF guard
        raise AIError(f"Сервис не вернул {label}. Попробуйте позже.")
    if to_disk:
        folder = spool_dir()
        if shutil.disk_usage(folder).free < MAX_FILE + SPOOL_MIN_FREE:
            log.warning("fal download refused: not enough free disk space")
            raise AIError("Сервис временно перегружен. Попробуйте позже.")
    async with session.get(url, proxy=proxy_url(), allow_redirects=False) as response:
        if response.status != 200:
            raise AIError(f"Сервис не вернул {label}. Попробуйте позже.")
        if not to_disk:
            data = bytearray()
            async for chunk in response.content.iter_chunked(65536):
                data.extend(chunk)
                if len(data) > MAX_FILE:
                    raise AIError("Файл слишком большой.")
            if not data:
                raise AIError("Сервис вернул пустой файл.")
            return bytes(data)
        handle, path = tempfile.mkstemp(prefix="fal-", suffix=".part", dir=folder)
        size, ok = 0, False
        try:
            with os.fdopen(handle, "wb") as out:
                async for chunk in response.content.iter_chunked(65536):
                    size += len(chunk)
                    if size > MAX_FILE:
                        raise AIError("Файл слишком большой.")
                    out.write(chunk)
            if not size:
                raise AIError("Сервис вернул пустой файл.")
            ok = True
            return Spooled(path, size)
        finally:
            if not ok:  # cancelled / failed / oversized: nothing stays on disk
                try:
                    os.remove(path)
                except OSError:
                    pass


# fal models name their output differently: the first key that holds a file wins
OUTPUT_KEYS = {"images": ("images", "image"), "video": ("video", "videos"), "audio": ("audio", "audio_file", "audio_url")}


def _check_nsfw(payload):
    """fal's safety checker does not fail the job: it blanks the picture and sets has_nsfw_concepts. Such an image is a refusal, not a
    result: the caller refunds instead of charging for a black square."""
    flags = payload.get("has_nsfw_concepts") if isinstance(payload, dict) else None
    if isinstance(flags, list) and flags and all(f is True for f in flags):
        raise _raw_error("Не удалось выполнить генерацию. Попробуйте позже.", "fal safety checker: has_nsfw_concepts (content_policy_violation)")


def file_url(payload, key):
    """URL of payload[key] ({'url': ...}); also accepts the first element of a list. None when absent."""
    item = payload.get(key) if isinstance(payload, dict) else None
    if isinstance(item, list) and item:
        item = item[0]
    url = item.get("url") if isinstance(item, dict) else None
    return url if isinstance(url, str) and urlsplit(url).scheme == "https" else None


STORAGE_INITIATE = "https://rest.alpha.fal.ai/storage/upload/initiate"
STORAGE_HOSTS = ("fal.media", "fal.run", "fal.ai")
URL_FIELDS = ("image_url", "start_image_url", "first_frame_image", "tail_image_url", "end_image_url")   # str fields that carry a reference photo
URL_LIST_FIELDS = ("image_urls",)                                                       # list fields that carry reference photos
_EXT = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp"}


def _decode_data_uri(value):
    import base64
    head, _, raw = value.partition(";base64,")
    mime = head[5:]
    if not value.startswith("data:image/") or mime not in _EXT:
        raise ValueError("not an image data URI")
    return base64.b64decode(raw, validate=True), mime


async def upload_to_fal_storage(data_uri_or_bytes, fal_key, mime="image/jpeg", session=None) -> str:
    """fal.ai REST upload: POST /storage/upload/initiate -> PUT upload_url -> clean HTTPS file_url. Raises AIError on any failure."""
    try:
        if isinstance(data_uri_or_bytes, str):
            data, mime = _decode_data_uri(data_uri_or_bytes)
        else:
            data = bytes(data_uri_or_bytes)
    except (ValueError, TypeError):
        raise AIError("Не удалось загрузить фото.") from None
    if not data or mime not in _EXT or not fal_key:
        raise AIError("Не удалось загрузить фото.")
    own = session is None
    session = session or _session(120)
    try:
        async with session.post(STORAGE_INITIATE, proxy=proxy_url(), allow_redirects=False, headers={"Authorization": f"Key {fal_key}"},
                                json={"content_type": mime, "file_name": f"ref.{_EXT[mime]}"}) as r:
            if r.status != 200:
                raise AIError("Не удалось загрузить фото.")
            info = await r.json()
        upload_url, file_url = info.get("upload_url"), info.get("file_url")
        for u in (upload_url, file_url):
            host = urlsplit(u).hostname if isinstance(u, str) and u.startswith("https://") else None
            if not host or not any(host == h or host.endswith("." + h) for h in STORAGE_HOSTS + ("storage.googleapis.com",)):
                raise AIError("Не удалось загрузить фото.")
        async with session.put(upload_url, proxy=proxy_url(), allow_redirects=False, data=data, headers={"Content-Type": mime}) as r:
            if r.status not in (200, 201, 204):
                raise AIError("Не удалось загрузить фото.")
        return file_url
    except (aiohttp.ClientError, TimeoutError, ValueError, TypeError):
        raise AIError("Не удалось загрузить фото.") from None
    finally:
        if own:
            await session.close()


async def externalize_references(body: dict, session=None) -> dict:
    """Replace every data:image URI of the request body by a fal.storage HTTPS URL. If the storage is unavailable the data URI is kept
    (fal accepts it for these fields), so the paid job is never blocked by the upload."""
    if not any(isinstance(body.get(k), str) and body[k].startswith("data:image/") for k in URL_FIELDS) and not any(
            isinstance(body.get(k), list) for k in URL_LIST_FIELDS):
        return body
    out = dict(body)

    async def one(value):
        if not (isinstance(value, str) and value.startswith("data:image/")):
            return value
        try:
            return await upload_to_fal_storage(value, api_key(), session=session)
        except AIError:
            log.warning("fal.storage upload failed: the data URI is sent instead")
            return value
    for k in URL_FIELDS:
        if k in out:
            out[k] = await one(out[k])
    for k in URL_LIST_FIELDS:
        if isinstance(out.get(k), list):
            out[k] = [await one(v) for v in out[k]]
    return out


async def run(endpoint: str, body: dict, output_key: str, label: str, *, deadline: float | None = None,
              interval: float | None = None, on_request=None, resume: str | None = None, to_disk: bool = False) -> tuple[bytes, dict]:
    """Queue a job, wait for it and download payload[output_key].url -> (file bytes, result payload).
    on_request(request_id) is awaited right after fal accepted the job (persist it); resume=<request_id> skips the paid POST
    and keeps polling that job (restart recovery). An unknown POST outcome raises UnknownOutcome and is never re-sent."""
    if not enabled():
        raise FalUnavailable(UNAVAILABLE)
    if not ENDPOINT.fullmatch(endpoint):
        raise AIError("Неизвестная модель.")
    deadline = DEADLINE if deadline is None else deadline
    interval = POLL_INTERVAL if interval is None else interval
    try:
        async with _session(deadline + 120) as session:
            if resume is not None:
                if not REQUEST_ID.fullmatch(str(resume)):
                    raise AIError("Не удалось выполнить генерацию. Попробуйте позже.")
                request_id = str(resume)
                status_url, result_url = _fallback_urls(endpoint, request_id)
            else:
                body = await externalize_references(body, session)  # photos go to fal.storage first (free, no job yet)
                body = dict(body)
                for attempt in range(MAX_FIELD_DROPS + 1):
                    try:
                        request_id, status_url, result_url = await with_retry(lambda: _submit(session, endpoint, dict(body)), attempts=3)
                        break
                    except AIError as exc:   # a 422 naming an optional image field: nothing was queued, retry once per field without it
                        dropped = drop_rejected_field(body, getattr(exc, "raw", "")) if (
                            output_key == "images" and getattr(exc, "status", None) == 422 and attempt < MAX_FIELD_DROPS) else None
                        if not dropped:
                            raise
                        log.warning("fal %s rejected optional field %r: retrying without it", endpoint, dropped)
                if on_request is not None:
                    await on_request(request_id)
            await _wait(session, status_url, deadline, interval)
            payload = await with_retry(lambda: _result(session, result_url), attempts=3)
            _check_nsfw(payload)
            url = next(filter(None, (file_url(payload, key) for key in OUTPUT_KEYS.get(output_key, (output_key,)))), None)
            if not url:
                raise AIError(f"Сервис не вернул {label}. Попробуйте позже.")
            return await with_retry(lambda: _download(session, url, label, to_disk=to_disk), attempts=2), payload
    except (aiohttp.ClientError, TimeoutError):
        raise UnknownOutcome("Не удалось выполнить генерацию. Попробуйте позже.") from None  # after the POST: the job may still finish
    except (ValueError, TypeError, AttributeError):
        raise AIError("Не удалось выполнить генерацию. Попробуйте позже.") from None


# ------------------------------------------------------------------ Kling video
KLING_BASE = "fal-ai/kling-video/v2.1/standard"


@dataclass(frozen=True)
class FalVideo:
    data: "bytes | Spooled"
    api_usd: Decimal | None = None
    filename: str = "gpt-studio.mp4"


def _ref_data_uri(data, mime):
    """data URI of a reference photo, compressed like every other reference upload (EXIF applied, long side <= 1536 px)."""
    import base64
    data, mime = compress_reference(data, mime)
    return f"data:{mime};base64,{base64.b64encode(data).decode()}"


def _ratio_hint(ratio) -> str:
    return {"16:9": ", horizontal 16:9 framing", "9:16": ", vertical 9:16 framing", "1:1": ", square 1:1 framing"}.get(ratio or "", "")


def kling_request(prompt: str, duration: int, first_frame=None, ratio: str = "16:9"):
    """-> (endpoint, body). With a start frame: image-to-video (image_url as a data URI); otherwise text-to-video."""
    import base64
    if not isinstance(prompt, str) or not 1 <= len(prompt.strip()) <= 4000:
        raise AIError("Описание должно содержать от 1 до 4000 символов.")
    if duration not in (5, 10):
        raise AIError("Длительность видео: 5 или 10 секунд.")
    body = {"prompt": prompt.strip(), "duration": str(duration)}
    if first_frame:
        data, mime = first_frame
        if mime not in IMAGE_MIMES or not data:
            raise AIError("Поддерживаются фото JPG, PNG и WEBP.")
        body["image_url"] = _ref_data_uri(data, mime)
        body["prompt"] += _ratio_hint(ratio)   # the fal image-to-video schema has no aspect_ratio field: a short framing hint instead
        return f"{KLING_BASE}/image-to-video", body
    body["aspect_ratio"] = ratio if ratio in ("16:9", "9:16", "1:1") else "16:9"
    return f"{KLING_BASE}/text-to-video", body


async def generate_kling(prompt: str, duration: int = 5, first_frame=None, ratio: str = "16:9", **kw) -> FalVideo:
    endpoint, body = kling_request(prompt, duration, first_frame, ratio)
    data, _ = await run(endpoint, body, "video", "видео", **kw)
    return FalVideo(data)


# ------------------------------------------------------------------ Kling 4.0 video (fal.ai, 2026-12)
KLING4_T2V = "kling/v4/text-to-video"
KLING4_I2V = "kling/v4/image-to-video"
KLING4_RESOLUTIONS = ("720p", "1080p", "4k")   # the catalog sells 720p ($0.157 per second)


def is_kling4(model) -> bool:
    return isinstance(model, str) and model.startswith("kling/v4/")


def kling4_request(prompt: str, duration: int, resolution: str = "720p", first_frame=None, ratio: str = "16:9", last_frame=None):
    """-> (endpoint, body) per the fal OpenAPI schema: text-to-video {prompt, duration (int 3-30), resolution, aspect_ratio};
    image-to-video {start_image_url, prompt, duration, resolution} (the output follows the frame; no aspect_ratio / audio fields)."""
    if not isinstance(prompt, str) or not 1 <= len(prompt.strip()) <= 4000:
        raise AIError("Описание должно содержать от 1 до 4000 символов.")
    if isinstance(duration, bool) or not isinstance(duration, int) or not 3 <= duration <= 30:
        raise AIError("Длительность видео: от 3 до 30 секунд.")
    if resolution not in KLING4_RESOLUTIONS:
        raise AIError("Неподдерживаемое разрешение видео.")
    body = {"prompt": prompt.strip(), "duration": duration, "resolution": resolution}
    if last_frame and not first_frame:
        raise AIError("Последний кадр требует первый кадр.")
    if first_frame:
        data, mime = first_frame
        if mime not in IMAGE_MIMES or not data:
            raise AIError("Поддерживаются фото JPG, PNG и WEBP.")
        body["start_image_url"] = _ref_data_uri(data, mime)
        if last_frame:   # fal kling/v4/image-to-video `end_image_url`
            end, end_mime = last_frame
            if end_mime not in IMAGE_MIMES or not end:
                raise AIError("Поддерживаются фото JPG, PNG и WEBP.")
            body["end_image_url"] = _ref_data_uri(end, end_mime)
        body["prompt"] += _ratio_hint(ratio)   # no aspect_ratio in the image-to-video schema (fal OpenAPI, 2026-12-19): framing hint only
        return KLING4_I2V, body
    body["aspect_ratio"] = ratio if ratio in ("16:9", "9:16", "1:1") else "16:9"
    return KLING4_T2V, body


async def generate_kling4(prompt: str, duration: int = 5, resolution: str = "720p", first_frame=None, ratio: str = "16:9", last_frame=None, **kw) -> FalVideo:
    endpoint, body = kling4_request(prompt, duration, resolution, first_frame, ratio, last_frame)
    data, _ = await run(endpoint, body, "video", "видео", **kw)
    return FalVideo(data)


# ------------------------------------------------------------------ Kling 4.0 Flash video-to-video (fal.ai, 2026-12)
KLING_V2V = "kling/v4/flash/video-to-video"


def kling_v2v_request(prompt: str, video_url: str, image_url=None):
    """-> (endpoint, body): `prompt` (required edit instruction), `video_url` (the source MP4, a signed 15-minute link) and an optional reference photo as
    `image_urls` (a signed link too). Duration, ratio and audio keep the endpoint defaults (the source's length / shape, audio kept)."""
    if not isinstance(prompt, str) or not 1 <= len(prompt.strip()) <= 4000:
        raise AIError("Описание должно содержать от 1 до 4000 символов.")
    if not (isinstance(video_url, str) and video_url.startswith("https://")):
        raise AIError("Нужно исходное видео.")
    body = {"prompt": prompt.strip(), "video_url": video_url}
    if image_url is not None:
        if not (isinstance(image_url, str) and image_url.startswith("https://")):
            raise AIError("Референс недоступен.")
        body["image_urls"] = [image_url]
    return KLING_V2V, body


async def generate_kling_v2v(prompt: str, video_url, image_url=None, **kw) -> FalVideo:
    endpoint, body = kling_v2v_request(prompt, video_url, image_url)
    data, _ = await run(endpoint, body, "video", "видео", **kw)
    return FalVideo(data)


# ------------------------------------------------------------------ FLUX.1 [dev]
FLUX_DEV = "fal-ai/flux/dev"
FLUX_DEV_I2I = "fal-ai/flux/dev/image-to-image"
# aspect ratio -> fal image_size (an enum name or an explicit size); "auto" with a reference sends no size (fal keeps its shape)
FLUX_SIZES = {"1:1": "square_hd", "4:3": "landscape_4_3", "3:4": "portrait_4_3", "16:9": "landscape_16_9", "9:16": "portrait_16_9",
              "4:5": {"width": 896, "height": 1120}}


@dataclass(frozen=True)
class FalImage:
    data: bytes
    api_usd: Decimal | None = None
    filename: str = "gpt-studio.png"


def flux_request(prompt: str, ratio: str = "1:1", refs=None):
    """-> (endpoint, body). With a reference photo: image-to-image (the first photo, as a data URI); otherwise text-to-image."""
    import base64
    if not isinstance(prompt, str) or not 1 <= len(prompt.strip()) <= 4000:
        raise AIError("Описание должно содержать от 1 до 4000 символов.")
    body = {"prompt": prompt.strip(), "num_images": 1, "output_format": "png", "enable_safety_checker": True}
    if refs:
        data, mime = refs[0]
        if mime not in ("image/jpeg", "image/png", "image/webp") or not data:
            raise AIError("Поддерживаются фото JPG, PNG и WEBP.")
        body["image_url"] = _ref_data_uri(data, mime)
        body["strength"] = 0.85
        if ratio in FLUX_SIZES:
            body["image_size"] = FLUX_SIZES[ratio]
        return FLUX_DEV_I2I, body
    body["image_size"] = FLUX_SIZES.get(ratio, "square_hd")
    return FLUX_DEV, body


async def generate_flux(prompt: str, ratio: str = "1:1", refs=None, **kw) -> FalImage:
    endpoint, body = flux_request(prompt, ratio, refs)
    data, _ = await run(endpoint, body, "images", "изображение", **{"deadline": IMAGE_DEADLINE, **kw})
    return FalImage(data)


# ------------------------------------------------------------------ FLUX 3.1 / Seedream 5.5 / Kling Image O3 (fal.ai, 2026-12)
# One registry: text-to-image endpoint -> (edit endpoint used when reference photos are attached, request builder name).
# Prices (USD per image) live in models_catalog (fallback_usd) and were checked against the fal.ai model pages.
IMAGE_ENDPOINTS = {
    "blackforestlabs/flux-3.1/text-to-image": ("blackforestlabs/flux-3.1/edit-image", "flux31"),
    "blackforestlabs/flux-3.1/fast/text-to-image": ("blackforestlabs/flux-3.1/fast/edit-image", "flux31"),
    "bytedance/seedream/v5.5/text-to-image": ("bytedance/seedream/v5.5/edit", "seedream"),
    "fal-ai/kling-image/o3/text-to-image": ("fal-ai/kling-image/o3/image-to-image", "kling_image"),
}
IMAGE_MIMES = ("image/jpeg", "image/png", "image/webp")
MAX_IMAGE_REFS = 4
# Seedream: explicit ~1.5 MP sizes (<= 2 601 123 px is billed at the $0.03 tier; presets may be larger)
SEEDREAM_SIZES = {"1:1": (1280, 1280), "4:3": (1472, 1104), "3:4": (1104, 1472), "16:9": (1664, 936), "9:16": (936, 1664),
                  "4:5": (1152, 1440)}
SEEDREAM_TIER_PIXELS = {"2K": 4_194_304, "4K": 8_294_400}   # fal bills <= 4 624 220 px as 2K ($0.0525) and <= 8 294 400 px as 4K ($0.1185)
IMAGE_TIERS = ("1K", "2K", "4K")


def seedream_size(ratio: str, resolution: str = "") -> tuple:
    """(width, height) of a Seedream 5.5 output: the ~1.5 MP base table for 1K, an aspect-aware size inside the 2K / 4K billing cap otherwise
    (both sides multiples of 16, never above the cap, so the price shown is the price billed)."""
    if resolution not in SEEDREAM_TIER_PIXELS:
        return SEEDREAM_SIZES.get(ratio, SEEDREAM_SIZES["1:1"])
    key = ratio if ratio in SEEDREAM_SIZES else "1:1"
    w0, h0 = SEEDREAM_SIZES[key]
    cap = SEEDREAM_TIER_PIXELS[resolution]
    scale = (cap / (w0 * h0)) ** 0.5
    width, height = int(w0 * scale) // 16 * 16, int(h0 * scale) // 16 * 16
    while width * height > cap:
        width -= 16 if width >= height else 0
        height -= 16 if height > width else 0
    return width, height


KLING_RATIOS = {"1:1": "1:1", "4:3": "4:3", "3:4": "3:4", "16:9": "16:9", "9:16": "9:16", "4:5": "3:4"}


def is_image_endpoint(model) -> bool:
    return model in IMAGE_ENDPOINTS


def _data_uris(refs):
    uris = []
    for data, mime in list(refs or [])[:MAX_IMAGE_REFS]:
        if mime not in IMAGE_MIMES or not data:
            raise AIError("Поддерживаются фото JPG, PNG и WEBP.")
        uris.append(_ref_data_uri(data, mime))
    return uris


def image_request(model: str, prompt: str, ratio: str = "1:1", refs=None, resolution: str = ""):
    """-> (endpoint, body) of a fal.ai image model: text-to-image, or the edit endpoint when reference photos are attached."""
    if model not in IMAGE_ENDPOINTS:
        raise AIError("Неизвестная модель.")
    if not isinstance(prompt, str) or not 1 <= len(prompt.strip()) <= 4000:
        raise AIError("Описание должно содержать от 1 до 4000 символов.")
    edit_endpoint, family = IMAGE_ENDPOINTS[model]
    if resolution and resolution not in IMAGE_TIERS:
        raise AIError("Неподдерживаемое разрешение.")
    uris = _data_uris(refs)
    body = {"prompt": prompt.strip()}
    if family == "flux31":
        body.update(resolution=(resolution or "1K").lower(), output_format="png", safety_tolerance=4, aspect_ratio=ratio if ratio in   # 0 strictest .. 4 (default 2 rejects benign brand names)
                    ("auto", "1:1", "4:3", "3:4", "16:9", "9:16", "4:5") else "auto")
    elif family == "seedream":
        width, height = seedream_size(ratio, resolution)
        body.update(num_images=1, output_format="png", enable_safety_checker=True, image_size={"width": width, "height": height})
    else:
        body.update(resolution=resolution or "1K", output_format="png", num_images=1, enable_safety_checker=True)
        body["aspect_ratio"] = KLING_RATIOS.get(ratio, "auto" if uris else "1:1")
    if uris:
        body["image_urls"] = uris
        return edit_endpoint, body
    return model, body


async def generate_image(model: str, prompt: str, ratio: str = "1:1", refs=None, resolution: str = "", **kw) -> FalImage:
    endpoint, body = image_request(model, prompt, ratio, refs, resolution)
    data, _ = await run(endpoint, body, "images", "изображение", **{"deadline": IMAGE_DEADLINE, **kw})
    return FalImage(data)


# ------------------------------------------------------------------ voice: text-to-speech and voice cloning
TTS_ENDPOINT = "fal-ai/elevenlabs/tts/multilingual-v2"            # $0.10 per 1000 characters
CLONE_ENDPOINT = "fal-ai/chatterbox/text-to-speech/multilingual"  # $0.025 per 1000 characters, text <= 300 characters
AUDIO_MIMES = ("audio/mpeg", "audio/wav")


@dataclass(frozen=True)
class FalAudio:
    data: "bytes | Spooled"
    api_usd: Decimal | None = None
    filename: str = "gpt-studio-voice.mp3"


def tts_request(text: str, voice: str, max_chars: int = 2000):
    """-> (endpoint, body): ElevenLabs Multilingual v2 reads Russian text with a preset speaker (voice is allowlisted)."""
    from models_catalog import VOICE_KEYS
    if not isinstance(text, str) or not 1 <= len(text.strip()) <= max_chars:
        raise AIError(f"Текст озвучки: от 1 до {max_chars} символов.")
    if voice not in VOICE_KEYS:
        raise AIError("Выберите голос из списка.")
    return TTS_ENDPOINT, {"text": text.strip(), "voice": voice, "language_code": "ru", "stability": 0.5, "similarity_boost": 0.75,
                          "speed": 1, "apply_text_normalization": "auto"}


def clone_request(text: str, sample, max_chars: int = 300):
    """-> (endpoint, body): Chatterbox Multilingual speaks `text` in the voice of the reference sample (a data URI, Russian)."""
    import base64
    if not isinstance(text, str) or not 1 <= len(text.strip()) <= max_chars:
        raise AIError(f"Текст озвучки: от 1 до {max_chars} символов.")
    data, mime = sample if sample else (b"", "")
    if mime not in AUDIO_MIMES or not data:
        raise AIError("Загрузите образец голоса в формате MP3 или WAV.")
    uri = f"data:{mime};base64,{base64.b64encode(data).decode()}"
    return CLONE_ENDPOINT, {"text": text.strip(), "voice": uri, "custom_audio_language": "russian", "exaggeration": 0.5,
                            "temperature": 0.8, "cfg_scale": 0.5}


async def generate_voice(mode: str, text: str, voice: str = "", sample=None, **kw) -> FalAudio:
    """mode 'tts' (preset speaker) or 'clone' (reference sample). Extra kw: on_request / resume / to_disk (see run)."""
    if mode == "clone":
        endpoint, body = clone_request(text, sample)
    elif mode == "tts":
        endpoint, body = tts_request(text, voice)
    else:
        raise AIError("Неизвестный режим озвучки.")
    data, _ = await run(endpoint, body, "audio", "аудио", **{"deadline": MUSIC_DEADLINE, **kw})
    return FalAudio(data)
