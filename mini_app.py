"""Validate untrusted Telegram Mini App messages and signed display snapshots."""
import chat_roles
import reasoning_caps
import reel
import json
import kie_client
import logging
import os
import re
from urllib.parse import urlsplit

from anti_abuse import DEFAULT_TEXT_LENGTH, ERR_IP, MAX_MEDIA_PROMPT, MAX_TEXT_PROMPT, TEXT_LENGTH_LIMITS, WEB_MEDIA_PROMPT  # hard server-side prompt limits

MAX_SENDDATA_BYTES = 4096   # Telegram WebApp.sendData limit (UTF-8)
TOKEN_TTL = 3600
REQUEST_ID = re.compile(r"[A-Za-z0-9_-]{8,40}")


def safe_webapp_url(raw):
    try:
        value = raw.strip()
        url = urlsplit(value)
        if url.scheme == "https" and url.hostname and not url.username and not url.password and not url.fragment and not url.hostname.endswith((".local", ".localhost", ".internal")):
            return value
    except (AttributeError, ValueError):
        pass
    return None


def credits(n, sign=False):
    """('5', 'монеток'): number and correctly declined Russian word."""
    n = int(n)
    a = abs(n)
    if 11 <= a % 100 <= 14 or a % 10 in (0, 5, 6, 7, 8, 9):
        word = "монеток"
    elif a % 10 == 1:
        word = "монетка"
    else:
        word = "монетки"
    return f"{n:+d}" if sign else f"{n}", word


def credits_text(n, sign=False):
    """Compact amount for buttons, statuses and cards: '🪙 18' (the full name lives only in the balance and top-up screens)."""
    return f"🪙 {int(n):+d}" if sign else f"🪙 {int(n)}"


def credits_full(n):
    """Full currency name, ONLY for the balance screen and top-up packages: '100 монеток'."""
    return f"{int(n)} {credits(n)[1]}"


def _payload_key(bot_token):
    import hashlib
    import hmac
    return hmac.new(b"MiniAppProfile", bot_token.encode(), hashlib.sha256).digest()


def _token_key(bot_token):
    import hashlib
    import hmac
    return hmac.new(b"MiniAppSendDataToken", bot_token.encode(), hashlib.sha256).digest()


def build_token(user_id, bot_token, *, now=None, ttl=TOKEN_TTL):
    """Compact (~120 B) HMAC token for KeyboardButton launches: version, purpose, user id, issued-at, expiry."""
    import base64
    import hashlib
    import hmac
    import time
    iat = int(time.time() if now is None else now)
    body = json.dumps({"v": 1, "aud": "sd", "id": int(user_id), "iat": iat, "exp": iat + ttl}, separators=(",", ":"))
    data = base64.urlsafe_b64encode(body.encode()).decode().rstrip("=")
    return f"v1.{data}.{hmac.new(_token_key(bot_token), data.encode(), hashlib.sha256).hexdigest()[:32]}"


def verify_token(token, bot_token, *, now=None):
    """Return the user id bound to a valid, unexpired token; raises ValueError otherwise."""
    import base64
    import hashlib
    import hmac
    import time
    if not isinstance(token, str) or not bot_token or not 0 < len(token) <= 300:
        raise ValueError("Invalid token")
    parts = token.split(".")
    if len(parts) != 3 or parts[0] != "v1":
        raise ValueError("Invalid token")
    expected = hmac.new(_token_key(bot_token), parts[1].encode(), hashlib.sha256).hexdigest()[:32]
    if not hmac.compare_digest(expected, parts[2]):
        raise ValueError("Bad token signature")
    try:
        body = json.loads(base64.urlsafe_b64decode(parts[1] + "=" * (-len(parts[1]) % 4)))
    except (ValueError, UnicodeError):
        raise ValueError("Invalid token")
    current = time.time() if now is None else now
    if (not isinstance(body, dict) or body.get("v") != 1 or body.get("aud") != "sd" or type(body.get("id")) is not int
            or type(body.get("iat")) is not int or type(body.get("exp")) is not int
            or not body["iat"] - 60 <= current < body["exp"] or body["exp"] - body["iat"] > TOKEN_TTL):
        raise ValueError("Expired or malformed token")
    return body["id"]


def build_profile_url(base_url, profile, bot_token, *, now=None):
    """Return base_url with a signed ?data=<b64url json>&sig=<hmac> profile payload.

    The page is static (GitHub Pages) and has no server, so the bot embeds the
    user's profile (name, username, balance, tariffs, models) into the URL it
    opens through WebAppInfo(url=...). The signature lets the bot detect tampering;
    the frontend only displays the data, all charges are re-checked server-side.
    """
    import base64
    import hashlib
    import hmac
    import time
    from urllib.parse import parse_qsl, urlencode, urlunsplit

    base = safe_webapp_url(base_url)
    if not base or not bot_token:
        return None
    body = dict(profile, ts=int(time.time() if now is None else now))
    raw = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    data = base64.urlsafe_b64encode(raw).decode().rstrip("=")
    sig = hmac.new(_payload_key(bot_token), data.encode(), hashlib.sha256).hexdigest()[:32]
    parts = urlsplit(base)
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k not in ("data", "sig")]
    query += [("data", data), ("sig", sig)]
    if type(profile.get("id")) is int:
        query.append(("tok", build_token(profile["id"], bot_token, now=body["ts"])))
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), ""))


def verify_profile_payload(data, sig, bot_token, *, max_age=None, now=None):
    """Check a payload produced by build_profile_url; returns the dict or raises ValueError."""
    import base64
    import hashlib
    import hmac
    import time

    if not isinstance(data, str) or not isinstance(sig, str) or not bot_token:
        raise ValueError("Invalid profile payload")
    expected = hmac.new(_payload_key(bot_token), data.encode(), hashlib.sha256).hexdigest()[:32]
    if not hmac.compare_digest(expected, sig):
        raise ValueError("Bad profile signature")
    try:
        body = json.loads(base64.urlsafe_b64decode(data + "=" * (-len(data) % 4)))
    except (ValueError, UnicodeError):
        raise ValueError("Invalid profile payload")
    if not isinstance(body, dict):
        raise ValueError("Invalid profile payload")
    if max_age is not None and not 0 <= (time.time() if now is None else now) - int(body.get("ts", 0)) <= max_age:
        raise ValueError("Stale profile payload")
    return body


def parse_payload(raw):
    if not isinstance(raw, str) or len(raw.encode("utf-8")) > MAX_SENDDATA_BYTES:
        raise ValueError("Invalid mini app payload size")
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("Invalid mini app payload")
    action = data.get("action")
    auth_fields = {"init_data"}
    if "token" in data:
        if not isinstance(data["token"], str) or not 0 < len(data["token"]) <= 300:
            raise ValueError("Invalid token")
        auth_fields |= {"token"}
    elif "profile_data" in data or "profile_sig" in data:
        if not isinstance(data.get("profile_data"), str) or not isinstance(data.get("profile_sig"), str):
            raise ValueError("Invalid signed profile")
        if not 0 < len(data["profile_data"]) <= 6500 or len(data["profile_sig"]) != 32:
            raise ValueError("Invalid signed profile size")
        auth_fields |= {"profile_data", "profile_sig"}
    if not isinstance(data.get("init_data"), str):
        raise ValueError("Invalid initData")
    if action in ("open_chat", "open_profile") and set(data) == {"action"} | auth_fields:
        return data
    if action == "topup" and set(data) == {"action", "package"} | auth_fields:
        from payments import PACKAGES
        if isinstance(data["package"], str) and data["package"] in PACKAGES:
            return data
    if action == "preview" and set(data) in ({"action", "prompt", "ratio"} | auth_fields,
                                             {"action", "prompt", "ratio", "model"} | auth_fields):
        prompt, ratio = data["prompt"], data["ratio"]
        from models_catalog import IMAGE
        model = data.get("model")
        if (isinstance(prompt, str) and 1 <= len(prompt.strip()) <= 1000 and ratio in ("1:1", "16:9", "9:16")
                and (model is None or model in {s.key for s in IMAGE})):
            out = {"action": action, "prompt": prompt.strip(), "ratio": ratio, **{key: data[key] for key in auth_fields}}
            if model:
                out["model"] = model
            return out
    # Paid actions need a real request id (never null / missing / non-string): it is the replay-protection key.
    rid = data.get("request_id")
    if "request_id" in data and not (isinstance(rid, str) and REQUEST_ID.fullmatch(rid)):
        raise ValueError("Invalid request id")
    if action == "text_request" and set(data) == {"action", "model", "prompt", "request_id"} | auth_fields:
        from models_catalog import TEXT_BY_KEY
        prompt = data["prompt"]
        if isinstance(data["model"], str) and data["model"] in TEXT_BY_KEY and isinstance(prompt, str) and 1 <= len(prompt.strip()) <= 3000:
            return {"action": action, "model": data["model"], "prompt": prompt.strip(), "request_id": rid,
                    **{key: data[key] for key in auth_fields}}
    if action == "enhance_prompt" and set(data) == {"action", "target_type", "target_model", "text_model", "idea", "request_id"} | auth_fields:
        from models_catalog import IMAGE, TEXT_BY_KEY, VIDEO
        pool = {"photo": IMAGE, "video": VIDEO}.get(data["target_type"]) if isinstance(data["target_type"], str) else None
        idea = data["idea"]
        if (pool and isinstance(data["target_model"], str) and data["target_model"] in {m.key for m in pool}
                and isinstance(data["text_model"], str) and data["text_model"] in TEXT_BY_KEY
                and isinstance(idea, str) and 1 <= len(idea.strip()) <= 1000):
            return {"action": action, "target_type": data["target_type"], "target_model": data["target_model"],
                    "text_model": data["text_model"], "idea": idea.strip(), "request_id": rid,
                    **{key: data[key] for key in auth_fields}}
    if action == "generate" and set(data) == {"action", "type", "model", "prompt", "request_id"} | auth_fields:
        from models_catalog import IMAGE, VIDEO
        kind, model, prompt = data["type"], data["model"], data["prompt"]
        pool = {"photo": IMAGE, "video": VIDEO}.get(kind) if isinstance(kind, str) else None
        if (pool and isinstance(model, str) and model in {s.key for s in pool}
                and isinstance(prompt, str) and 1 <= len(prompt.strip()) <= 1000):
            return {"action": action, "type": kind, "model": model, "prompt": prompt.strip(), "request_id": rid,
                    **{key: data[key] for key in auth_fields}}
    raise ValueError("Unsupported mini app action")


def verify_webapp_sender(payload, sender_id, bot_token, *, now=None):
    """Authenticate private-chat web_app_data; sender_id comes from Telegram, not JSON.
    
    KeyboardButton launches may have empty initData. Only in that case accept
    a fresh bot-signed profile bound to the authenticated Telegram sender.
    The profile authorizes no price, balance, or payment result.
    """
    if payload["init_data"]:
        uid = verify_init_data(payload["init_data"], bot_token, now=now)
    elif "token" in payload:
        uid = verify_token(payload["token"], bot_token, now=now)
    else:
        body = verify_profile_payload(payload.get("profile_data"), payload.get("profile_sig"),
                                      bot_token, max_age=3600, now=now)
        uid = body.get("id")
    if type(uid) is not int or uid != sender_id:
        raise ValueError("Mini App sender mismatch")
    return uid


def verify_init_data(init_data, bot_token, *, max_age=3600, now=None):
    """Verify Telegram WebApp initData (HMAC-SHA256, per Telegram docs).

    Returns the authenticated Telegram user id; raises ValueError otherwise.
    """
    import hashlib
    import hmac
    import time
    from urllib.parse import parse_qsl

    if not isinstance(init_data, str) or not 0 < len(init_data) <= 4096 or not bot_token:
        raise ValueError("Invalid initData")
    pairs = parse_qsl(init_data, keep_blank_values=True, strict_parsing=True)
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("Duplicate initData fields")
    received = fields.pop("hash", "")
    check = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
    secret = hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()
    expected = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, received):
        raise ValueError("Bad initData signature")
    auth_date = int(fields.get("auth_date", "0"))
    current = time.time() if now is None else now
    if not 0 <= current - auth_date <= max_age:
        raise ValueError("Stale initData")
    user = json.loads(fields.get("user", "null"))
    if not isinstance(user, dict) or not isinstance(user.get("id"), int) or isinstance(user["id"], bool):
        raise ValueError("initData has no user")
    return user["id"]


def init_data_user(init_data):
    """Name/username from initData that verify_init_data already accepted (display only, never authorisation)."""
    from urllib.parse import parse_qsl
    user = json.loads(dict(parse_qsl(init_data, keep_blank_values=True)).get("user", "null"))
    user = user if isinstance(user, dict) else {}
    name = " ".join(str(user[k]) for k in ("first_name", "last_name") if isinstance(user.get(k), str) and user[k])
    return {"name": name[:64], "username": user["username"][:32] if isinstance(user.get("username"), str) else ""}


# ------------------------------------------------------------------ web service (Nginx -> 127.0.0.1:8080)
MAX_UPLOAD = 25 * 1024 * 1024        # whole multipart body
MAX_REF_UPLOAD = 60 * 1024 * 1024    # ... of a video request with a reference clip (clip <= 50 MB + a photo; nginx client_max_body_size 60m)
MAX_IMAGE_FILE = 10 * 1024 * 1024    # one photo
MAX_EDIT_FORM_IMAGES = 2
MAX_FORM_IMAGES = 4   # browser image references (the photo editor still takes 1..2)
WEB_ACTIONS = ("generate", "photo_edit", "enhance_prompt", "text_request")
MAX_DOC_FILE = 5 * 1024 * 1024  # one attached document (text / pdf / docx) of a browser text request
FIELD_LIMITS = {"max_credits": 10, "confirmation": 64, "delivery": 8, "initData": 4096, "token": 300, "action": 20, "model": 40, "target_model": 40, "edit_tier": 10,
                "edit_preset": 20, "prompt": 49152, "request_id": 40, "ratio": 5, "resolution": 3, "lyrics": 4000, "count": 2, "duration": 3, "continue": 1, "length": 6, "reasoning": 6, "voice": 20, "role": 24, "audio": 1, "keep_ref_audio": 1, "trend": 9, "draft": 36, "narrations": 8192, "prev": 36, "scene": 1, "clips": 600, "crossfade": 1, "trims": 1200, "genre": 12, "hero": 1, "variants": 1, "picks": 32, "vmodel": 24, "subs": 1, "keyframes": 1, "camera": 8, "silent": 1}
MAX_VOICE_SAMPLE = 5 * 1024 * 1024   # one voice reference sample (MP3 / WAV, 10-15 s)
MAX_COVER_SAMPLE = 20 * 1024 * 1024  # one vocal demo for Suno Upload & Cover (MP3 / WAV, up to 2 minutes)
COVER_SECONDS = (3.0, 120.0)
MIN_VOICE_SAMPLE = 16 * 1024         # anything smaller cannot hold a few seconds of speech
WAV_SAMPLE_SECONDS = (5.0, 60.0)     # accepted length of a WAV sample (checked from the header; MP3 is limited by size)
REF_LIMITS = {"ref_image": MAX_IMAGE_FILE, "ref_target": MAX_IMAGE_FILE, "ref_video": 50 * 1024 * 1024, "ref_audio": 10 * 1024 * 1024}   # reference media of a video request (bytes per file)
VMODEL_FORM_HINT = {"faceswap_photo": "Замена лица: загрузите лицо-донора и целевое фото.",
                    "faceswap_video": "Замена лица: загрузите лицо-донора и целевое видео (2–30 секунд).",
                    "talking_photo": "Говорящее фото: загрузите фото персонажа и аудио с речью (2–30 секунд).",
                    "bg_remove": "Удаление фона: загрузите одно фото.", "upscale_4k": "Улучшение качества: загрузите одно фото.",
                    "try_on": "Примерка: загрузите фото модели и фото товара.", "clothing_change": "Смена одежды: загрузите фото человека."}
VIDEO_RATIOS = ("16:9", "9:16", "1:1")
IMAGE_RATIOS = ("auto", "1:1", "4:5", "3:4", "4:3", "16:9", "9:16")
STATIC_FILES = {"/gs-presets.js": "docs/gs-presets.js", "/gptstudio-boot.mp4": "docs/gptstudio-boot.mp4", "/gs-library.js": "docs/gs-library.js", "/gs-studio.js": "docs/gs-studio.js", "/gs-mobile.js": "docs/gs-mobile.js", "/gs-music.js": "docs/gs-music.js", "/gs-music.css": "docs/gs-music.css", "/gs-support.js": "docs/gs-support.js", "/gs-metrika.js": "docs/gs-metrika.js", "/gs-cutout.js": "docs/gs-cutout.js", "/gs-trend.js": "docs/gs-trend.js", "/static/trends/index.json": "static/trends/index.json", "/gs-support.css": "docs/gs-support.css", "/social-preview-v2.png": "social-preview-v2.png", "/social-preview-v3.jpg": "social-preview-v3.jpg", "/gptstudio-logo.svg": "brand/gptstudio-logo.svg", "/themes.css": "themes.css", "/favicon.svg": "favicon.svg", "/favicon.ico": "static/icons/favicon.ico", "/favicon-48.png": "static/icons/favicon-48.png", "/favicon-120.png": "static/icons/favicon-120.png", "/apple-touch-icon.png": "static/icons/apple-touch-icon.png"}  # explicit allowlist: nothing else is ever served from disk
PREVIEW_DIR = os.path.join("static", "trends", "previews")  # optional example thumbnails: <model|style key>.webp
PREVIEW_NAME = re.compile(r"[a-z0-9_]{1,40}\.webp")
VOICE_NAME = re.compile(r"[A-Za-z]{1,20}\.mp3")
VOICE_DIR = os.path.join("static", "voices")  # voice sample previews: <voice id>.mp3 (scripts/generate_voice_previews.py)
STYLE_DIR = os.path.join("static", "styles")  # composer «Стили» thumbnails: <style id>.webp (scripts/generate_style_previews.py)
REEL_DEMO_DIR = os.path.join("static", "reel-demos")  # «Рилсы и фильмы» showcase: index.json + frames / clips (scripts/make_reel_demo_manifest.py)
REEL_DEMO_TYPES = {"webp": "image/webp", "jpg": "image/jpeg", "png": "image/png", "mp4": "video/mp4", "json": "application/json"}
REEL_DEMO_NAME = re.compile(r"[a-z0-9_-]{1,40}\.(?:webp|jpg|png|mp4|json)")
log = logging.getLogger(__name__)


class FormError(ValueError):
    """A request problem that is safe to show to the client."""


async def read_form(reader, docs=None, samples=None, refs=None):
    """Stream a multipart body into ({field: str}, [image bytes]); every limit is enforced while reading.
    Documents (`files[]`) are collected as (file name, bytes) into the optional `docs` list, a voice sample (`sample`) into `samples`.
    Video reference media (`ref_image` / `ref_video` / `ref_audio`, one file each) go into the optional `refs` {name: bytes}."""
    fields, images, total = {}, [], 0
    while True:
        part = await reader.next()
        if part is None:
            break
        name = part.name
        is_doc = name == "files[]" and docs is not None
        is_sample = name == "sample" and samples is not None
        is_ref = name in REF_LIMITS and refs is not None
        limit = (MAX_DOC_FILE if is_doc else REF_LIMITS[name] if is_ref else MAX_COVER_SAMPLE if is_sample
                 else MAX_IMAGE_FILE if name in ("images[]", "images") else FIELD_LIMITS.get(name))
        if limit is None or (name in fields):
            raise FormError("Неизвестное поле запроса.")
        data = bytearray()
        while True:
            chunk = await part.read_chunk(65536)
            if not chunk:
                break
            data.extend(chunk)
            total += len(chunk)
            if len(data) > limit or total > (MAX_REF_UPLOAD if is_ref and name == "ref_video" or "ref_video" in (refs or {}) else MAX_UPLOAD):
                raise FormError("Слишком большой запрос (до 25 МБ, с видео-референсом — до 60 МБ, фото до 10 МБ).")
        if is_ref:
            if name in refs:
                raise FormError("Неизвестное поле запроса.")
            if data:
                refs[name] = bytes(data)
        elif is_sample:
            if samples:
                raise FormError("Загрузите один образец голоса.")
            if data:
                samples.append(bytes(data))
        elif is_doc:
            if len(docs) >= MAX_FORM_IMAGES:
                raise FormError("Можно прикрепить не больше 4 файлов.")
            if data:
                docs.append((part.filename or "", bytes(data)))
        elif name in ("images[]", "images"):
            if len(images) >= MAX_FORM_IMAGES:
                raise FormError("Можно прикрепить не больше 4 фото.")
            if data:
                images.append(bytes(data))
        else:
            try:
                fields[name] = data.decode("utf-8")
            except UnicodeDecodeError:
                raise FormError("Некорректный запрос.") from None
    if total > MAX_UPLOAD and "ref_video" not in (refs or {}):   # only a request that carries a reference clip may exceed the normal body limit
        raise FormError("Слишком большой запрос (до 25 МБ, фото до 10 МБ).")
    return fields, images


def authenticate_form(fields, bot_token, *, now=None):
    """Telegram user id proven by initData (HMAC) or a fresh server token; raises ValueError otherwise."""
    init_data = fields.get("initData", "")
    if init_data:
        return verify_init_data(init_data, bot_token, now=now)
    if fields.get("token"):
        return verify_token(fields["token"], bot_token, now=now)
    raise ValueError("No credentials")


def parse_small_int(fields, name, allowed):
    """Optional integer form field restricted to `allowed`; None when absent, FormError for anything else."""
    if name not in fields:
        return None
    raw = fields[name].strip()
    if not (raw.isascii() and raw.isdigit()) or int(raw) not in allowed:
        raise FormError("Некорректный параметр запроса.")
    return int(raw)


def sniff_audio_mime(data):
    """'audio/wav' | 'audio/mpeg' from the real signature (RIFF/WAVE, ID3 tag or an MPEG frame sync), else None."""
    head = bytes(data[:12])
    if head[:4] == b"RIFF" and head[8:12] == b"WAVE":
        return "audio/wav"
    if head[:3] == b"ID3" or (len(head) >= 2 and head[0] == 0xFF and head[1] & 0xE0 == 0xE0 and head[1] & 0x06 != 0):
        return "audio/mpeg"
    return None


def check_voice_sample(data):
    """(bytes, mime) of a voice reference sample or FormError: real MP3 / WAV, 16 KB..5 MB, a WAV of 5..60 s."""
    mime = sniff_audio_mime(data)
    if mime is None:
        raise FormError("Образец голоса: файл MP3 или WAV.")
    if not MIN_VOICE_SAMPLE <= len(data) <= MAX_VOICE_SAMPLE:
        raise FormError("Образец голоса: от 5 до 60 секунд речи, файл до 5 МБ.")
    if mime == "audio/wav":
        import io
        import wave
        try:
            with wave.open(io.BytesIO(data)) as handle:
                seconds = handle.getnframes() / float(handle.getframerate() or 1)
        except (wave.Error, EOFError, ZeroDivisionError):
            raise FormError("Образец голоса: не удалось прочитать WAV-файл.") from None
        if not WAV_SAMPLE_SECONDS[0] <= seconds <= WAV_SAMPLE_SECONDS[1]:
            raise FormError("Образец голоса: от 5 до 60 секунд речи.")
    return bytes(data), mime


_MP3_BITRATES = {  # kbit/s by MPEG version group and bitrate index (Layer III)
    "v1": (0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 0),
    "v2": (0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160, 0)}


def mp3_seconds(data):
    """Estimated length of an MP3 from its first Layer III frame header (exact for constant bitrate, an estimate for VBR); None if unreadable."""
    start = 0
    if data[:3] == b"ID3" and len(data) > 10:
        start = 10 + ((data[6] & 0x7F) << 21 | (data[7] & 0x7F) << 14 | (data[8] & 0x7F) << 7 | (data[9] & 0x7F))
    limit = min(len(data) - 4, start + 65536)
    for pos in range(start, limit):
        if data[pos] == 0xFF and data[pos + 1] & 0xE0 == 0xE0:
            version, layer, index = (data[pos + 1] >> 3) & 3, (data[pos + 1] >> 1) & 3, (data[pos + 2] >> 4) & 15
            if version == 1 or layer != 1 or index in (0, 15):
                continue
            kbps = _MP3_BITRATES["v1" if version == 3 else "v2"][index]
            return (len(data) - pos) * 8 / (kbps * 1000.0)
    return None


MP4_BRANDS = (b"isom", b"iso2", b"iso4", b"iso5", b"iso6", b"mp41", b"mp42", b"avc1", b"M4V ")


def _boxes(data, start, end):
    """(kind, payload start, payload end) of the ISO-BMFF boxes in data[start:end]; stops at the first broken one."""
    import struct
    pos = start
    while pos + 8 <= end:
        size, kind = struct.unpack(">I4s", data[pos:pos + 8])
        head = 8
        if size == 1 and pos + 16 <= end:
            size, head = struct.unpack(">Q", data[pos + 8:pos + 16])[0], 16
        elif size == 0:
            size = end - pos
        if size < head or pos + size > end:
            return
        yield kind, pos + head, pos + size
        pos += size


def mp4_seconds(data, mov=False):
    """Length of an MP4 (with `mov`, also QuickTime) from its real structure (`ftyp` brand + `moov/mvhd` duration / timescale) or None."""
    import struct
    if len(data) < 16 or data[4:8] != b"ftyp" or data[8:12] not in (*MP4_BRANDS, *((b"qt  ",) if mov else ())):
        return None
    for kind, begin, finish in _boxes(data, 0, len(data)):
        if kind != b"moov":
            continue
        for sub, b2, e2 in _boxes(data, begin, finish):
            if sub != b"mvhd" or e2 - b2 < 20:
                continue
            if data[b2] == 1 and e2 - b2 >= 32:
                scale, length = struct.unpack(">IQ", data[b2 + 20:b2 + 32])
            else:
                scale, length = struct.unpack(">II", data[b2 + 12:b2 + 20])
            return length / scale if scale else None
    return None


def mp4_dimensions(data):
    """(width, height) of the first video track of an MP4 / MOV from `moov/trak/tkhd` (16.16 fixed point; audio tracks declare 0 x 0) or None."""
    import struct
    for kind, begin, finish in _boxes(data, 0, len(data)):
        if kind != b"moov":
            continue
        for sub, b2, e2 in _boxes(data, begin, finish):
            if sub != b"trak":
                continue
            for leaf, b3, e3 in _boxes(data, b2, e2):
                if leaf == b"tkhd" and e3 - b3 >= 84:
                    w, h = struct.unpack(">II", data[e3 - 8:e3])
                    if w >> 16 and h >> 16:
                        return w >> 16, h >> 16
    return None


V2V_MIN_SIDE = 700   # fal rejects a source clip below 700 px (video_too_small)


VIDEO_CODECS = {b"vide": (b"avc1", b"avc3"), b"soun": (b"mp4a",)}   # H.264 / AAC
HEIF_BRANDS = (b"heic", b"heix", b"hevc", b"heif", b"mif1", b"msf1")


def foreign_codec(data):
    """True when a video / audio track of the MP4 declares a codec other than H.264 / AAC (a file without a track table is not judged)."""
    def child(start, end, name):
        return next(((b, e) for kind, b, e in _boxes(data, start, end) if kind == name), None)

    moov = child(0, len(data), b"moov")
    for kind, begin, finish in _boxes(data, *moov) if moov else ():
        mdia = child(begin, finish, b"mdia") if kind == b"trak" else None
        hdlr = mdia and child(*mdia, b"hdlr")
        codecs = hdlr and VIDEO_CODECS.get(data[hdlr[0] + 8:hdlr[0] + 12])
        if not codecs:
            continue
        box = mdia
        for name in (b"minf", b"stbl", b"stsd"):
            box = box and child(*box, name)
        if box and box[1] - box[0] >= 16 and data[box[0] + 12:box[0] + 16] not in codecs:
            return True
    return False


def photo_to_jpeg(data):
    """WEBP / HEIC photo -> upright, downscaled JPEG (Kie.ai takes only JPG / PNG)."""
    import io
    import anti_abuse as aa
    from PIL import Image, ImageOps
    try:
        if data[4:8] == b"ftyp":
            from pillow_heif import register_heif_opener
            register_heif_opener()
        with Image.open(io.BytesIO(data)) as image:
            if image.width * image.height > aa.MAX_PHOTO_PIXELS:
                raise ValueError("too many pixels")
            upright = ImageOps.exif_transpose(image).convert("RGB")
        upright.thumbnail((aa.MAX_PHOTO_SIDE, aa.MAX_PHOTO_SIDE), Image.LANCZOS)
        out = io.BytesIO()
        upright.save(out, "JPEG", quality=92)
    except Exception:   # corrupt file, decompression bomb or no HEIC decoder
        raise FormError(kie_client.FILE_TYPE_ERROR) from None
    return out.getvalue()


def check_reference_media(name, data, low, high, *, mov=False):
    """(bytes, mime, seconds-or-None) of one video reference file or FormError: a photo by its signature, an MP4 / MP3 / WAV by its real container
    and a length of low..high seconds (read from the file itself, never from the browser)."""
    from ai_provider import sniff_image_mime
    if name in ("ref_image", "ref_target"):
        mime = sniff_image_mime(data)
        if mime == "image/webp" or (data[4:8] == b"ftyp" and data[8:12] in HEIF_BRANDS):
            return photo_to_jpeg(data), "image/jpeg", None
        if not mime:
            raise FormError(kie_client.FILE_TYPE_ERROR)
        return bytes(data), mime, None
    if name == "ref_video":
        seconds = mp4_seconds(data, mov)
        if seconds is None or foreign_codec(data):
            raise FormError(f"{kie_client.FILE_TYPE_ERROR} Видео: MP4{' или MOV' if mov else ''} (H.264, звук AAC).")
        label, mime = "Референс-видео", "video/quicktime" if data[8:12] == b"qt  " else "video/mp4"
    else:
        mime = sniff_audio_mime(data)
        if mime is None:
            raise FormError("Референс-аудио: файл MP3 или WAV.")
        label = "Референс-аудио"
        if mime == "audio/wav":
            import io
            import wave
            try:
                with wave.open(io.BytesIO(data)) as handle:
                    seconds = handle.getnframes() / float(handle.getframerate() or 1)
            except (wave.Error, EOFError, ZeroDivisionError):
                raise FormError("Референс-аудио: не удалось прочитать WAV-файл.") from None
        else:
            seconds = mp3_seconds(data)
            if seconds is None:
                raise FormError("Референс-аудио: не удалось прочитать MP3-файл.")
    if not low <= seconds <= high:
        raise FormError(f"{label}: длительность от {low} до {high} секунд.")
    return bytes(data), mime, seconds


def check_cover_sample(data):
    """(bytes, mime) of a vocal demo for Suno Upload & Cover or FormError: real MP3 / WAV, 16 KB..20 MB, 3 s..2 min (a WAV from its header, an MP3 from its bitrate)."""
    mime = sniff_audio_mime(data)
    if mime is None:
        raise FormError("Запись вокала: файл MP3 или WAV.")
    if not MIN_VOICE_SAMPLE <= len(data) <= MAX_COVER_SAMPLE:
        raise FormError("Запись вокала: файл до 20 МБ и от 3 секунд до 2 минут.")
    if mime == "audio/wav":
        import io
        import wave
        try:
            with wave.open(io.BytesIO(data)) as handle:
                seconds = handle.getnframes() / float(handle.getframerate() or 1)
        except (wave.Error, EOFError, ZeroDivisionError):
            raise FormError("Запись вокала: не удалось прочитать WAV-файл.") from None
    else:
        seconds = mp3_seconds(data)
        if seconds is None:
            raise FormError("Запись вокала: не удалось прочитать MP3-файл.")
    if not COVER_SECONDS[0] <= seconds <= COVER_SECONDS[1] * 1.05:
        raise FormError("Запись вокала: от 3 секунд до 2 минут.")
    return bytes(data), mime


def validate_form(fields, images, *, browser=False, docs=(), samples=(), refs=None, telegram_studio=False):
    """Strict schema for POST /api/miniapp/generate; returns a normalised dict or raises FormError.
    Both modes accept text_request; browser mode refuses the Telegram-only prompt assistant."""
    from ai_provider import sniff_image_mime
    from models_catalog import (BROWSER_EDIT_ACTIONS, parse_edit_chain, EDIT_TIERS, edit_tier_enabled, IMAGE, IMAGE_WEB, MAX_IMAGE_COUNT, MUSIC_WEB, TEXT_BY_KEY, VIDEO, VIDEO_DURATIONS,
                                VIDEO_LONG, VIDEO_WEB, VOICE_KEYS, VOICE_WEB)
    IMAGE_ALL = (*IMAGE, *IMAGE_WEB) if browser else IMAGE  # fal.ai image models exist in the browser studio only
    action = fields.get("action")
    if browser and action in reel.ACTIONS:   # «Рилсо- и фильмомейкер»: its own strict schema, no files
        frame_cap = int(fields["keyframes"]) if action == reel.SCENE and fields.get("keyframes") in ("1", "2", "3") else 1
        if docs or samples or refs or len(images) > (frame_cap if action == reel.SCENE else action == reel.DRAFT):   # a scene takes its keyframes (1-3), a draft ONE main-character photo
            raise FormError("Неподдерживаемый параметр.")
        if not REQUEST_ID.fullmatch(fields.get("request_id", "")):
            raise FormError("Некорректный идентификатор запроса.")
        out = reel.validate_form(fields, FormError, hero=bool(images) and action == reel.DRAFT)
        if images and action == reel.DRAFT:
            mime = sniff_image_mime(images[0])
            if mime is None:
                raise FormError("Поддерживаются фото JPG, PNG и WEBP.")
            out["hero"] = (images[0], mime)
        elif images:
            seeded = bool(out.get("prev") or out.get("draft"))   # F1 comes from the previous clip / storyboard, so every file is F2 / F3
            if seeded and out.get("keyframes", 1) == 1:
                raise FormError("Выберите одно: свой кадр, продолжение сцены или кадр раскадровки.")
            typed = []
            for blob in images:
                kind = sniff_image_mime(blob)
                if kind is None:
                    raise FormError("Поддерживаются фото JPG, PNG и WEBP.")
                typed.append((blob, kind))
            if not seeded:
                out["start"] = typed.pop(0)
            if typed:
                out["frames"] = typed
        return out
    if action not in ((*WEB_ACTIONS[:2], "text_request") if browser else WEB_ACTIONS):
        raise FormError("Неподдерживаемое действие.")
    rid = fields.get("request_id", "")
    if not REQUEST_ID.fullmatch(rid):
        raise FormError("Некорректный идентификатор запроса.")
    prompt = fields.get("prompt", "").strip()
    media_max = WEB_MEDIA_PROMPT if browser else MAX_MEDIA_PROMPT
    if ("continue" in fields or "length" in fields or "reasoning" in fields or "role" in fields or "silent" in fields) and action != "text_request":
        raise FormError("Неподдерживаемый параметр.")
    out = {"action": action, "request_id": rid, "prompt": prompt}
    vmodel_specs = {s.key: s for s in (*IMAGE_WEB, *VIDEO_WEB) if s.provider == "vmodel"} if browser and action == "generate" else {}   # face swap / talking photo: files, the prompt is optional
    if not prompt and fields.get("model") in vmodel_specs:
        from models_catalog import VMODEL_DEFAULT_PROMPT, VMODEL_PROMPT_REQUIRED
        if fields["model"] in VMODEL_PROMPT_REQUIRED:
            raise FormError("Опишите, какую одежду нужно надеть.")
        prompt = out["prompt"] = VMODEL_DEFAULT_PROMPT.get(fields["model"]) or vmodel_specs[fields["model"]].title
    voice_specs = {s.key: s for s in VOICE_WEB} if browser and action == "generate" else {}
    cover = browser and action == "generate" and fields.get("model") == "suno" and bool(samples)   # Suno Upload & Cover: one vocal demo
    if ("voice" in fields or samples) and fields.get("model") not in voice_specs and not cover:
        raise FormError("Неподдерживаемый параметр.")
    if action == "photo_edit":
        if (not browser or telegram_studio) and len(prompt) > 500:
            raise FormError("Сократи инструкцию до 500 символов.")
        preset = fields.get("edit_preset", "")
        steps = parse_edit_chain(preset, browser)   # one scenario, or 2-3 chainable ones in one job (browser only); `upscale` only with its own tier
        if fields.get("edit_tier") not in (*EDIT_TIERS, "local") or steps is None or not edit_tier_enabled(fields.get("edit_tier")) or (steps == ["upscale"]) != (fields.get("edit_tier") == "upscale"):
            raise FormError("Выбери уровень и сценарий редактора.")
        if fields["edit_tier"] == "local" and not (browser and steps == ["rmbg"] and len(images) == 1 and fields.get("count", "1") == "1"
                                                   and sniff_image_mime(images[0]) == "image/png"):
            raise FormError("Быстрое удаление фона работает с одним фото в студии.")
        from models_catalog import VMODEL_PHOTOS
        exact = VMODEL_PHOTOS.get(steps[0]) if len(steps) == 1 else None
        if exact and (len(images) != exact or int(fields.get("count") or 1) > 1):
            raise FormError(f"Прикрепи {exact} фото." if exact > 1 else "Прикрепи 1 фото.")
        if not 1 <= len(images) <= MAX_EDIT_FORM_IMAGES or (len(images) != 1 and (len(steps) > 1 or steps == ["upscale"])):
            raise FormError("Прикрепи 1 фото." if len(steps) > 1 or steps == ["upscale"] else "Прикрепи 1 или 2 фото.")
        if len(prompt) > media_max or (any(BROWSER_EDIT_ACTIONS[k][2] for k in steps) and not prompt):
            raise FormError(f"Опиши, что изменить (до {media_max} символов).")
        mimes = [sniff_image_mime(data) for data in images]
        if not all(mimes):
            raise FormError("Поддерживаются фото JPG, PNG и WEBP.")
        out.update(edit_tier=fields["edit_tier"], edit_preset=preset, images=list(zip(images, mimes)))
        if "count" in fields:
            if not browser:
                raise FormError("Неподдерживаемый параметр.")
            out["count"] = parse_small_int(fields, "count", range(1, MAX_IMAGE_COUNT + 1))
        return out
    if docs and action != "text_request":
        raise FormError("Файлы можно прикреплять только к текстовому запросу.")
    text_files = action == "text_request"   # Studio and Mini App: photos for vision models, documents for any text model
    if text_files and len(images) + len(docs) > MAX_FORM_IMAGES:
        raise FormError("Можно прикрепить не больше 4 файлов.")
    video_specs = {s.key: s for s in (*VIDEO, *VIDEO_WEB, *VIDEO_LONG)}
    video_frame = (browser and action == "generate" and 1 <= len(images) <= 2
                   and fields.get("model") in video_specs)
    if video_frame and len(images) == 2:   # images[] = [first frame, last frame]: the slot must exist for this model and the clip must be one segment
        from models_catalog import video_units
        vspec = video_specs[fields["model"]]
        if "end_frame" not in vspec.inputs:
            raise FormError("Эта модель не поддерживает последний кадр.")
        if video_units(vspec, int(fields["duration"]) if str(fields.get("duration", "")).isdigit() else None) != 1:
            raise FormError("Последний кадр доступен только для видео 5 или 10 секунд.")
    if refs:   # reference media of a video request: only a model whose catalog `inputs` lists the slot, one 5/10 s clip, never together with start / end frames
        spec = {**video_specs, **vmodel_specs}.get(fields.get("model")) if browser and action == "generate" else None
        if spec is None:
            raise FormError("Неподдерживаемый параметр.")
        for name in refs:
            if name not in spec.inputs:
                raise FormError("Эта модель не принимает такой референс.")
        if images:
            raise FormError("Референсы нельзя сочетать с первым и последним кадром.")
        if "ref_audio" in refs and "ref_image" not in refs and "ref_video" not in refs:
            raise FormError("Референс-аудио нужно сочетать с картинкой или видео.")
        from models_catalog import MOTION_MODEL, REF_VIDEO_SECONDS, V2V_MODEL, video_units
        if spec.provider == "vmodel":   # exactly the model's two inputs; the clip's length / the speech is the product, never a 5/10 s slot
            if set(refs) != set(spec.inputs) or "duration" in fields:
                raise FormError(VMODEL_FORM_HINT[spec.key])
        elif spec.model == V2V_MODEL:   # Kling 4.0 Flash video-to-video: the source clip (3-20 s) is required, the photo optional; the clip's length is the price, not a 5/10 s slot
            if "ref_video" not in refs or "duration" in fields:
                raise FormError("Видео в видео: загрузите исходное видео (3–20 секунд).")
        elif spec.model == MOTION_MODEL:   # Kling 2.6 Motion Control: exactly the character photo + the driving clip (3-30 s); its length is the price
            if set(refs) != {"ref_image", "ref_video"} or "duration" in fields:
                raise FormError("Motion Control: загрузите фото персонажа и видео с движением.")
        elif video_units(spec, int(fields["duration"]) if str(fields.get("duration", "")).isdigit() else None) != 1:
            raise FormError("Референсы доступны только для видео 5 или 10 секунд.")
    image_refs = (action == "generate" and 1 <= len(images) <= MAX_FORM_IMAGES
                  and fields.get("model") in {s.key for s in IMAGE_ALL if s.ref_image})
    if image_refs and not browser:
        from models_catalog import ref_limit
        spec = next(s for s in IMAGE if s.key == fields["model"])
        if len(images) > ref_limit(spec):
            raise FormError("Слишком много фото для выбранной модели.")
    if images and not video_frame and not image_refs and not text_files:
        raise FormError("Фото принимает только фоторедактор, стартовый кадр видео и модели с загрузкой референса.")
    if action == "text_request":
        from models_catalog import CLAUDE_ALIASES
        if fields.get("model") in CLAUDE_ALIASES:   # a draft or preset that still names Claude 5.5
            fields = {**fields, "model": CLAUDE_ALIASES[fields["model"]]}
        if set(fields) - {"initData", "token", "action", "model", "request_id", "prompt", "continue", "length", "reasoning", "role", "silent"}:
            raise FormError("Неподдерживаемый параметр.")
        if "silent" in fields:  # browser only: a service prompt (e.g. the marketplace copywriter) that must not appear in the chat history
            if not browser or fields["silent"] != "1":
                raise FormError("Неподдерживаемый параметр.")
            out["silent"] = True
        if "role" in fields:  # browser only: a «Роль» of the chat; its prompt is looked up on the server by this id
            if not browser or not chat_roles.ROLE_ID.fullmatch(fields["role"]):
                raise FormError("Неподдерживаемый параметр.")
            out["role"] = fields["role"]
        if "continue" in fields:  # browser only: «Продолжить генерацию» keeps the previous answer in the context
            if not browser or fields["continue"] != "1":
                raise FormError("Неподдерживаемый параметр.")
            out["continue"] = True
        if "reasoning" in fields:  # browser only: the «🧠 Размышления» switch of a hybrid model
            if not browser or fields["reasoning"] not in ("0", "1", "low", "medium", "high") or fields.get("model") not in TEXT_BY_KEY:
                raise FormError("Неподдерживаемый параметр.")
            level = {"0": "", "1": "low"}.get(fields["reasoning"], fields["reasoning"])
            out["reasoning"] = level if level and reasoning_caps.mode(TEXT_BY_KEY[fields["model"]]) == "toggleable" else False
        text_max = MAX_TEXT_PROMPT
        if "length" in fields:  # browser only: answer length Короткий / Средний / Длинный also sets the input limit
            if not browser or fields["length"] not in TEXT_LENGTH_LIMITS:
                raise FormError("Неподдерживаемый параметр.")
            out["length"] = fields["length"]
        if browser:
            text_max = TEXT_LENGTH_LIMITS[out.get("length", DEFAULT_TEXT_LENGTH)]
        if not 1 <= len(prompt) <= text_max or fields.get("model") not in TEXT_BY_KEY:
            raise FormError(f"Введите вопрос (до {text_max} символов) и выберите модель."
                            + (" Для длинного текста выберите ответ «Средний» или «Длинный»." if browser and text_max < TEXT_LENGTH_LIMITS["long"] else ""))
        out["model"] = fields["model"]
        if images:
            if not TEXT_BY_KEY[fields["model"]].vision:
                raise FormError("Эта модель не принимает изображения. Выберите модель со зрением (GPT, Claude, Gemini) или уберите фото.")
            mimes = [sniff_image_mime(data) for data in images]
            if not all(mimes):
                raise FormError("Поддерживаются фото JPG, PNG и WEBP.")
            out["images"] = list(zip(images, mimes))
        if docs:
            from attachments import doc_ext
            if any(doc_ext(name) is None for name, _ in docs):
                raise FormError("Можно прикреплять фото и файлы .txt, .md, .csv, .json, .py, .js, .html, .pdf, .docx.")
            from attachments import safe_name
            out["docs"] = [(safe_name(name), data) for name, data in docs]   # only a sanitised base name travels further
        return out
    if fields.get("model") in voice_specs:  # Голос: text to read aloud (+ a preset speaker, or a reference sample for cloning)
        spec = voice_specs[fields["model"]]
        if not 1 <= len(prompt) <= spec.max_chars:
            raise FormError(f"Текст озвучки: от 1 до {spec.max_chars} символов.")
        if images or docs or set(fields) - {"initData", "token", "action", "model", "request_id", "prompt", "voice"}:
            raise FormError("Неподдерживаемый параметр.")
        out["model"] = spec.key
        if spec.key == "voice_tts":
            if samples or fields.get("voice") not in VOICE_KEYS:
                raise FormError("Выберите голос из списка.")
            out["voice"] = fields["voice"]
        else:
            if "voice" in fields or len(samples) != 1:
                raise FormError("Загрузите один образец голоса (MP3 или WAV, 10–15 секунд).")
            out["sample"] = check_voice_sample(samples[0])
        return out
    if not 1 <= len(prompt) <= media_max:
        raise FormError(f"Описание должно содержать от 1 до {media_max} символов.")
    if action == "generate" and not refs and fields.get("model") in vmodel_specs:
        raise FormError(VMODEL_FORM_HINT[fields["model"]])
    if action == "generate" and not refs and fields.get("model") == "kling4_v2v":
        raise FormError("Видео в видео: загрузите исходное видео (3–20 секунд).")
    if action == "generate" and not refs and fields.get("model") in ("kling26mc_720", "kling26mc_1080"):
        raise FormError("Motion Control: загрузите фото персонажа и видео с движением.")
    if action == "generate":
        music = browser and fields.get("model") in {s.key for s in MUSIC_WEB}
        if not music and fields.get("model") not in {s.key for s in (*IMAGE_ALL, *VIDEO, *((*VIDEO_WEB, *VIDEO_LONG) if browser else ()))}:
            raise FormError("Модель недоступна.")
        out["model"] = fields["model"]
        if "count" in fields:  # batch of photos (1..4): browser image models only
            if not browser or fields["model"] not in {s.key for s in IMAGE_ALL}:
                raise FormError("Неподдерживаемый параметр.")
            out["count"] = parse_small_int(fields, "count", range(1, MAX_IMAGE_COUNT + 1))
        if "duration" in fields:  # video length 5/10/20/30/60 s: browser video models only; the slot/length match is checked in WebJobs
            if not browser or fields["model"] not in {s.key for s in (*VIDEO, *VIDEO_WEB, *VIDEO_LONG)}:
                raise FormError("Неподдерживаемый параметр.")
            out["duration"] = parse_small_int(fields, "duration", VIDEO_DURATIONS)
        if music:
            import music_provider
            lyrics = fields.get("lyrics", "").strip()
            engine = fields["model"]
            style_limit = music_provider.STYLE_LIMIT.get(engine, 1000)
            if not telegram_studio:
                style_limit = min(style_limit, 1000)  # Keep the existing website form contract.
            if engine == "suno" and not lyrics and not cover and not music_provider.INSTRUMENTAL_HINT.search(prompt):
                style_limit = 500
            lyrics_limit = music_provider.LYRICS_LIMIT.get(engine, 3000)
            if len(prompt) > style_limit or len(lyrics) > lyrics_limit:
                raise FormError(f"Стиль музыки — до {style_limit} символов, текст песни — до {lyrics_limit}.")
            out["lyrics"] = lyrics
            if cover:
                if len(samples) != 1 or "voice" in fields or images:
                    raise FormError("Загрузите одну запись вокала.")
                out["sample"] = check_cover_sample(samples[0])
        elif "lyrics" in fields:
            raise FormError("Текст песни доступен только для музыки.")
        if refs:
            from models_catalog import FACESWAP_SECONDS, FACESWAP_VIDEO_MODEL, MOTION_MODEL, MOTION_SECONDS, TALKING_MODEL, TALKING_SECONDS, V2V_MODEL, V2V_SECONDS
            vs = {**video_specs, **vmodel_specs}.get(fields.get("model"))
            span = (V2V_SECONDS if vs and vs.model == V2V_MODEL else MOTION_SECONDS if vs and vs.model == MOTION_MODEL
                    else FACESWAP_SECONDS if vs and vs.model == FACESWAP_VIDEO_MODEL else TALKING_SECONDS if vs and vs.model == TALKING_MODEL else REF_VIDEO_SECONDS)
            out["refs"] = {name: check_reference_media(name, data, *span, mov=bool(vs) and vs.model == MOTION_MODEL) for name, data in refs.items()}
            if vs and vs.model == V2V_MODEL and "ref_video" in refs:   # before any reserve: fal refuses a source clip smaller than 700 px
                dims = mp4_dimensions(refs["ref_video"])
                if dims and min(dims) < V2V_MIN_SIDE:
                    raise FormError("Для режима «видео в видео» нужно исходное видео качеством от 720p (минимум 700 px по высоте/ширине).")
        if video_frame:
            mimes = [sniff_image_mime(data) for data in images]
            if not all(mimes):
                raise FormError("Поддерживаются фото JPG, PNG и WEBP.")
            out["images"] = list(zip(images, mimes))
        if image_refs:
            mimes = [sniff_image_mime(data) for data in images]
            if not all(mimes):
                raise FormError("Поддерживаются фото JPG, PNG и WEBP.")
            out["images"] = list(zip(images, mimes))
        browser_video = browser and fields.get("model") in {s.key for s in (*VIDEO, *VIDEO_WEB, *VIDEO_LONG)}
        if "ratio" in fields and browser_video:   # video aspect ratio (never changes the price); a start frame does not override it (4:3 photo + 9:16 for Reels)
            if fields["ratio"] not in VIDEO_RATIOS:
                raise FormError("Неподдерживаемый формат видео.")
            out["ratio"] = fields["ratio"]   # also with a start frame: the user may pick 9:16 for a 4:3 photo
        elif "ratio" in fields:  # image aspect ratio
            if fields["ratio"] not in IMAGE_RATIOS or fields["model"] not in {s.key for s in IMAGE_ALL}:
                raise FormError("Неподдерживаемый формат изображения.")
            out["ratio"] = fields["ratio"]
        if "audio" in fields:  # «Без звука» of a model whose sound is free (PixVerse V7); every other model is priced and sold with its own sound setting
            toggle = {s.key for s in (*VIDEO, *VIDEO_WEB, *VIDEO_LONG) if s.audio_toggle}
            if not browser or fields["audio"] not in ("0", "1") or fields.get("model") not in toggle:
                raise FormError("Неподдерживаемый параметр.")
            if fields["audio"] == "0":
                out["audio"] = False
        if "keep_ref_audio" in fields:   # «Сохранить звук»: the reference clip's own sound is muxed back; upstream is silent and priced as the silent slot
            if not browser_video or fields["keep_ref_audio"] != "1" or not {"ref_video", "ref_audio"} & set(out.get("refs") or {}):
                raise FormError("Неподдерживаемый параметр.")
            out["keep_ref_audio"] = True
            out["audio"] = False
        if "trend" in fields:   # «Повторить» of a trend card: the card's optional audio track is muxed onto the finished video (looked up on the server by this id)
            if not browser_video or not fields["trend"].isdigit() or not 0 < int(fields["trend"]) < 10 ** 9:
                raise FormError("Неподдерживаемый параметр.")
            out["trend"] = int(fields["trend"])
        if "resolution" in fields:   # image resolution tier: only a model that sells it (the price is re-quoted on the server)
            tiers_of = {s.key: s.resolutions for s in IMAGE_ALL}
            if not browser or fields["resolution"] not in tiers_of.get(fields.get("model"), ()):
                raise FormError("Это разрешение недоступно для выбранной модели.")
            out["resolution"] = fields["resolution"]
        return out
    pool = {s.key for s in (*IMAGE, *VIDEO)}
    if fields.get("model") not in TEXT_BY_KEY or fields.get("target_model") not in pool:
        raise FormError("Модель недоступна.")
    out.update(text_model=fields["model"], target_model=fields["target_model"])
    return out


FONT_DIR = os.path.join("static", "fonts")  # self-hosted fonts: no third-party request can stall first paint
FONT_NAME = re.compile(r"(?:fonts\.css|[a-z0-9-]{1,60}\.woff2)")
CUTOUT_DIR = os.path.join("static", "rmbg")  # self-hosted background removal (see static/rmbg/README.md)
CUTOUT_FILES = {"worker.js": "text/javascript", "ort.wasm.min.js": "text/javascript", "ort-wasm-simd-threaded.mjs": "text/javascript",
                "ort-wasm-simd-threaded.wasm": "application/wasm", "u2netp.onnx": "application/octet-stream"}


TREND_ROOT = os.path.join("static", "trends")   # index.json + one folder per 2D template (template.json, sprites, optional track.mp3)
TREND_FOLDER = re.compile(r"[a-z0-9-]{1,40}")
TREND_FILE = re.compile(r"[a-z0-9_-]{1,40}\.(png|webp|json|mp3)")
TREND_EXPORT_DEFAULT_CREDITS = 15


def trend_templates() -> set:
    """Ids listed in static/trends/index.json (adding a trend = a folder and one line there, no code)."""
    try:
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), TREND_ROOT, "index.json"), encoding="utf-8") as handle:
            return {item["id"] for item in json.load(handle)["templates"]}
    except (OSError, ValueError, KeyError, TypeError):
        return set()


def trend_export_credits() -> int:
    """TREND_EXPORT_CREDITS env: price of a watermark-free export, 0..1000 coins (0 = not sold, only the free watermarked export)."""
    raw = (os.getenv("TREND_EXPORT_CREDITS") or "").strip()
    return int(raw) if raw.isdigit() and int(raw) <= 1000 else TREND_EXPORT_DEFAULT_CREDITS


def build_web_app(bot_token, submit, *, root=None, catalog=None, platform=None, profile=None):
    """aiohttp application: static page + POST /api/miniapp/generate.

    `submit(uid, form)` (supplied by main.py) validates prices/balance, starts the background job and returns
    (http_status, json_body). Nothing here trusts a price or a balance from the client.
    `catalog()` (optional, supplied by main.py) returns the display-only storefront for GET /api/miniapp/catalog, which is public:
    it carries no user data and is never used to authorise a purchase (price and balance are re-checked on the server).
    """
    from aiohttp import web
    root = root or os.path.dirname(os.path.abspath(__file__))
    headers = {"Cache-Control": "no-cache", "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer"}

    def page(name, extra=None):
        try:
            with open(os.path.join(root, name), "rb") as handle:
                body = handle.read()
        except OSError:
            return web.Response(status=503, text="Service unavailable", headers=headers)
        extra = {**(extra or {}), **({"X-Robots-Tag": "noindex, follow"} if name == "index.html" else {})}  # Mini App shell is never a search result
        return web.Response(body=body, content_type="text/html", charset="utf-8", headers={**headers, **extra})

    web_on = bool(platform and platform.config.enabled)
    own_csp = {"Content-Security-Policy": "default-src 'self'; script-src 'self' 'unsafe-inline' 'wasm-unsafe-eval' https://yookassa.ru https://*.yookassa.ru https://yoomoney.ru https://*.yoomoney.ru; frame-src https://yookassa.ru https://*.yookassa.ru https://yoomoney.ru https://*.yoomoney.ru; worker-src 'self' blob:; style-src 'self' 'unsafe-inline' https://yookassa.ru https://*.yookassa.ru https://yoomoney.ru https://*.yoomoney.ru; font-src 'self' https://yookassa.ru https://*.yookassa.ru https://yoomoney.ru https://*.yoomoney.ru; "
                                          "img-src 'self' data: blob: https://yookassa.ru https://*.yookassa.ru https://yoomoney.ru https://*.yoomoney.ru; media-src 'self' blob:; connect-src 'self' blob: https://yookassa.ru https://*.yookassa.ru https://yoomoney.ru https://*.yoomoney.ru; frame-ancestors 'none'; base-uri 'none'"}

    metrika = (os.getenv("YANDEX_METRIKA_ID") or "").strip()
    if not re.fullmatch(r"\d{4,12}", metrika):
        metrika = ""   # optional counter: only a plain numeric id is ever injected
    if metrika:
        csp = own_csp["Content-Security-Policy"]
        for old, new in (("script-src 'self'", "script-src 'self' https://mc.yandex.ru https://yastatic.net"),
                         ("img-src 'self'", "img-src 'self' https://mc.yandex.ru"), ("connect-src 'self'", "connect-src 'self' https://mc.yandex.ru wss://mc.yandex.ru")):
            csp = csp.replace(old, new, 1)
        own_csp = {"Content-Security-Policy": csp}

    def metrika_page(name):
        """landing.html / app.html with the optional counter id in <head>; byte-identical to the file when YANDEX_METRIKA_ID is unset."""
        response = page(name, own_csp)
        if metrika and response.status == 200:
            response.body = response.body.replace(b"</head>", f'<meta name="gs-ym" content="{metrika}"></head>'.encode(), 1)
        return response

    async def index(request):
        # Telegram Web puts launch data in the fragment, invisible to aiohttp.
        # The landing page forbids framing, so its JS redirect cannot run there.
        if request.path == "/" and request.headers.get("Sec-Fetch-Dest") == "iframe":
            return page("index.html", {
                "Content-Security-Policy": "frame-ancestors https://web.telegram.org",
                "Vary": "Sec-Fetch-Dest",
            })
        # Telegram launches carry ?data/sig/tok (or a fragment the landing page redirects on): they always get the Mini App.
        if web_on and request.path != "/index.html" and not any(k in request.query for k in ("data", "sig", "tok")):
            if getattr(platform, "marketing", None) is not None:
                redirect = await platform.marketing.direct_web(request)
                if redirect is not None:
                    return redirect
            response = metrika_page("landing.html")
            response.headers["Vary"] = "Sec-Fetch-Dest"
            return response
        return page("index.html")

    async def miniapp(request):
        return page("index.html")

    async def workspace(request):
        # an ad click straight to /studio?utm_*#section is measured like one to the landing, then returns here
        if web_on and getattr(platform, "marketing", None) is not None and not any(k in request.query for k in ("data", "sig", "tok")):
            redirect = await platform.marketing.direct_web(request)
            if redirect is not None:
                return redirect
        return metrika_page("app.html")

    async def legacy_app(request):
        # old /app links (bookmarks, shared URLs, e-mails) keep working; query is kept, the #fragment is kept by the browser
        raise web.HTTPMovedPermanently("/studio" + (("?" + request.query_string) if request.query_string else ""), headers={"Cache-Control": "no-store"})

    async def robots_txt(request):
        # /miniapp and /studio stay crawlable on purpose: a robots Disallow would hide their noindex from the bot
        text = ("User-agent: *\nAllow: /\nDisallow: /api/\n"
                "Disallow: /r/\nDisallow: /healthz\n\nSitemap: https://gptstudioai.ru/sitemap.xml\n")
        return web.Response(text=text, content_type="text/plain", charset="utf-8", headers={**headers, "Cache-Control": "public, max-age=3600"})

    async def sitemap_xml(request):
        import datetime
        def lastmod(name):
            try:
                return datetime.datetime.fromtimestamp(os.path.getmtime(os.path.join(root, name)), datetime.timezone.utc).strftime("%Y-%m-%d")
            except OSError:
                return datetime.date.today().isoformat()
        rows = "".join(f"<url><loc>https://gptstudioai.ru{path}</loc><lastmod>{lastmod(f)}</lastmod><priority>{prio}</priority></url>"
                       for path, f, prio in (("/", "landing.html", "1.0"), ("/glossary", "glossary.html", "0.5")))
        return web.Response(text='<?xml version="1.0" encoding="UTF-8"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">' + rows + "</urlset>",
                            content_type="application/xml", charset="utf-8", headers={**headers, "Cache-Control": "public, max-age=3600"})

    async def glossary(request):
        return page("glossary.html", own_csp)

    async def legal(request):
        import legal_docs
        body = legal_docs.render(request.match_info.get("name") or "paysupport")
        if body is None:
            raise web.HTTPNotFound()
        return web.Response(text=body, content_type="text/html", headers=headers)

    async def static_file(request):
        name = STATIC_FILES.get(request.path)
        path = os.path.join(root, name) if name else None
        if not path or not os.path.isfile(path):
            raise web.HTTPNotFound()
        return web.FileResponse(path, headers={"Cache-Control": "public, max-age=86400", "X-Content-Type-Options": "nosniff"})

    async def preview_file(request):
        name = request.match_info["name"]
        path = os.path.join(root, PREVIEW_DIR, name)
        if not PREVIEW_NAME.fullmatch(name) or not os.path.isfile(path):
            raise web.HTTPNotFound()  # the page falls back to a themed placeholder
        return web.FileResponse(path, headers={"Cache-Control": "public, max-age=86400", "X-Content-Type-Options": "nosniff"})

    async def style_file(request):
        name = request.match_info["name"]
        path = os.path.join(root, STYLE_DIR, name)
        if not PREVIEW_NAME.fullmatch(name) or not os.path.isfile(path):
            raise web.HTTPNotFound()
        return web.FileResponse(path, headers={"Cache-Control": "public, max-age=86400", "X-Content-Type-Options": "nosniff"})

    async def reel_demo_file(request):
        name = request.match_info["name"]
        path = os.path.join(root, REEL_DEMO_DIR, name)
        if not REEL_DEMO_NAME.fullmatch(name) or not os.path.isfile(path):
            raise web.HTTPNotFound()  # the page falls back to the built-in demo set
        return web.FileResponse(path, headers={"Cache-Control": "public, max-age=3600", "X-Content-Type-Options": "nosniff", "Content-Type": REEL_DEMO_TYPES[name.rsplit(".", 1)[1]]})

    async def font_file(request):
        name = request.match_info["name"]
        path = os.path.join(root, FONT_DIR, name)
        if not FONT_NAME.fullmatch(name) or not os.path.isfile(path):
            raise web.HTTPNotFound()
        mime = "text/css" if name.endswith(".css") else "font/woff2"
        return web.FileResponse(path, headers={"Cache-Control": "public, max-age=31536000, immutable", "X-Content-Type-Options": "nosniff", "Content-Type": mime})

    async def voice_file(request):
        name = request.match_info["name"]
        path = os.path.join(root, VOICE_DIR, name)
        if not VOICE_NAME.fullmatch(name) or not os.path.isfile(path):
            raise web.HTTPNotFound()
        return web.FileResponse(path, headers={"Cache-Control": "public, max-age=86400", "X-Content-Type-Options": "nosniff", "Content-Type": "audio/mpeg"})

    async def cutout_file(request):
        name = request.match_info["name"]
        mime = CUTOUT_FILES.get(name)
        path = os.path.join(root, CUTOUT_DIR, name)
        if not mime or not os.path.isfile(path):
            raise web.HTTPNotFound()
        # explicit MIME: with nosniff a wrong guess would block the module / WASM
        return web.FileResponse(path, headers={"Cache-Control": "public, max-age=604800", "X-Content-Type-Options": "nosniff", "Content-Type": mime})

    async def trend_file(request):
        folder, name = request.match_info["folder"], request.match_info["name"]
        path = os.path.join(root, TREND_ROOT, folder, name)
        if not TREND_FOLDER.fullmatch(folder) or not TREND_FILE.fullmatch(name) or not os.path.isfile(path):
            raise web.HTTPNotFound()
        return web.FileResponse(path, headers={"Cache-Control": "public, max-age=3600", "X-Content-Type-Options": "nosniff"})

    async def health(request):
        return web.json_response({"ok": True})

    def reply(status, body):
        return web.json_response(body, status=status, headers={"Cache-Control": "no-store"})

    async def public_catalog(request):
        from models_catalog import BROWSER_EDIT_ACTIONS, CHAIN_PRESETS, MAX_CHAIN_STEPS, MAX_EDIT_IMAGES, compact_catalog, rmbg_local_credits
        try:
            items = await catalog() if catalog else []
        except Exception:
            log.exception("public catalog failed")
            items = []
        if not items:
            return web.json_response({"ok": False, "error": "Каталог временно недоступен."}, status=503, headers={"Cache-Control": "no-store"})
        presets = [{"key": k, "label": v[0], "needs_text": bool(v[2]), "chain": k in CHAIN_PRESETS} for k, v in BROWSER_EDIT_ACTIONS.items()]
        body = {"ok": True, "items": items, "c": compact_catalog(items), "edit_presets": presets, "rmbg_local_price": rmbg_local_credits(), "max_edit_images": MAX_EDIT_IMAGES, "max_ref_images": MAX_FORM_IMAGES,
                "max_chain_steps": MAX_CHAIN_STEPS}
        return web.json_response(body, headers={"Cache-Control": "public, max-age=30", "X-Content-Type-Options": "nosniff"})

    async def miniapp_profile(request):
        """POST {initData | token}: fresh balances/catalog/packages for the verified Telegram user (menu-button launches have no signed URL)."""
        if request.content_length is not None and request.content_length > 8192:
            return reply(413, {"ok": False, "error": "Некорректный запрос."})
        try:
            body = await request.json()
            if (not isinstance(body, dict) or not set(body) <= {"initData", "token"}
                    or any(not isinstance(v, str) for v in body.values())):
                raise ValueError("schema")
            uid = authenticate_form(body, bot_token)
        except (ValueError, TypeError, UnicodeError):
            return reply(401, {"ok": False, "error": "Данные приложения не приняты. Открой GPT Studio снова из бота."})
        if profile is None:
            return reply(503, {"ok": False, "error": "Профиль временно недоступен."})
        who = init_data_user(body["initData"]) if body.get("initData") else {"name": "", "username": ""}
        if body.get("initData") and getattr(platform, "marketing", None) is not None:
            # authenticate_form already checked HMAC and freshness of these exact bytes.
            from urllib.parse import parse_qsl
            start_param = dict(parse_qsl(body["initData"], keep_blank_values=True)).get("start_param")
            await platform.marketing_miniapp(uid, who, start_param)
        try:
            data = await profile(uid, who)
        except Exception:
            log.exception("miniapp profile failed")
            return reply(503, {"ok": False, "error": "Профиль временно недоступен."})
        if not data:
            return reply(404, {"ok": False, "error": "Аккаунт не найден. Отправь боту /start."})
        return reply(200, {"ok": True, "profile": data})

    async def mini_history(request):
        """Read-only access to the linked library. Require fresh Telegram proof, never a URL token."""
        from web_platform import decode_cursor, encode_cursor, public_job

        if request.content_type != "application/json":
            return reply(415, {"ok": False})
        if request.content_length is None or request.content_length > 8192:
            return reply(413, {"ok": False})
        try:
            body = await request.json()
            if not isinstance(body, dict) or not isinstance(body.get("initData"), str):
                raise ValueError()
            tid = verify_init_data(body.pop("initData"), bot_token)
        except (ValueError, TypeError, UnicodeError, RecursionError):
            return reply(401, {"ok": False})
        file_request = request.path.endswith("/file")
        if file_request:
            if (set(body) != {"id", "index"} or not isinstance(body["id"], str)
                    or type(body["index"]) is not int or body["index"] < 0):
                return reply(400, {"ok": False})
        else:
            if set(body) - {"cursor", "kind", "q"} or any(not isinstance(v, str) for v in body.values()):
                return reply(400, {"ok": False})
            kind, search = body.get("kind"), body.get("q", "")
            if kind not in (None, "", "text", "photo", "video", "music", "edit", "voice") or len(search) > 100:
                return reply(400, {"ok": False})
            cursor = decode_cursor(body["cursor"]) if body.get("cursor") else None
            if body.get("cursor") and not cursor:
                return reply(400, {"ok": False})
        try:
            uid = await platform.db.telegram_account(tid)
            if uid is None:
                return reply(403, {"ok": False})
            if file_request:
                return await platform.account_file(uid, body["id"], body["index"], preview=True)
            rows, more = await platform.db.list_generations(uid, 12, cursor, kind=kind, q=search)
            mark = await platform.watermark_job_id(uid)
            items = []
            for row in rows:
                job = public_job(row, mark)
                items.append({key: job[key] for key in ("id", "model", "model_name", "prompt", "status",
                                                        "created_at", "files", "text", "watermarked", "truncated")})
            return reply(200, {"ok": True, "items": items, "next": encode_cursor(rows[-1]) if more and rows else None})
        except Exception:
            log.exception("miniapp library unavailable")
            return reply(503, {"ok": False})

    async def queue_response(uid):
        from web_platform import model_title
        rows = await platform.db.list_generation_queue(uid)
        items = [{"id": str(row["id"]), "model_name": model_title(row["model_slot"]),
                      "status": "needs_review" if row["status"] == "reconciliation" and (row.get("error") or "").startswith("needs_review") else row["status"],
                      "created_at": row["created_at"].isoformat(), "refunded": bool(row.get("refunded"))}
                     for row in rows]
        return reply(200, {"ok": True, "items": items})

    async def browser_queue(request):
        # Bind the read to the session that rendered the page, including across tabs.
        uid, token = await platform.session(request)
        if uid is None or not token:
            return reply(401, {"ok": False})
        if not platform.writes_ok(request, token):
            return reply(403, {"ok": False})
        try:
            return await queue_response(uid)
        except Exception:
            log.exception("browser queue unavailable")
            return reply(503, {"ok": False})

    async def mini_queue(request):
        """Read-only shared website generation queue, authenticated by fresh Telegram initData."""

        if request.content_type != "application/json":
            return reply(415, {"ok": False})
        if request.content_length is None or request.content_length > 8192:
            return reply(413, {"ok": False})
        try:
            body = await request.json()
            if (not isinstance(body, dict) or set(body) != {"initData"}
                    or not isinstance(body["initData"], str)):
                return reply(400, {"ok": False})
            tid = verify_init_data(body["initData"], bot_token)
        except (ValueError, TypeError, UnicodeError, RecursionError):
            return reply(401, {"ok": False})
        try:
            uid = await platform.db.telegram_account(tid)
            if uid is None:
                return reply(403, {"ok": False})
            return await queue_response(uid)
        except Exception:
            log.exception("miniapp queue unavailable")
            return reply(503, {"ok": False})

    async def handoff_create(request):
        """Store only an authenticated Telegram user's draft, never start a job."""
        import asyncio
        import base64
        import request_store
        import models_catalog as mc
        from anti_abuse import shrink_image, ImageRejected
        from web_platform import client_ip

        guard = getattr(platform, "guard", None)
        if guard is not None and not guard.ip_allowed(client_ip(request)):
            return reply(429, {"ok": False, "error": ERR_IP})
        if request.content_length is not None and request.content_length > MAX_UPLOAD:
            return reply(413, {"ok": False, "error": "Общий размер запроса превышает 25 МБ."})
        if not request.content_type.startswith("multipart/"):
            return reply(415, {"ok": False, "error": "Некорректный запрос."})
        try:
            fields, images = await read_form(await request.multipart())
        except (FormError, ValueError, AssertionError, KeyError):
            return reply(400, {"ok": False, "error": "Некорректный черновик."})
        try:
            tid = authenticate_form(fields, bot_token)
        except (ValueError, TypeError, UnicodeError):
            return reply(401, {"ok": False, "error": "Открой GPT Studio снова из бота."})
        try:
            if await platform.db.telegram_account(tid) is None:
                return reply(403, {"ok": False, "error": "Сначала отправь боту /start."})
            if set(fields) - {"initData", "token", "model", "prompt", "count", "duration", "ratio"}:
                raise FormError("Неподдерживаемый параметр.")
            model = next((s for s in (*mc.IMAGE, *mc.VIDEO) if s.key == fields.get("model")), None)
            if model is None or model.bot_only or model.web_only:
                raise FormError("Модель недоступна.")
            if model.kind == "image" and ("duration" in fields or len(images) > mc.ref_limit(model)):
                raise FormError("Некорректные параметры изображения.")
            if model.kind == "video" and ("count" in fields or len(images) > 1):
                raise FormError("Некорректные параметры видео.")
            form = validate_form({**fields, "action": "generate", "request_id": "handoff-draft"}, images, browser=True)
            count = form.get("count", 1)
            duration = form.get("duration", 0)
            if count not in (1, 2, 4):
                raise FormError("Выбери 1, 2 или 4 изображения.")
            if duration and (model.kind != "video" or mc.video_units(mc.stitch_slot(model) or model, duration) in (None, 1)):
                raise FormError("Эта модель не поддерживает выбранную длительность.")
            draft = {"mode": model.kind, "model": model.key, "prompt": form["prompt"],
                     "count": count, "duration": duration}
            if model.kind == "image" and "ratio" in form:
                draft["ratio"] = form["ratio"]
            if images and model.kind == "image":
                draft["refs"] = []
                total = 0
                for data in images:
                    photo, mime = await asyncio.to_thread(shrink_image, data)
                    total += len(photo)
                    if len(photo) > MAX_IMAGE_FILE or total > MAX_UPLOAD:
                        raise FormError("Уменьши размер фотографий.")
                    draft["refs"].append({"mime": mime, "data": base64.b64encode(photo).decode("ascii")})
            elif images:
                frame, mime = await asyncio.to_thread(shrink_image, images[0])
                if len(frame) > MAX_IMAGE_FILE:
                    raise FormError("Стартовый кадр слишком большой.")
                draft["frame"] = {"mime": mime, "data": base64.b64encode(frame).decode("ascii")}
            ident = await request_store.put_latest("studio_handoff", tid, draft)
            return reply(201, {"ok": True, "id": ident, "expires_in": request_store.TTL})
        except (FormError, ImageRejected) as error:
            return reply(400, {"ok": False, "error": str(error)})
        except Exception:
            log.exception("studio handoff store failed")
            return reply(503, {"ok": False, "error": "Не удалось сохранить черновик. Повтори попытку."})

    async def handoff_read(request):
        """Read only for a browser session linked to the same Telegram identity."""
        import request_store
        uid, token = await platform.session(request)
        if uid is None:
            return reply(401, {"ok": False, "error": "Войди через связанный Telegram-аккаунт."})
        if not platform.writes_ok(request, token):
            return reply(403, {"ok": False, "error": "Запрос отклонён."})
        try:
            if request.content_length is not None and request.content_length > 1024:
                raise ValueError("size")
            body = await request.json()
            if (not isinstance(body, dict) or set(body) != {"id"} or not isinstance(body["id"], str)
                    or not re.fullmatch(r"[A-Za-z0-9_-]{22}", body["id"])):
                raise ValueError("schema")
        except (ValueError, TypeError, UnicodeError):
            return reply(400, {"ok": False, "error": "Некорректный идентификатор черновика."})
        try:
            tid = await platform.db.account_telegram_id(uid)
            draft = await request_store.peek_latest("studio_handoff", tid, body["id"]) if tid is not None else None
        except Exception:
            log.exception("studio handoff read failed")
            return reply(503, {"ok": False, "error": "Черновик временно недоступен."})
        if draft is None:
            return reply(404, {"ok": False, "error": "Черновик истёк или принадлежит другому аккаунту. Войди через тот же Telegram или открой новый черновик."})
        return reply(200, {"ok": True, "draft": draft})

    async def generate(request):
        if request.content_length is not None and request.content_length > MAX_REF_UPLOAD + 65536:   # the exact limit (25 MB, or 60 MB with a reference clip) is enforced while streaming
            return reply(413, {"ok": False, "error": "Слишком большой запрос (до 25 МБ, с видео-референсом — до 60 МБ)."})
        if not request.content_type.startswith("multipart/"):
            return reply(415, {"ok": False, "error": "Некорректный запрос."})
        try:
            docs, samples, refs = [], [], {}
            fields, images = await read_form(await request.multipart(), docs, samples, refs)
        except FormError as error:
            return reply(400, {"ok": False, "error": str(error)})
        except (ValueError, AssertionError, KeyError):
            return reply(400, {"ok": False, "error": "Некорректный запрос."})
        # Telegram credentials (even invalid ones) are never replaced by a cookie: browser mode only without them.
        browser = not (fields.get("initData") or fields.get("token"))
        run = submit
        if browser:
            uid, token = await platform.session(request) if web_on else (None, None)
            if uid is None:
                return reply(401, {"ok": False, "error": "Войдите, чтобы запустить генерацию."})
            if not platform.writes_ok(request, token):
                return reply(403, {"ok": False, "error": "Запрос отклонён."})
            if platform.jobs is None:
                return reply(503, {"ok": False, "error": "Генерация в браузере пока не включена."})
            from web_platform import client_ip
            guard = getattr(platform, "guard", None)
            if guard is not None and not guard.ip_allowed(client_ip(request)):
                return reply(429, {"ok": False, "error": ERR_IP})
            run = platform.jobs.submit
        else:
            try:
                uid = authenticate_form(fields, bot_token)
            except (ValueError, TypeError, UnicodeError):
                return reply(401, {"ok": False, "error": "Данные приложения не приняты. Открой GPT Studio снова из бота."})
        if fields.get("action", "").startswith("preset_"):
            import video_presets
            if fields["action"] not in video_presets.ACTIONS or docs or samples or refs:
                return reply(400, {"ok": False, "error": "Проверьте параметры тренда."})
            if not web_on or platform.jobs is None:
                return reply(503, {"ok": False, "error": "Видеотренды временно недоступны."})
            tid = None
            if not browser:
                from web_platform import client_ip
                guard = getattr(platform, "guard", None)
                if guard is not None and not guard.ip_allowed(client_ip(request)):
                    return reply(429, {"ok": False, "error": ERR_IP})
                tid = uid
                uid = await platform.db.telegram_account(tid)
                if uid is None:
                    return reply(403, {"ok": False, "error": "Сначала отправь боту /start."})
                delivery = fields.pop("delivery", "both")
                if delivery not in ("library", "both") or (delivery == "library" and not fields.get("initData")):
                    return reply(400, {"ok": False, "error": "Проверьте способ получения результата."})
                if delivery == "library":
                    tid = None
            try:
                return reply(*await video_presets.handle(platform, uid, fields, images, tid))
            except Exception:
                log.exception("preset request failed")
                return reply(500, {"ok": False, "error": "Проверьте библиотеку перед повторной попыткой."})
        if "confirmation" in fields:
            return reply(400, {"ok": False, "error": "Неподдерживаемый параметр."})
        limit = fields.pop("max_credits", None)
        if limit is not None:
            if (browser or fields.get("action") not in ("generate", "photo_edit")
                    or not limit.isascii() or not limit.isdecimal() or not 1 <= int(limit) <= 2147483647):
                return reply(400, {"ok": False, "error": "Проверь стоимость запроса."})
            limit = int(limit)
        delivery = fields.pop("delivery", None)
        inline = not browser and fields.get("action") == "enhance_prompt" and delivery in ("inline", "status")
        if inline:
            if set(fields) - {"initData", "token", "action", "request_id", "model", "target_model", "prompt"} or images or docs or samples or refs:
                return reply(400, {"ok": False, "error": "Помощник принимает только текст."})
            if web_on:
                from web_platform import client_ip
                guard = getattr(platform, "guard", None)
                if guard is not None and not guard.ip_allowed(client_ip(request)):
                    return reply(429, {"ok": False, "error": ERR_IP})
        elif delivery is not None:
            if browser or delivery not in ("both", "library") or fields.get("action") not in ("generate", "photo_edit", "text_request"):
                return reply(400, {"ok": False, "error": "Проверьте способ получения результата."})
            if not web_on or platform.jobs is None or (delivery == "library" and not fields.get("initData")):
                return reply(409, {"ok": False, "error": "Откройте приложение заново из Telegram."})
            from web_platform import client_ip
            guard = getattr(platform, "guard", None)
            if guard is not None and not guard.ip_allowed(client_ip(request)):
                return reply(429, {"ok": False, "error": ERR_IP})
            tid = uid
            uid = await platform.db.telegram_account(tid)
            if uid is None:
                return reply(403, {"ok": False, "error": "Сначала отправь боту /start."})

            async def run(uid, form):
                return await platform.jobs.submit(uid, form, telegram_id=tid if delivery == "both" else None,
                                                  **({"max_credits": limit} if limit is not None else {}))
        try:
            form = validate_form(fields, images, browser=browser or (bool(delivery) and not inline), docs=docs, samples=samples, refs=refs,
                                 telegram_studio=not browser and delivery in ("both", "library"))
            if limit is not None and not delivery:
                form["_max_credits"] = limit
            if inline:
                form["_enhance_delivery"] = delivery
            elif delivery:
                form["_telegram"] = True
            if not browser and not delivery and form["action"] == "text_request" and form.get("images"):
                import asyncio
                from anti_abuse import shrink_image, ImageRejected
                try:   # real signature, size and pixel limits before anything is billed (same as the Studio path)
                    form["images"] = [await asyncio.to_thread(shrink_image, raw) for raw, _ in form["images"]]
                except ImageRejected as error:
                    raise FormError(str(error)) from error
            if not browser and not delivery and form["action"] == "generate" and images:
                import asyncio
                from anti_abuse import shrink_image, ImageRejected
                try:
                    form["images"] = [await asyncio.to_thread(shrink_image, raw) for raw in images]
                except ImageRejected as error:
                    raise FormError(str(error)) from error
        except FormError as error:
            return reply(400, {"ok": False, "error": str(error)})
        if browser:
            form["_ip"] = client_ip(request)  # trial anti-abuse only (hashed before it is stored); never part of the request fingerprint
        try:
            status, body = await run(uid, form)
        except Exception:
            log.exception("web submit failed")
            return reply(500, {"ok": False, "error": "Статус запроса неизвестен. Повтори тот же запрос, не создавая новый."})
        return reply(status, body)

    app = web.Application(client_max_size=MAX_UPLOAD)
    app.router.add_get("/", index)
    app.router.add_get("/index.html", index)
    app.router.add_get("/miniapp", miniapp)
    if web_on:
        app.router.add_get("/studio", workspace)
        app.router.add_get("/app", legacy_app)
        app.router.add_get("/legal/{name}", legal)
        app.router.add_get("/paysupport", legal)
        app.router.add_get("/glossary", glossary)
        platform.install(app)
        import studio_drafts
        studio_drafts.install(app, platform, bot_token)
        app.router.add_post("/api/web/queue", browser_queue)
        app.router.add_post("/api/miniapp/queue", mini_queue)
        app.router.add_post("/api/miniapp/history", mini_history)
        app.router.add_post("/api/miniapp/history/file", mini_history)
        app.router.add_post("/api/miniapp/handoff", handoff_create)
        app.router.add_post("/api/miniapp/handoff/read", handoff_read)
    app.router.add_get("/healthz", health)
    app.router.add_get("/robots.txt", robots_txt)
    app.router.add_get("/sitemap.xml", sitemap_xml)
    for path in STATIC_FILES:
        app.router.add_get(path, static_file)
    app.router.add_get("/static/trends/previews/{name}", preview_file)
    app.router.add_get("/static/trends/{folder}/{name}", trend_file)
    app.router.add_get("/static/styles/{name}", style_file)
    app.router.add_get("/static/fonts/{name}", font_file)
    app.router.add_get("/static/voices/{name}", voice_file)
    app.router.add_get("/static/reel-demos/{name}", reel_demo_file)
    app.router.add_get("/static/rmbg/{name}", cutout_file)
    app.router.add_get("/api/miniapp/catalog", public_catalog)
    app.router.add_post("/api/miniapp/generate", generate)
    app.router.add_post("/api/miniapp/profile", miniapp_profile)
    return app


async def start_web_server(app, host="0.0.0.0", port=8080):
    """Run the aiohttp site next to the bot's polling loop; returns the runner (await runner.cleanup() on exit)."""
    from aiohttp import web
    runner = web.AppRunner(app, access_log=None, shutdown_timeout=2.0)
    await runner.setup()
    await web.TCPSite(runner, host, port).start()
    return runner
