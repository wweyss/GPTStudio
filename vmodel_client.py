"""VModel.ai task API client: create -> poll -> download (Face Swap Photo / Video, Talking Photo).

POST https://api.vmodel.ai/api/tasks/v1/create  {"version": <hash>, "input": {...}}  ->  task id
GET  https://api.vmodel.ai/api/tasks/v1/get/{task_id}                                 ->  status + output url(s)

Enabled only when VMODEL_API_TOKEN is set (otherwise a clean AIError, the app keeps working). Every request goes through the same explicit Xray
proxy as the other AI providers; the token is only sent to api.vmodel.ai and is never logged. Once the task was created the job is never moved to
another provider: a timeout / lost status after that is UnknownOutcome (reconciliation, no blind refund, no second paid POST).
"""
import asyncio
import logging
import os
import re
from dataclasses import dataclass
from decimal import Decimal
from urllib.parse import urlsplit

import aiohttp

from ai_provider import AIError, TransientError, UnknownOutcome, proxy_url, public_https_url, with_retry
from spool import Spooled

API_BASE = "https://api.vmodel.ai"
API_HOST = "api.vmodel.ai"
CREATE_URL = API_BASE + "/api/tasks/v1/create"
GET_URL = API_BASE + "/api/tasks/v1/get/"
DEADLINE = 1800.0
POLL_INTERVAL = 3.0
MAX_POLL_ERRORS = 15
POLL_ERROR_GRACE = 600.0
RETRY_STATUSES = {429, 500, 502, 503, 504}
MAX_FILE = 200 * 1024 * 1024
TASK_ID = re.compile(r"[A-Za-z0-9_-]{6,80}")
UNAVAILABLE = "Эта модель временно недоступна. Попробуйте позже."
FAILED = "Не удалось выполнить генерацию. Попробуйте позже."
log = logging.getLogger(__name__)

# Task prefix of a saved provider task id: a restart polls the SAME task and never creates a new one.
TASK_PREFIX = "vmodel:"
DETECT = "vmodel/video-face-detect"
MULTIPLE = "vmodel/video-multiple-face-swap"
TEMPLATE_VERSIONS = {
    DETECT: "fa9317a2ad086f7633f4f9b38f35c82495b6c5f38fa2afbe32d9d9df8620b389",
    MULTIPLE: "8e960283784c5b58e5f67236757c40bb6796c85e3c733d060342bdf62f9f0c64",
}

# model id of the catalog -> (immutable version hash, output kind)
VERSIONS = {
    "vmodel/photo-face-swap-pro": "a3c8d261fd14126eececf9812b52b40811e9ed557ccc5706452888cdeeebc0b6",
    "vmodel/video-face-swap-pro": "537e83f7ed84751dc56aa80fb2391b07696c85a49967c72c64f002a0ca2bb224",
    "vmodel/talking-photo": "ae74513f15f2bb0e42acf4023d7cd6dbddd61242c5538b71f830a630aacf1c9d",
    "vmodel/image-background-remove": "9a61527702b52e7addd1125bc1640264c88e6d24cc25dc748ff284a9b6322f84",
    "vmodel/image-upscaler": "42fed1c4974146d4d2414e2be2c5277c7fcf05fcc3a73abf41610695738c1d7b",
    "vmodel/try-on": "0513734a452173b8173e907e3a59d19a36266e55b48528559432bd95c7d730d9",
    "vmodel/ai-clothing-changer": "5a29c18a8f4c49c2a421e28d542d414a7b517f0f5c417b096127c85c51b93079",
    "vmodel/hairstyle-changer": "b95bfa1314b6f87be8b5a88775be934b2cbb6d8d577425910eb09ba3fbd22588",
    "vmodel/image-watermark-remove": "e384b26f8f50e2b99b66b60932f963783b5d6945f2c525c16a468c8971a932d6",
}
# catalog slot role -> VModel input field. NOTE the provider's own naming of the video swap: `target` is the donor face, `source` the video.
INPUT_FIELDS = {
    "vmodel/photo-face-swap-pro": {"ref_image": "swap_image", "ref_target": "target_image"},
    "vmodel/video-face-swap-pro": {"ref_image": "target", "ref_video": "source"},
    "vmodel/talking-photo": {"ref_image": "avatar", "ref_audio": "speech"},
    "vmodel/image-background-remove": {"ref_image": "image"},
    "vmodel/image-upscaler": {"ref_image": "image"},
    "vmodel/try-on": {"ref_image": "human_img", "ref_target": "garm_img"},
    "vmodel/ai-clothing-changer": {"ref_image": "image"},
    "vmodel/hairstyle-changer": {"ref_image": "image"},
    "vmodel/image-watermark-remove": {"ref_image": "image"},
}
# model -> (input field, default when the prompt is empty; None = the prompt is required)
PROMPT_FIELDS = {"vmodel/try-on": ("garment_des", "studio outfit"), "vmodel/ai-clothing-changer": ("prompt", None),
                 "vmodel/hairstyle-changer": ("hairstyle", "natural trendy hairstyle")}
FIXED_INPUT = {
    "vmodel/video-face-swap-pro": {"disable_safety_checker": False},
    "vmodel/talking-photo": {"resolution": "720"},
    "vmodel/image-upscaler": {"scale": 4, "face_enhance": True},
}


@dataclass(frozen=True)
class VModelResult:
    data: "bytes | Spooled"
    api_usd: Decimal | None = None
    filename: str = "gpt-studio.mp4"
    mime: str = "video/mp4"


def api_key() -> str:
    return os.getenv("VMODEL_API_TOKEN", "").strip()


def enabled() -> bool:
    return bool(api_key())


def _auth():
    return {"Authorization": f"Bearer {api_key()}"}


def _session(total):
    return aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=total, connect=10, sock_read=60), trust_env=False)


_FUNDS = re.compile(r"\b402\b|insufficient|not enough|no (credit|balance)|balance|quota|payment required", re.I)


def is_funds_error(exc) -> bool:
    """True when VModel refused or failed a task because OUR account is out of credit (HTTP 402 / «insufficient balance»): the job is refunded in full,
    the user gets a neutral message and the admins an alert. Only a VModel-originated AIError counts."""
    raw = str(getattr(exc, "raw", "") or "")
    return raw.lower().startswith("vmodel") and bool(_FUNDS.search(raw))


def _raw_error(message, raw):
    error = AIError(message)
    error.raw = re.sub(r"https?://[^\s]+", "[url]", " ".join(str(raw).split()))[:300]
    return error


def build_input(model, links, prompt="") -> dict:
    """Provider `input` of a request: {role: https URL} of the catalog slots -> VModel fields, plus the fixed fields of the model."""
    fields = INPUT_FIELDS.get(model)
    if fields is None:
        raise AIError("Неизвестная модель.")
    body = dict(FIXED_INPUT.get(model, {}))
    for role, field in fields.items():
        value = links.get(role)
        if not isinstance(value, str) or urlsplit(value).scheme != "https":
            raise AIError("Не хватает файлов для выбранной модели.")
        body[field] = value
    if model in PROMPT_FIELDS:
        field, default = PROMPT_FIELDS[model]
        text = " ".join(str(prompt or "").split())[:1000] or default
        if not text:
            raise AIError("Опишите, какую одежду нужно надеть.")
        body[field] = text
    return body


def _result_dict(payload):
    """The task object of a reply: VModel wraps it in {"code", "result": {...}}; a flat object is accepted too."""
    if isinstance(payload, dict) and isinstance(payload.get("result"), dict):
        return payload["result"]
    return payload if isinstance(payload, dict) else {}


async def _create(session, model, body):
    """POST the paid task. Only an explicit refusal (429) or a failure to connect is retried; once the request may have reached VModel the
    outcome is UNKNOWN and the POST is never repeated."""
    payload = {"version": TEMPLATE_VERSIONS.get(model) or VERSIONS[model], "input": body}
    try:
        async with session.post(CREATE_URL, proxy=proxy_url(), headers=_auth(), json=payload, allow_redirects=False) as response:
            if response.status == 429:
                raise TransientError("Сервис генерации перегружен. Попробуйте позже.")
            if response.status in RETRY_STATUSES:
                raise UnknownOutcome("Сервис генерации не подтвердил запуск.")
            if response.status not in (200, 201, 202):
                try:
                    detail = (await response.text())[:300]
                except Exception:
                    detail = ""
                log.warning("vmodel create HTTP %s model=%s", response.status, model)
                raise _raw_error("Не удалось запустить генерацию. Попробуйте позже.", f"vmodel create HTTP {response.status}: {detail}")
            reply = await response.json()
    except ValueError:
        raise UnknownOutcome(FAILED) from None
    except aiohttp.ClientConnectorError:
        raise TransientError("Не удалось запустить генерацию. Попробуйте позже.") from None
    except (aiohttp.ClientError, TimeoutError):
        raise UnknownOutcome("Сервис генерации не подтвердил запуск.") from None
    code = reply.get("code") if isinstance(reply, dict) else None
    task = _result_dict(reply)
    task_id = task.get("task_id") or task.get("id")
    if code in (None, 200) and (not isinstance(task_id, str) or not TASK_ID.fullmatch(task_id)):
        error = UnknownOutcome(FAILED)
        error.raw = "vmodel create failed: missing or invalid task id"
        raise error
    if (code is not None and code != 200) or not isinstance(task_id, str) or not TASK_ID.fullmatch(task_id):
        message = reply.get("message") if isinstance(reply, dict) else ""
        raise _raw_error("Не удалось запустить генерацию. Попробуйте позже.", f"vmodel create failed (code {code}): {message or str(reply)[:200]}")
    return task_id


def _output_url(task):
    """First https URL of the task output (a string, a list, or {"url": ...})."""
    out = task.get("output", task.get("outputs"))
    if isinstance(out, list) and out:
        out = out[0]
    if isinstance(out, dict):
        out = out.get("url") or out.get("video") or out.get("image")
    return out if isinstance(out, str) and urlsplit(out).scheme == "https" else None


async def _wait(session, task_id, deadline, interval):
    """Poll until the task is done -> the task object. Transient status failures are tolerated for POLL_ERROR_GRACE; a deadline or a status that
    stays unreachable is UnknownOutcome (the paid task may still finish)."""
    errors, waited, failing_since = 0, 0.0, None
    while True:
        task = {}
        try:
            async with session.get(GET_URL + task_id, proxy=proxy_url(), headers=_auth(), allow_redirects=False) as response:
                if response.status in RETRY_STATUSES:
                    raise TransientError("status")
                if response.status != 200:
                    log.warning("vmodel status HTTP %s", response.status)
                    raise UnknownOutcome("Не удалось получить статус генерации.")
                reply = await response.json()
                if isinstance(reply, dict) and reply.get("code") not in (None, 200):
                    raise _raw_error(FAILED, f"vmodel status code {reply.get('code')}: {reply.get('message') or ''}")
                task = _result_dict(reply)
                if task.get("task_id", task_id) != task_id:
                    raise UnknownOutcome(FAILED)
            errors, failing_since = 0, None
        except (TransientError, aiohttp.ClientError, TimeoutError, ValueError):
            errors += 1
            failing_since = waited if failing_since is None else failing_since
            if errors >= MAX_POLL_ERRORS and waited - failing_since >= POLL_ERROR_GRACE:
                raise UnknownOutcome("Сервис генерации не отвечает.") from None
        state = str(task.get("status", "")).lower()
        if state in ("succeeded", "succeed", "success", "completed", "done"):
            return task
        if state in ("failed", "error", "canceled", "cancelled"):
            raise _raw_error(FAILED, f"vmodel {state}: {task.get('error') or task.get('message') or ''}")
        if waited >= deadline:
            raise UnknownOutcome("Генерация занимает больше обычного.")
        await asyncio.sleep(interval)
        waited += interval


async def _download(session, url, label, *, limit=MAX_FILE):
    if not public_https_url(url):   # https + a public DNS name only: SSRF guard
        raise AIError(f"Сервис не вернул {label}. Попробуйте позже.")
    async with session.get(url, proxy=proxy_url(), allow_redirects=False) as response:
        if response.status != 200:
            raise AIError(f"Сервис не вернул {label}. Попробуйте позже.")
        data = bytearray()
        async for chunk in response.content.iter_chunked(65536):
            data.extend(chunk)
            if len(data) > limit:
                raise AIError("Файл слишком большой.")
    if not data:
        raise AIError("Сервис вернул пустой файл.")
    return bytes(data)


async def run(model, links, label, *, prompt="", deadline=None, interval=None, on_request=None, resume=None) -> bytes | tuple[dict, bytes]:
    """Create a task (or resume a saved one), wait for it and download bytes (detection returns metadata and JPEG).
    on_request(task_id) is awaited right after VModel accepted the task (persist it); resume=<task_id> skips the paid POST."""
    if not enabled():
        raise AIError(UNAVAILABLE)
    if model not in VERSIONS and model not in TEMPLATE_VERSIONS:
        raise AIError("Неизвестная модель.")
    deadline = DEADLINE if deadline is None else deadline
    interval = POLL_INTERVAL if interval is None else interval
    try:
        async with _session(deadline + 120) as session:
            if resume is not None:
                task_id = str(resume)
                if not TASK_ID.fullmatch(task_id):
                    raise AIError(FAILED)
            else:
                body = links if model in TEMPLATE_VERSIONS else build_input(model, links, prompt)
                task_id = await with_retry(lambda: _create(session, model, dict(body)), attempts=3)
                if on_request is not None:
                    await on_request(task_id)
            task = await _wait(session, task_id, deadline, interval)
            if model == DETECT:
                from face_templates import detection
                return await detection(session, task)
            url = _output_url(task)
            if not url:
                raise AIError(f"Сервис не вернул {label}. Попробуйте позже.")
            return await with_retry(lambda: _download(session, url, label), attempts=2)
    except (aiohttp.ClientError, TimeoutError):
        raise UnknownOutcome(FAILED) from None   # after the POST: the task may still finish
    except (ValueError, TypeError, AttributeError):
        raise AIError(FAILED) from None
