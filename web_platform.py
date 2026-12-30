"""Sprint 6 browser platform: cookie sessions, e-mail OTP, Yandex ID OAuth and the per-account history API.

Everything here is additive and switched off unless WEB_PLATFORM_ENABLED=1 (see web_auth.WebConfig); the Telegram
Mini App routes in mini_app.py never depend on it. Prices, balances and ownership always come from the server.
"""
import re
import asyncio
import base64
import hashlib
import hmac
import ipaddress
import json
import logging
import os
import smtplib
import uuid
import ssl
import html as htmllib
from email.message import EmailMessage
from email.utils import formataddr
from urllib.parse import urlencode

from aiohttp import web

import anti_abuse as aa
import chat_roles
import projects as proj
import reel
import trend_import as ti
import mini_app
import models_catalog as mc
import price_experiments
import signed_input
from database import BudgetExceeded, TELEGRAM_LINK_BONUS, THEME_ALIASES, THEMES
import moderation
import web_auth as wa
import support_media
import support_chat as sc
import legal_docs
import payment_gateways as pg
import nalog_receipts
from web_admin import AdminMixin, web_label, not_found, VIRTUAL_BASE
from ai_provider import AIError
from web_jobs import SAFE_ERROR, TRIAL_MODEL, split_error
from web_storage import ResultStorage

log = logging.getLogger(__name__)
NO_STORE = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer"}
YANDEX_AUTHORIZE = "https://oauth.yandex.ru/authorize"
YANDEX_TOKEN = "https://oauth.yandex.ru/token"
YANDEX_INFO = "https://login.yandex.ru/info?format=json"
GOOGLE_AUTHORIZE = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN = "https://oauth2.googleapis.com/token"
GOOGLE_INFO = "https://openidconnect.googleapis.com/v1/userinfo"
GENERIC_CODE_ERROR = "Неверный или просроченный код."
STOP_REASONS = ("completed", "budget_cap", "insufficient_balance")  # why a text answer ended (see WebBackend.text)


def reply(status, body, headers=None):
    return web.json_response(body, status=status, headers={**NO_STORE, **(headers or {})})


OTP_TTL_MINUTES = 10


def build_otp_message(config, to, code):
    msg = EmailMessage()
    msg["Subject"], msg["From"], msg["To"] = "Код входа GPT Studio", formataddr(("GPT Studio", config.email_from)), to
    msg.set_content(f"Ваш код входа в GPT Studio: {code}\n\nКод действует {OTP_TTL_MINUTES} минут. "
                    "Никому его не сообщайте. Если вы не запрашивали код, просто проигнорируйте письмо.")
    msg.add_alternative(
        '<div style="background:#0b0b0e;padding:24px 12px;font-family:Arial,Helvetica,sans-serif">'
        '<div style="max-width:440px;margin:0 auto;padding:28px 24px;background:#141418;border:1px solid #26262d;border-radius:16px;color:#f2f2f5">'
        '<div style="font-size:22px;font-weight:700;color:#ffb87f;margin:0 0 4px">GPT Studio</div>'
        '<div style="font-size:13px;color:#a9a9b3;margin:0 0 20px">Нейросети для текста, картинок, видео и музыки в одном месте</div>'
        '<p style="margin:0 0 10px;font-size:15px">Ваш код входа:</p>'
        f'<div style="font-size:38px;letter-spacing:10px;font-weight:700;padding:16px 0;text-align:center;background:#1d1d24;border-radius:12px;color:#fff">{code}</div>'
        f'<p style="margin:18px 0 0;font-size:13px;color:#a9a9b3">Код действует {OTP_TTL_MINUTES} минут. Никому его не сообщайте. '
        "Если вы не запрашивали код, просто проигнорируйте это письмо.</p>"
        '<p style="margin:18px 0 0;font-size:13px"><a href="https://gptstudioai.ru" style="color:#ffb87f;text-decoration:none">gptstudioai.ru</a> · support@gptstudioai.ru</p>'
        '</div></div>', subtype="html")
    return msg


def build_receipt_message(config, to, url, rub):
    msg = EmailMessage()
    msg["Subject"], msg["From"], msg["To"] = "Ваш чек GPT Studio", formataddr(("GPT Studio", config.email_from)), to
    msg.set_content(f"Спасибо за пополнение на {rub:.2f} ₽. Чек самозанятого (ФНС «Мой налог»): {url}\n\nТакже он доступен в Настройки → История операций.")
    msg.add_alternative(
        '<div style="background:#0b0b0e;padding:24px 12px;font-family:Arial,Helvetica,sans-serif">'
        '<div style="max-width:440px;margin:0 auto;padding:28px 24px;background:#141418;border:1px solid #26262d;border-radius:16px;color:#f2f2f5">'
        '<div style="font-size:22px;font-weight:700;color:#ffb87f;margin:0 0 16px">GPT Studio</div>'
        f'<p style="margin:0 0 14px;font-size:15px">Спасибо за пополнение на {rub:.2f} ₽. Ваш чек самозанятого готов.</p>'
        f'<p style="margin:0 0 14px"><a href="{url}" style="color:#ffb87f;font-size:15px">Открыть чек ↗</a></p>'
        '<p style="margin:0;font-size:13px;color:#a9a9b3">Чек также доступен в «Настройки → История операций».</p>'
        '</div></div>', subtype="html")
    return msg


def _smtp_send(config, msg):
    if config.smtp_ssl:
        smtp = smtplib.SMTP_SSL(config.smtp_host, config.smtp_port, timeout=15, context=ssl.create_default_context())
    else:
        smtp = smtplib.SMTP(config.smtp_host, config.smtp_port, timeout=15)
    with smtp:
        if not config.smtp_ssl:
            smtp.starttls(context=ssl.create_default_context())
        if config.smtp_user:
            smtp.login(config.smtp_user, config.smtp_password)
        smtp.send_message(msg)


def send_email_sync(config, to, code):
    _smtp_send(config, build_otp_message(config, to, code))


async def send_email(config, to, code):
    await asyncio.to_thread(send_email_sync, config, to, code)


async def send_receipt_email(config, to, url, rub):
    await asyncio.to_thread(_smtp_send, config, build_receipt_message(config, to, url, rub))


async def yandex_exchange(config, code, verifier):
    """Code -> access token -> verified profile. Returns {'id', 'name'}; raises on any failure (never logs tokens)."""
    import aiohttp
    timeout = aiohttp.ClientTimeout(total=15, connect=8)
    async with aiohttp.ClientSession(timeout=timeout, trust_env=False) as session:
        async with session.post(YANDEX_TOKEN, data={
                "grant_type": "authorization_code", "code": code, "client_id": config.yandex_id,
                "client_secret": config.yandex_secret, "code_verifier": verifier}, allow_redirects=False) as r:
            if r.status != 200:
                raise ValueError("token")
            token = (await r.json()).get("access_token")
        if not isinstance(token, str) or not token:
            raise ValueError("token")
        async with session.get(YANDEX_INFO, headers={"Authorization": f"OAuth {token}"}, allow_redirects=False) as r:
            if r.status != 200:
                raise ValueError("info")
            info = await r.json()
    subject = info.get("id")
    if not isinstance(subject, str) or not subject:
        raise ValueError("subject")
    return {"id": subject, "name": info.get("display_name") or info.get("real_name") or ""}


async def google_exchange(config, code, verifier):
    """Code -> access token -> userinfo. Returns {'id', 'name', 'email', 'email_verified'}; raises on failure (never logs tokens)."""
    import aiohttp
    timeout = aiohttp.ClientTimeout(total=15, connect=8)
    async with aiohttp.ClientSession(timeout=timeout, trust_env=False) as session:
        async with session.post(GOOGLE_TOKEN, data={
                "grant_type": "authorization_code", "code": code, "client_id": config.google_id, "client_secret": config.google_secret,
                "redirect_uri": config.google_redirect, "code_verifier": verifier}, allow_redirects=False) as r:
            if r.status != 200:
                raise ValueError("token")
            token = (await r.json()).get("access_token")
        if not isinstance(token, str) or not token:
            raise ValueError("token")
        async with session.get(GOOGLE_INFO, headers={"Authorization": f"Bearer {token}"}, allow_redirects=False) as r:
            if r.status != 200:
                raise ValueError("info")
            info = await r.json()
    subject = info.get("sub")
    if not isinstance(subject, str) or not subject:
        raise ValueError("subject")
    return {"id": subject, "name": info.get("name") or "", "email": info.get("email") if isinstance(info.get("email"), str) else "",
            "email_verified": info.get("email_verified") is True}


def _sign(config, value):
    return hmac.new(config.session_secret.encode(), b"oauth:" + value.encode(), hashlib.sha256).hexdigest()


def trusted_proxy(ip):
    """Is the immediate peer our own reverse proxy? TRUSTED_PROXY_IPS = comma-separated IPs / CIDRs, loopback by default."""
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    addr = getattr(addr, "ipv4_mapped", None) or addr
    for item in (os.getenv("TRUSTED_PROXY_IPS", "").strip() or "127.0.0.1,::1").split(","):
        try:
            if addr in ipaddress.ip_network(item.strip(), strict=False):
                return True
        except ValueError:
            continue
    return False


def client_ip(request):
    ip = request.remote or ""
    if trusted_proxy(ip):
        return (request.headers.get("X-Real-IP") or ip)[:45]  # set by our own Nginx only
    return ip[:45]


def encode_cursor(row):
    return base64.urlsafe_b64encode(f"{row['created_at'].isoformat()}|{row['id']}".encode()).decode().rstrip("=")


def decode_cursor(raw):
    try:
        stamp, ident = base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)).decode().split("|")
        import uuid
        from datetime import datetime
        datetime.fromisoformat(stamp)
        uuid.UUID(ident)
        return stamp, ident
    except (ValueError, UnicodeError):
        return None


SITE_TRENDS_PUBLIC_CAP = 200  # safety cap of /api/public/site-trends; the whole catalog is shown below it
TREND_PENDING_LIMIT = 10  # unmoderated submissions of one account
MEDIA_MIMES = {"image/png": "image", "image/jpeg": "image", "image/webp": "image", "video/mp4": "video", "audio/mpeg": "music", "audio/wav": "music"}


def admin_ids():
    return {int(x) for x in (p.strip() for p in os.getenv("ADMIN_IDS", os.getenv("ADMIN_ID", "")).split(",")) if x.isdigit()}


def admin_emails():
    return {x.strip().lower() for x in os.getenv("WEB_ADMIN_EMAILS", "").split(",") if x.strip()}


def work_kind(row):
    """'image' | 'video' | 'music' from the first stored file of a finished work, else None."""
    files = ((row.get("result") or {}).get("files") or []) if isinstance(row.get("result"), dict) else []
    return MEDIA_MIMES.get(files[0].get("mime")) if files and isinstance(files[0], dict) else None


def cover_index(row):
    """Index of the first track's cover image in a finished music work (the first image file after the first audio file), else None."""
    files = ((row.get("result") or {}).get("files") or []) if isinstance(row.get("result"), dict) else []
    audio = next((i for i, f in enumerate(files) if isinstance(f, dict) and str(f.get("mime", "")).startswith("audio/")), None)
    if audio is None:
        return None
    for i in range(audio + 1, len(files)):
        mime = str(files[i].get("mime", "")) if isinstance(files[i], dict) else ""
        if mime.startswith("audio/"):
            return None
        if mime in ("image/png", "image/jpeg", "image/webp"):
            return i
    return None


def model_title(slot):
    spec = mc.ALL.get(slot) or mc.EDIT_TIERS.get(slot) or mc.TEXT_BY_KEY.get(mc.LEGACY_SLOTS.get(slot, ""))  # a removed slot shows its successor
    return spec.title if spec else "нейросеть GPT Studio"


def short_title(prompt, kind="image"):
    """User publications have no editorial title. Never use raw instructions as a label."""
    text = " ".join((prompt or "").casefold().split())
    if text.startswith("replace the woman in the first reference") and "crosswalk" in text:
        return "Уличный портрет на пешеходном переходе"
    if text.startswith("fpv drone tracking shot") and "tokyo" in text and "drifting" in text:
        return "Ночной дрифт в Токио"
    if text.startswith("популярный тренд с котом"):
        return "Видео с твоим котом"
    # Use descriptive labels from a closed vocabulary, never raw personal prompts.
    themes = (
        (("новогод", "christmas", "new year"), "Новогодняя история"),
        (("закат", "sunset"), "На закате"),
        (("космос", "outer space", "galaxy"), "Космическое путешествие"),
        (("неон", "neon"), "Неоновые огни"),
        (("акварел", "watercolor"), "Акварель"),
        (("портрет", "portrait"), "Портрет"),
        (("свад", "wedding"), "Свадебная история"),
        (("пейзаж", "landscape"), "Пейзаж"),
        (("джаз", "jazz"), "Джаз"),
        (("рок-музык", "rock music"), "Рок"),
    )
    for words, label in themes:
        if any(word in text for word in words):
            return label
    return {"video": "Идея для видео", "music": "Идея для трека"}.get(kind, "Идея для фото")


SHARE_CSP = {"Content-Security-Policy": "default-src 'none'; img-src 'self' data:; media-src 'self'; style-src 'unsafe-inline'; "
                                         "script-src 'unsafe-inline'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"}
SHARE_SECTION = {"image": "image", "video": "video", "music": "music"}
SHARE_PAGE = """<!doctype html><html lang="ru"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title} — GPT Studio</title><meta name="robots" content="noindex,nofollow">
<meta property="og:site_name" content="GPT Studio"><meta property="og:type" content="website"><meta property="og:title" content="{title}">
<meta property="og:description" content="{desc}"><meta property="og:url" content="{url}">{og_media}
<meta name="twitter:card" content="{card}"><meta name="twitter:title" content="{title}"><meta name="twitter:description" content="{desc}">
<style>:root{{--bg:#0b0d10;--panel:#151518;--line:#26262a;--text:#f4efe9;--muted:#a39a90;--copper:#ff923f;--copper2:#ffb87f;--ac:245,158,11;--on-ac:#1a0f05}}
*{{box-sizing:border-box}}body{{margin:0;min-height:100vh;font-family:Roboto,system-ui,-apple-system,"Segoe UI",Arial,sans-serif;color:var(--text);
background:radial-gradient(900px 500px at 15% -10%,rgba(var(--ac),.18),transparent 60%),var(--bg);
display:flex;align-items:center;justify-content:center;padding:24px 16px}}
.card{{width:min(560px,100%);border:1px solid rgba(255,255,255,.12);border-radius:24px;background:rgba(14,16,22,.88);-webkit-backdrop-filter:blur(28px) saturate(160%);backdrop-filter:blur(28px) saturate(160%);
box-shadow:0 24px 70px rgba(0,0,0,.55);overflow:hidden}}.media{{background:var(--bg);display:flex;flex-direction:column;align-items:center}}.media img,.media video{{display:block;width:100%;max-height:70vh;object-fit:contain}}
.media audio{{width:calc(100% - 32px);margin:16px;height:40px;color-scheme:dark;accent-color:var(--copper)}}.body{{padding:20px 22px 24px}}.brand{{font-weight:700;color:var(--copper2);font-size:14px}}
.model{{margin:6px 0 10px;font-size:21px;font-weight:700}}.lbl{{font-size:12px;color:var(--muted);margin:12px 0 4px}}.prompt{{white-space:pre-wrap;word-break:break-word;font-size:14px;line-height:1.5;
color:var(--text);max-height:9em;overflow:auto;padding:12px 14px;border-radius:14px;background:rgba(255,255,255,.05);border:1px solid rgba(255,255,255,.1)}}.lyr{{max-height:14em}}
.go{{display:block;width:100%;margin-top:18px;min-height:46px;padding:12px 18px;border:0;border-radius:14px;font:inherit;font-weight:700;font-size:16px;cursor:pointer;color:var(--on-ac);
background:linear-gradient(135deg,var(--copper),var(--copper2))}}.go:hover,.go:focus-visible{{filter:brightness(1.08)}}.note{{margin-top:12px;font-size:12px;color:var(--muted);text-align:center}}</style></head>
<body><main class="card"><div class="media">{media}</div><div class="body"><div class="brand">GPT Studio</div><h1 class="model">{model}</h1>
<div class="lbl">Запрос</div><div class="prompt">{prompt}</div>{lyrics}
<button class="go" id="go" type="button">Повторить этот запрос в GPT Studio</button>
<div class="note">Создано в GPT Studio. Новым пользователям — бонус на старт.</div></div></main>
<script>(function(){{var D={data};document.getElementById('go').onclick=function(){{
try{{if(D.ref){{localStorage.setItem('gs_ref',D.ref);document.cookie='gs_ref='+D.ref+'; max-age=2592000; path=/; SameSite=Lax; Secure'}}}}catch(e){{}}
try{{sessionStorage.setItem('gs.hero',JSON.stringify({{mode:D.mode,model:D.model,prompt:D.prompt}}))}}catch(e){{}}
location.href='/studio?from=hero#'+D.section}}}})();</script></body></html>"""


def _public_error(stored):
    """Only the human reason is exposed; the raw provider text (after the separator) stays server-side for complaints."""
    user = split_error(stored)[0].strip()
    return user if user and "Кредиты" not in user and len(user) <= 200 else SAFE_ERROR


def _public_tracks(result):
    """[{title, lyrics}] of a music job, one entry per audio file in order (Suno returns two tracks per generation)."""
    out = []
    for t in (result.get("tracks") or [])[:4]:
        if isinstance(t, dict):
            out.append({"title": str(t.get("title") or "")[:120], "lyrics": str(t.get("lyrics") or "")[:5000]})
    return out


def Database_input_refs(result):
    refs = result.get("input_refs") if isinstance(result, dict) else None
    return [r for r in refs if isinstance(r, dict) and r.get("key")] if isinstance(refs, list) else []


def public_job(row, watermark_job=None):
    """Never exposes storage keys, provider ids or internal ledger data. `watermark_job`: id of the account's free-trial job (still watermarked)."""
    result = row.get("result") if isinstance(row.get("result"), dict) else {}
    files = [{"index": i, "mime": f.get("mime", ""), "name": f.get("name", "")} for i, f in enumerate(result.get("files") or [])
             if isinstance(f, dict)]
    ready = row["status"] == "succeeded"
    return {"id": str(row["id"]), "action": row["action"], "model": row["model_slot"], "model_name": model_title(row["model_slot"]), "prompt": row["prompt"][:3000],
            "status": "needs_review" if row["status"] == "reconciliation" and (row.get("error") or "").startswith("needs_review") else row["status"],
            "provider": "fal.ai" if getattr(mc.ALL.get(row["model_slot"]), "provider", "") == "fal" or getattr(mc.ALL.get(row["model_slot"]), "kind", "") in ("music", "voice") else "OpenRouter", "credits": row["charged_credits"], "refunded": bool(row["refunded"]), "trend": row.get("trend_status") or "none", "input_refs": len(Database_input_refs(result)),
            "created_at": row["created_at"].isoformat(), "files": files if ready else [],
            "text": result.get("text") if ready else None,
            "tracks": _public_tracks(result) if ready else [],
            "reel": result.get("reel") if ready else None,   # scene script of the reel maker (no storage keys)
            "progress": [{"step": p.get("step"), "scene": p.get("scene"), "done": "credits" in p, "failed": bool(p.get("failed"))}
                         for p in row.get("progress") or [] if isinstance(p, dict)] if row["action"] in reel.ACTIONS else None,
            "has_before": ready and bool(result.get("before") or Database_input_refs(result)),   # «До / После» in the viewer
            "reasoning": result.get("reasoning") if ready and isinstance(result.get("reasoning"), str) else None,
            "truncated": bool(ready and result.get("truncated")),
            "stop_reason": (result.get("stop_reason") if result.get("stop_reason") in STOP_REASONS
                            else "budget_cap" if result.get("truncated") else "completed") if ready and row["action"] == "text_request" else None,
            "error": _public_error(row.get("error")) if row["status"] == "failed" else None,
            "watermarked": bool(watermark_job) and str(row["id"]) == str(watermark_job)}


def public_dialog(row):
    title = " ".join((row.get("first_prompt") or "").split())[:80] or "Диалог"
    last = row.get("last_at") or row["created_at"]
    return {"id": str(row["id"]), "title": title, "count": int(row.get("total") or 0), "updated_at": last.isoformat()}


def public_message(row):
    return {**({"reasoning": row["reasoning"]} if row["role"] == "assistant" and row.get("reasoning") else {}),
            "id": str(row["id"]), "role": row["role"], "content": row["content"], "model": row.get("model_slot"), "created_at": row["created_at"].isoformat()}



def public_reason(reason, amount=0) -> str:
    """Ledger text shown to the user: no admin/telegram ids, charge ids or internal 'Резерв:' prefixes."""
    text = str(reason or "").strip()
    if re.search(r"администратор|\badmin\b", text, re.I):
        return "Пополнение баланса" if int(amount) >= 0 else "Корректировка баланса"
    text = re.sub(r"^Резерв:\s*", "", text)
    text = re.sub(r"\s*\((?:charge|ID|id|платёж|счёт)\s[^)]*\)", "", text)
    return text[:120] or "Операция"

def public_operation(o) -> dict:
    """One 'История операций' row: sanitised reason (no admin / user / charge ids) plus the settlement state."""
    state = o.get("state")
    return {"amount": int(o["amount"]), "reason": public_reason(o["reason"], o["amount"]), "at": o["created_at"].isoformat(),
            "state": state if state in ("reserved", "captured", "refunded") else None,
            "partial": bool(o.get("partial")), "reconciling": bool(o.get("reconciling")), "refund": bool(o.get("is_refund")),
            "receipt": o["receipt_url"] if nalog_receipts.receipt_url_ok(o.get("receipt_url")) else None}


EMAIL_RE = re.compile(r"[^@\s]{1,64}@[^@\s]{1,255}")


RESUME_SECONDS = 600   # an unpaid YooKassa top-up can be reopened from the history for 10 minutes


def public_pending(i) -> dict:
    """A started but unsettled top-up as a history row; it is replaced by the real ledger row once the payment is credited.
    A fresh (< 10 min) YooKassa one carries `intent` + `expires_at` so the page can reopen the widget; an older one is «истёк срок»."""
    import datetime as _dt
    name = "ЮKassa" if i["provider"] == "yookassa" else "криптовалютой"
    row = {"amount": int(i["credits"]), "reason": f"Пополнение {name}", "at": i["created_at"].isoformat(), "state": None,
           "partial": False, "reconciling": False, "refund": False, "pending": True}
    if i["provider"] == "yookassa" and i.get("id"):
        end = i["created_at"] + _dt.timedelta(seconds=RESUME_SECONDS)
        if _dt.datetime.now(_dt.timezone.utc) < end:
            row.update({"intent": str(i["id"]), "expires_at": end.isoformat(), "rub": int(i["amount_minor"]) // 100})
        else:
            row.update({"pending": False, "expired": True})
    return row


class WebPlatform(AdminMixin):
    def __init__(self, db, config, *, mailer=None, exchange=None, jobs=None, avatar=None, enhancer=None, enhance_prices=None, guard=None, support_notify=None, trend_notify=None, google_exchange_fn=None, triager=None, user_notify=None, receipts=None):
        self.trend_notify = trend_notify  # async (info dict) -> None: preview + «Одобрить / Отклонить» buttons for the admins (main.py)
        self.triager = triager          # async (system, prompt) -> str: the cheap text LLM for first-line ticket triage (main.py)
        self.user_notify = user_notify  # async (telegram_id, text) -> None: Telegram copy of a support reply (main.py)
        self._bg = set()
        self.support_notify = support_notify  # async (text) -> None, delivers a user note to the admins (main.py)
        self.support_route = None  # optional shared Telegram support router (assigned in main.py)
        self._support_log = {}
        self.guard = guard  # anti_abuse.AbuseGuard (hourly spend cap, circuit breaker, per-IP limit); optional
        self.db, self.config, self.jobs = db, config, jobs
        self.projects = proj.ProjectStore(db)
        self._poster_lock = asyncio.Lock()
        self._poster_cache = {}
        self.enhance_prices = enhance_prices  # () -> {mode: credits}, the daily OpenRouter-derived price (main.py)
        self.enhancer = enhancer  # async (mode, kind, prompt) -> (text, api_usd, estimated, model), supplied by main.py
        self._enhancing = set()
        self.avatar = avatar  # async (telegram_id) -> (bytes, mime) | None, supplied by main.py (Bot API getUserProfilePhotos)
        self._avatars = {}
        self.mailer = mailer or (lambda to, code: send_email(config, to, code))
        self.receipts = receipts or nalog_receipts.Receipts(db, mail=lambda to, url, rub: send_receipt_email(config, to, url, rub))  # main.py sets .alert
        self.exchange = exchange or (lambda code, verifier: yandex_exchange(config, code, verifier))
        self.google_exchange = google_exchange_fn or (lambda code, verifier: google_exchange(config, code, verifier))
        self.marketing = None
        if getattr(config, "marketing_enabled", False):
            from marketing.domain import site_origin, aware_datetime
            from marketing.web import MarketingRoutes
            from anti_abuse import AbuseGuard
            try:
                site_origin(config.base_url)
                if not re.fullmatch(r"[A-Za-z0-9_]{5,32}", config.bot_username) or not config.bot_username.lower().endswith("bot"):
                    raise ValueError("marketing bot is not configured")
                coverage = aware_datetime(config.marketing_coverage_from) if config.marketing_coverage_from else None
                limiter = AbuseGuard(db, ip_limit=120, ip_window=60)
                self.marketing = MarketingRoutes(db.engine, self.admin_gate, config.base_url, config.bot_username,
                    coverage_from=coverage, rate_limit=lambda request: limiter.ip_allowed(client_ip(request)),
                    session_account=self.session)
            except ValueError:
                log.warning("Marketing disabled: invalid public origin, bot username or coverage date")


    # ----------------------------------------------------------------- session helpers
    async def session(self, request):
        """(account id, raw token) of a live session cookie, else (None, None)."""
        token = request.cookies.get(wa.COOKIE)
        if not wa.valid_token_shape(token) or not self.config.secrets_ok:
            return None, None
        uid = await self.db.session_user(wa.token_hash(token, self.config.session_secret))
        return (uid, token) if uid is not None else (None, None)

    def cookie_response(self, response, token):
        response.set_cookie(wa.COOKIE, token, max_age=self.config.session_ttl, secure=True, httponly=True, samesite="Lax", path="/")

    async def start_session(self, uid, response):
        token = wa.new_token()
        await self.db.create_session(uid, wa.token_hash(token, self.config.session_secret), self.config.session_ttl)
        self.cookie_response(response, token)

    def writes_ok(self, request, token=None):
        if not wa.origin_allowed(request.headers, self.config.base_url):
            return False
        if token is None:
            return True
        sent = request.headers.get("X-CSRF-Token", "")
        return hmac.compare_digest(sent, wa.csrf_token(token, self.config.session_secret))

    def gate(self):
        if not (self.config.auth_enabled and self.config.secrets_ok):
            return reply(503, {"ok": False, "error": "Вход временно недоступен."})
        return None

    def tg_gate(self):
        """Telegram login needs only the platform switch and secrets: it works without SMTP / Yandex / WEB_AUTH_ENABLED."""
        if not (self.config.enabled and self.config.secrets_ok):
            return reply(503, {"ok": False, "error": "Вход временно недоступен."})
        return None

    # ----------------------------------------------------------------- auth endpoints
    async def methods(self, request):
        return reply(200, {"ok": True, "methods": self.config.methods()})

    TOPUP_EXAMPLE_SLOTS = (("banana3", "фото в Nano Banana 3"), ("wan", "видео по 5 с (HappyWan 4.0)"), ("sonnet56", "коротких ответов в чате (Claude Sonnet 5.6)"))   # the minimum answer price of a current flagship; counts follow the live quote()
    TOPUP_EXAMPLE_TTL = 300

    async def topup_unit_prices(self):
        """{slot key: credits of ONE generation} for the landing «На что хватит» lines: the same quote() that charges, so the promise follows
        live provider prices, the CBR rate and the category margin. Cached for a few minutes; an unavailable / unpriced slot is left out."""
        import time as _time
        cache = getattr(self, "_topup_units", None)
        if cache and _time.monotonic() - cache[0] < self.TOPUP_EXAMPLE_TTL:
            return cache[1]
        units = {}
        for key, _ in self.TOPUP_EXAMPLE_SLOTS:
            spec = mc.ALL.get(key)
            try:
                q = await mc.quote(spec) if spec else None
            except Exception:
                log.warning("topup example price failed: %s", key)
                q = None
            if q is not None and q.available and q.credits > 0:
                units[key] = int(q.credits)
        self._topup_units = (_time.monotonic(), units)
        return units

    async def topup(self, request):
        """Display-only packages for the top-up window. The price, the credit amount and the payment itself stay on the server/bot side."""
        from payments import MAX_CUSTOM_RUB, MIN_CUSTOM_RUB, PACKAGES
        bot = self.config.bot_username if self.config.methods()["telegram"] else ""
        channel = self.config.channel_url
        yk, cp = pg.YooKassa.from_env(), pg.CryptoPay.from_env()
        units = await self.topup_unit_prices()
        support_bot = legal_docs.support_bot() or (self.config.bot_username if re.fullmatch(r"[A-Za-z0-9_]{4,32}", self.config.bot_username or "") else "")
        return reply(200, {"ok": True, "bot": bot, "support_bot": support_bot, "channel": channel, "support": self.config.support_url,
                           "methods": {"stars": False, "yookassa": yk.shop_visible, "crypto": cp.configured, "promo": False},
                           "custom": {"min": MIN_CUSTOM_RUB, "max": MAX_CUSTOM_RUB},
                           "legal": legal_docs.public_summary(),
                           "packages": [{"key": p.key, "name": p.name, "credits": p.credits, "stars": p.stars, "rub": p.rub, "bonus": 0,
                                         "examples": [{"label": label, "count": p.credits // units[key]} for key, label in self.TOPUP_EXAMPLE_SLOTS
                                                      if key in units and p.credits // units[key] >= 1]} for p in PACKAGES.values()]})

    # ----------------------------------------------------------------- RUB (YooKassa) and crypto checkout
    async def _checkout(self, request, provider):
        """Create a provider payment for a package: price and credits are frozen server-side in a payment intent together with the
        legal edition the user accepted. The browser only receives the provider's payment page URL."""
        from payments import MAX_CUSTOM_RUB, MIN_CUSTOM_RUB, PACKAGES, custom_package, rub_minor
        uid, token = await self.session(request)
        if uid is None:
            return reply(401, {"ok": False, "error": "Войдите, чтобы пополнить баланс."})
        if not self.writes_ok(request, token):
            return reply(403, {"ok": False, "error": "Запрос отклонён."})
        body = await self._json(request)
        package = PACKAGES.get(body.get("package")) if body and isinstance(body.get("package"), str) else None
        if package is None and body and provider == "yookassa" and "amount_rub" in body:   # free amount: the server derives the credits
            package = custom_package(body.get("amount_rub"))
            if package is None:
                return reply(400, {"ok": False, "error": f"Сумма — целое число от {MIN_CUSTOM_RUB} до {MAX_CUSTOM_RUB} ₽."})
        if package is None:
            return reply(400, {"ok": False, "error": "Выберите пакет или сумму."})
        if body.get("consent") is not True:
            return reply(400, {"ok": False, "error": "Подтвердите согласие с офертой, тарифами и политикой конфиденциальности."})
        gateway = pg.YooKassa.from_env() if provider == "yookassa" else pg.CryptoPay.from_env()
        if not gateway.configured:
            return reply(503, {"ok": False, "error": "Этот способ оплаты сейчас недоступен."})
        if not legal_docs.ready():
            return reply(503, {"ok": False, "error": "Оплата откроется после публикации юридических документов."})
        email = ""
        if provider == "yookassa":   # the self-employed receipt is mandatory: no valid e-mail, no payment (and no orphan intent)
            email = (body.get("email") if isinstance(body.get("email"), str) else "").strip()
            if email and not EMAIL_RE.fullmatch(email):
                return reply(400, {"ok": False, "code": "email_invalid", "error": "Проверьте email или оставьте поле пустым."})
            if not email:   # optional: fall back to the account e-mail; the NPD receipt is issued anyway (link in the operation history)
                profile = await self.db.account_profile(uid)
                account = ((profile or {}).get("email") or "").strip() if isinstance(profile, dict) else ""
                email = account if EMAIL_RE.fullmatch(account) else ""
        embedded = provider == "yookassa" and body.get("embedded") is True
        mark = f"co:{int(embedded)}:{hashlib.sha256(email.lower().encode()).hexdigest()[:12]}" if provider == "yookassa" else ""
        reuse = None
        if provider == "yookassa":   # anti-spam: reuse an identical fresh payment, cap the pile of unfinished ones
            recent = await self.db.recent_pending_intents(uid, "yookassa", 10)
            import datetime as _dt
            now = _dt.datetime.now(_dt.timezone.utc)
            reuse = next((i for i in recent if i.get("external_id") and i["package_key"] == package.key and i["amount_minor"] == rub_minor(package)
                          and i.get("note") == mark and (now - i["created_at"]).total_seconds() < 300), None)
            if reuse is None and len(recent) >= 5:
                return reply(429, {"ok": False, "error": "Слишком много незавершённых платежей. Завершите или подождите пару минут."})
        key = body.get("request_id")
        key = key if isinstance(key, str) and re.fullmatch(r"[0-9A-Za-z-]{8,64}", key) else pg.new_key()
        intent = reuse or await self.db.create_payment_intent(uid, provider, package.key, package.credits, rub_minor(package), "RUB",
                                                     idempotency_key=f"{provider}:{key}", legal=legal_docs.version(),
                                                     receipt_email=email or None)
        if intent["provider"] != provider or intent["package_key"] != package.key or intent["status"] != "pending":
            return reply(409, {"ok": False, "error": "Этот платёж уже обработан. Обновите страницу."})
        title = f"GPT Studio: {package.credits} монеток ({package.name})"
        return_url = f"{self.public_base()}/studio?pay=return"
        try:
            if provider == "yookassa":
                created = await gateway.create_payment(intent, title, return_url, email, embedded=embedded)   # Idempotence-Key = intent id: a reuse returns the same payment
            else:
                created = await gateway.create_invoice(intent, title, return_url)
            if reuse is None:
                if not await self.db.set_intent_external(intent["id"], created["id"]):
                    raise pg.GatewayError("payment id could not be bound to its intent")
                if mark:
                    await self.db.set_intent_note(intent["id"], mark)
        except pg.GatewayError as exc:
            log.warning("%s checkout failed for intent %s: %s", provider, intent["id"], exc)
            if reuse is None:
                await self.db.intent_status(intent["id"], "failed", "gateway error")
            return reply(502, {"ok": False, "error": "Не удалось создать платёж. Попробуйте позже или выберите другой способ."})
        if created.get("token"):
            return reply(200, {"ok": True, "confirmation_token": created["token"], "return_url": return_url, "intent": str(intent["id"])})
        return reply(200, {"ok": True, "url": created["url"], "intent": str(intent["id"])})

    async def topup_status(self, request):
        """Own payment progress for the site's notification: pending | paid | cancelled | failed. Read-only, owner-checked."""
        uid, _ = await self.session(request)
        if uid is None:
            return reply(401, {"ok": False, "error": "Войдите, чтобы увидеть платёж."})
        intent = await self.db.payment_intent(request.query.get("intent", ""))
        if intent is None or intent["user_id"] != uid:
            return reply(404, {"ok": False, "error": "Платёж не найден."})
        status = {"paid": "paid", "refunded": "paid", "cancelled": "cancelled", "failed": "failed"}.get(intent["status"], "pending")
        return reply(200, {"ok": True, "status": status, "credits": int(intent["credits"]), "rub": int(intent["amount_minor"]) // 100})

    async def topup_resume(self, request):
        """Re-open an unpaid YooKassa top-up (< 10 min old, own intent): the live confirmation token / url is re-read from YooKassa, never stored."""
        uid, _ = await self.session(request)
        if uid is None:
            return reply(401, {"ok": False, "error": "Войдите, чтобы увидеть платёж."})
        intent = await self.db.payment_intent(request.query.get("intent", ""))
        if intent is None or intent["user_id"] != uid or intent["provider"] != "yookassa" or not intent.get("external_id"):
            return reply(404, {"ok": False, "error": "Платёж не найден."})
        import datetime as _dt
        if intent["status"] not in ("created", "pending") or (_dt.datetime.now(_dt.timezone.utc) - intent["created_at"]).total_seconds() >= RESUME_SECONDS:
            return reply(410, {"ok": False, "error": "Срок платежа истёк. Создайте новый."})
        try:
            data = await pg.YooKassa.from_env().get_payment(intent["external_id"])
        except pg.GatewayError:
            return reply(502, {"ok": False, "error": "Не удалось открыть платёж. Попробуйте позже."})
        conf = data.get("confirmation") or {}
        token, url = conf.get("confirmation_token"), conf.get("confirmation_url")
        if data.get("status") != "pending" or not (isinstance(token, str) and token) and not (isinstance(url, str) and url.startswith("https://")):
            return reply(410, {"ok": False, "error": "Этот платёж уже нельзя продолжить."})
        out = {"ok": True, "intent": str(intent["id"]), "credits": int(intent["credits"]), "rub": int(intent["amount_minor"]) // 100,
               "return_url": f"{self.public_base()}/studio?pay=return"}
        out.update({"confirmation_token": token} if token else {"url": url})
        return reply(200, out)

    async def bot_checkout(self, uid, package, bot_username):
        """RUB payment started in the Telegram bot: same frozen intent as the site, tagged note='bot'. Returns the confirmation url or None."""
        from payments import rub_minor
        gateway = pg.YooKassa.from_env()
        if not gateway.configured or not legal_docs.ready():
            return None
        email = ""
        profile = await self.db.account_profile(uid)
        account = ((profile or {}).get("email") or "").strip() if isinstance(profile, dict) else ""
        if EMAIL_RE.fullmatch(account):
            email = account
        intent = await self.db.create_payment_intent(uid, "yookassa", package.key, package.credits, rub_minor(package), "RUB",
                                                     idempotency_key=f"yookassa:bot:{pg.new_key()}", legal=legal_docs.version(), receipt_email=email or None)
        try:
            created = await gateway.create_payment(intent, f"GPT Studio: {package.credits} монеток ({package.name})", f"https://t.me/{bot_username}", email)
            if not await self.db.set_intent_external(intent["id"], created["id"]):
                raise pg.GatewayError("payment id could not be bound to its intent")
            await self.db.set_intent_note(intent["id"], "bot")
        except pg.GatewayError as exc:
            log.warning("bot yookassa checkout failed for intent %s: %s", intent["id"], exc)
            await self.db.intent_status(intent["id"], "failed", "gateway error")
            return None
        return created.get("url")

    async def topup_yookassa(self, request):
        return await self._checkout(request, "yookassa")

    async def topup_crypto(self, request):
        return await self._checkout(request, "cryptobot")

    async def _credit_intent(self, provider, intent_id, charge_id, amount_minor, currency, label, payment_id=None):
        """Credit exactly what the frozen intent promised, once per charge id. Returns 'credited' | 'duplicate' | 'mismatch'."""
        from database import PaymentMismatch
        intent = await self.db.payment_intent(intent_id)
        if intent is None or intent["provider"] != provider:
            log.error("%s payment %s: unknown intent %s", provider, charge_id, intent_id)
            return "mismatch"
        if payment_id is not None and intent.get("external_id") and str(intent["external_id"]) != str(payment_id):
            log.error("%s payment %s does not belong to intent %s (bound to another payment)", provider, charge_id, intent_id)
            return "mismatch"
        if intent["amount_minor"] != amount_minor or intent["currency"] != currency:
            log.error("%s payment %s: amount %s %s differs from intent %s", provider, charge_id, amount_minor, currency, intent_id)
            return "mismatch"
        try:
            result = await self.db.credit_stars_payment(intent["user_id"], intent["credits"], intent["amount_minor"], charge_id,
                                                        intent_id=intent["id"], currency=currency, provider=provider, reason=label)
        except PaymentMismatch:
            log.error("%s payment %s does not match its intent %s", provider, charge_id, intent_id)
            if intent["status"] in ("failed", "cancelled"):
                # genuinely paid but the intent is closed and not bound to this payment: never auto-credit, hand to a human
                await self.db.intent_reconciliation(intent["id"], f"paid {charge_id} on a {intent['status']} intent")
                await self._alert_admins(f"⚠️ Платёж {charge_id} оплачен, но заказ {intent['id']} закрыт ({intent['status']}). Нужна ручная сверка.")
            return "mismatch"
        return "credited" if result else "duplicate"

    async def _alert_admins(self, text):
        if not self.user_notify:
            return
        for admin in admin_ids():
            try:
                await self.user_notify(admin, text)
            except Exception:
                log.warning("admin alert was not delivered", exc_info=True)

    async def yookassa_webhook(self, request):
        """YooKassa notification. The body is never trusted: the payment is re-read from the API (authoritative) before anything is credited.
        Set YOOKASSA_VERIFY_IP=1 to additionally require the published YooKassa source networks (needs a correct X-Real-IP from Nginx)."""
        if os.getenv("YOOKASSA_VERIFY_IP", "").strip() == "1":
            if not pg.yookassa_ip_ok(client_ip(request)):
                return reply(403, {"ok": False})
        elif self.guard is not None and not pg.yookassa_ip_ok(client_ip(request)) \
                and not self.guard.ip_allowed(f"yk-webhook:{client_ip(request)}"):
            return reply(429, {"ok": False})   # each POST costs an outbound API call; YooKassa's own networks are never limited
        gateway = pg.YooKassa.from_env()
        if not gateway.configured or (request.content_length or 0) > 65536:
            return reply(400, {"ok": False})
        try:
            body = await request.json()
        except ValueError:
            return reply(400, {"ok": False})
        obj = body.get("object") if isinstance(body, dict) else None
        event = body.get("event") if isinstance(body, dict) else None
        if isinstance(obj, dict) and event == "refund.succeeded":
            return await self._yookassa_refund(gateway, obj.get("id"))
        if not isinstance(obj, dict) or event not in ("payment.succeeded", "payment.canceled"):
            return reply(200, {"ok": True})   # waiting_for_capture etc.: nothing to credit
        try:
            payment = await gateway.get_payment(obj.get("id"))
        except pg.GatewayError as exc:
            log.warning("yookassa webhook: status lookup failed: %s", exc)
            return reply(502, {"ok": False})   # YooKassa retries
        meta = payment.get("metadata") if isinstance(payment.get("metadata"), dict) else {}
        intent_id = str(meta.get("intent_id") or "")
        if payment.get("status") == "canceled":
            if intent_id:
                await self.db.intent_status(intent_id, "cancelled", "yookassa canceled")
            return reply(200, {"ok": True})
        amount = payment.get("amount") if isinstance(payment.get("amount"), dict) else {}
        if payment.get("status") != "succeeded" or payment.get("paid") is not True or not intent_id:
            return reply(200, {"ok": True})
        outcome = await self._credit_intent("yookassa", intent_id, f"yk:{payment['id']}", pg.minor_from(amount.get("value")),
                                            str(amount.get("currency") or ""), f"Пополнение ЮKassa (платёж {payment['id']})",
                                            payment_id=payment["id"])
        if outcome == "credited" and self.user_notify:   # payments started in the Telegram bot get a chat confirmation (once: only the first delivery credits)
            await self._notify_bot_payment(intent_id)
        if outcome in ("credited", "duplicate"):   # a repeated webhook re-enters here: enqueue is once-only and never delays the answer
            try:
                await self.receipts.enqueue(intent_id)
            except Exception:
                log.warning("yookassa receipt enqueue failed", exc_info=True)   # the reconciliation loop cannot see it yet; logged for manual review
        return reply(200, {"ok": True, "result": outcome})

    async def _notify_bot_payment(self, intent_id):
        try:
            intent = await self.db.payment_intent(intent_id)
            if intent and intent.get("note") == "bot":
                await self.user_notify(intent["user_id"], f"✅ Оплата {int(intent['amount_minor']) // 100} ₽ прошла! Начислено +{int(intent['credits'])} монет. "
                                       "Чек самозанятого пришлём сюда и в историю операций.")
        except Exception:
            log.warning("bot payment confirmation was not delivered", exc_info=True)

    async def _yookassa_refund(self, gateway, refund_id):
        """The refund and its payment are re-read from the API; the debit is idempotent per refund id. Non-200 = YooKassa retries."""
        try:
            refund = await gateway.get_refund(refund_id)
            amount = refund.get("amount") if isinstance(refund.get("amount"), dict) else {}
            minor = pg.minor_from(amount.get("value"))
            payment_id = str(refund.get("payment_id") or "")
            if refund.get("status") != "succeeded" or not refund.get("id") or not payment_id or not minor or minor <= 0 or amount.get("currency") != "RUB":
                return reply(200, {"ok": True})
            result = await self.db.refund_yookassa_payment(payment_id, str(refund["id"]), minor)
            if result.get("unknown"):
                payment = await gateway.get_payment(payment_id)
                meta = payment.get("metadata") if isinstance(payment.get("metadata"), dict) else {}
                intent = await self.db.payment_intent(str(meta.get("intent_id") or ""))
                if intent and intent["provider"] == "yookassa":   # ours, but not credited yet: ask for a later retry
                    return reply(503, {"ok": False})
                log.error("yookassa refund %s for an unknown payment %s", refund["id"], payment_id)
                return reply(200, {"ok": True})
        except pg.GatewayError as exc:
            log.warning("yookassa refund webhook: lookup failed: %s", exc)
            return reply(502, {"ok": False})
        if result["deficit"]:
            log.error("yookassa refund %s: %s credits already spent, manual review", refund["id"], result["deficit"])
        try:   # a fully refunded payment loses its FNS receipt; a transient FNS error makes YooKassa retry this (idempotent) webhook
            await self.receipts.cancel_for_payment(payment_id)
        except nalog_receipts.NalogTransient as exc:
            log.warning("receipt cancel postponed: %s", exc)
            return reply(503, {"ok": False})
        except nalog_receipts.NalogError as exc:
            log.error("receipt cancel for payment %s rejected: %s", payment_id, exc)
        return reply(200, {"ok": True, "result": "debited" if result["done"] else "duplicate"})

    async def cryptobot_webhook(self, request):
        """Crypto Pay `invoice_paid` update: HMAC signature over the raw body, then the invoice is re-read from the API."""
        gateway = pg.CryptoPay.from_env()
        raw = await request.read() if (request.content_length or 0) <= 65536 else b""
        if not gateway.configured or not raw or not gateway.signature_ok(raw, request.headers.get("crypto-pay-api-signature")):
            return reply(403, {"ok": False})
        try:
            body = json.loads(raw)
        except ValueError:
            return reply(400, {"ok": False})
        payload = body.get("payload") if isinstance(body, dict) and body.get("update_type") == "invoice_paid" else None
        if not isinstance(payload, dict):
            return reply(200, {"ok": True})
        try:
            invoice = await gateway.get_invoice(payload.get("invoice_id"))
        except pg.GatewayError as exc:
            log.warning("cryptobot webhook: invoice lookup failed: %s", exc)
            return reply(502, {"ok": False})
        if invoice.get("status") != "paid" or invoice.get("currency_type") != "fiat" or invoice.get("fiat") != "RUB":
            return reply(200, {"ok": True})
        outcome = await self._credit_intent("cryptobot", str(invoice.get("payload") or ""), f"cp:{invoice['invoice_id']}",
                                            pg.minor_from(invoice.get("amount")), "RUB", f"Пополнение криптовалютой (счёт {invoice['invoice_id']})")
        return reply(200, {"ok": True, "result": outcome})

    async def job_input(self, request):
        """GET /api/public/job-input/{token}: one stored input file (audio of a Suno Upload & Cover job, the photo of a Kie upscale, or a video reference clip / recording), for Kie.ai to fetch. The link is
        HMAC-signed and expires in 15 minutes; the file itself is deleted when the job ends."""
        key = signed_input.verify(request.match_info.get("token"))
        path = wa.safe_result_path(self.config.storage_path, key) if key and self.config.storage_path else None
        if not path or not os.path.isfile(path):
            raise web.HTTPNotFound()
        with open(path, "rb") as fh:
            head = fh.read(16)
        from ai_provider import sniff_image_mime
        mime = mini_app.sniff_audio_mime(head) or sniff_image_mime(head) or (("video/quicktime" if head[8:12] == b"qt  " else "video/mp4") if head[4:8] == b"ftyp" else None)   # the Suno cover recording, the photo of a Kie upscale, or a video reference clip
        if mime is None:
            raise web.HTTPNotFound()
        return web.FileResponse(path, headers={"Content-Type": mime, "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})

    async def price_test(self, request):
        """GET /api/web/price-test: the signed-in user's cohort prices for the models of an active price test (the shared catalog stays identical for
        everybody). Asking for them IS the exposure: each price the user is shown is counted once per call (cohort conversion in the admin panel)."""
        uid, _ = await self.session(request)
        exp = price_experiments.current()
        items = {}
        if uid is not None and exp and exp["active"]:
            for key in exp["keys"]:
                spec = mc.ALL.get(key)
                if spec is None:
                    continue
                q = await mc.quote(spec, uid=uid)
                if not q.exp:
                    continue
                item = {"price": q.credits}
                if spec.res_usd and mc.tier_route_ready(spec):
                    item["resprices"] = {t: [(await mc.quote(spec, resolution=t, uid=uid)).credits] for t in spec.resolutions}
                items[key] = item
                await self.db.record_price_exposure(uid, q.exp, key, q.arm)
        return reply(200, {"ok": True, "items": items})

    async def me(self, request):
        uid, token = await self.session(request)
        if uid is None:
            return reply(200, {"ok": True, "user": None, "enhance_prices": self.enhance_price_map(), "links": self.public_links(None),
                               "bonus": {"tg_link": TELEGRAM_LINK_BONUS}})
        profile = await self.db.account_profile(uid)
        if isinstance(profile, dict):
            staff = await self.is_admin(uid)  # display only: every admin endpoint re-checks on the server
            mod = not staff and await self.is_support_moderator(uid)
            label = web_label(uid)
            profile = {**profile, "is_admin": staff, "can_publish_trends": staff, "web_label": label, "ref_link": self.web_ref_link(uid),
                       "trial": await self.trial_info(uid), **({"panel": "/api/admin/panel-bundle"} if staff or mod else {}), **({"support_only": True} if mod else {})}
        return reply(200, {"ok": True, "user": profile, "enhance_prices": self.enhance_price_map(), "links": self.public_links(uid),
                           "bonus": {"tg_link": TELEGRAM_LINK_BONUS}, "csrf": wa.csrf_token(token, self.config.session_secret)})

    def web_ref_link(self, uid):
        """The universal referral link: https://gptstudioai.ru/?ref=WEB-N (N = the account's web number; a Telegram account uses its id)."""
        uid = int(uid)
        code = f"WEB-{uid - VIRTUAL_BASE}" if uid >= VIRTUAL_BASE else str(uid)
        return f"{self.public_base()}/?ref={code}"

    def public_links(self, uid):
        bot = self.config.bot_username if re.fullmatch(r"[A-Za-z0-9_]{4,32}", self.config.bot_username or "") else ""
        miniapp = os.getenv("MINIAPP_LINK", "").strip()
        if not miniapp.startswith("https://t.me/"):
            miniapp = f"https://t.me/{bot}?startapp" if bot else ""
        return {"bot": f"https://t.me/{bot}" if bot else "", "miniapp": miniapp, "ref": self.web_ref_link(uid) if uid is not None else ""}

    async def trial_info(self, uid):
        """Display-only state of the free watermarked trial; the real decision is made again when a job is accepted."""
        try:
            available = await self.db.trial_available(uid)
        except Exception:
            available = False
        return {"available": bool(available), "model": TRIAL_MODEL, "model_name": model_title(TRIAL_MODEL)}

    AVATAR_TTL = 3600
    AVATAR_MAX = 262144

    async def user_avatar(self, request):
        """Own Telegram profile photo, proxied through the bot (the browser never sees a bot-token URL). 404 = use initials."""
        uid, _ = await self.session(request)
        if uid is None:
            return reply(401, {"ok": False})
        tid = await self.db.account_telegram_id(uid) if self.avatar else None
        if tid is None:
            return reply(404, {"ok": False})
        import time
        now = time.monotonic()
        hit = self._avatars.get(tid)
        if hit is None or hit[0] < now:
            try:
                got = await self.avatar(tid)
            except Exception:
                log.warning("avatar fetch failed")
                got = None
            if got and got[1] in ("image/jpeg", "image/png", "image/webp") and 0 < len(got[0]) <= self.AVATAR_MAX:
                hit = (now + self.AVATAR_TTL, got)
            else:
                # a failed / empty refresh never wipes a photo we already have (linking Google / e-mail or a Telegram hiccup keeps it)
                hit = (now + 300, hit[1] if hit and hit[1] else None)
            if len(self._avatars) > 500:
                self._avatars.clear()
            self._avatars[tid] = hit
        if hit[1] is None:
            return reply(404, {"ok": False})
        body, mime = hit[1]
        return web.Response(body=body, content_type=mime, headers={**NO_STORE, "Cache-Control": "private, max-age=600"})

    async def logout(self, request):
        uid, token = await self.session(request)
        if uid is None:
            return reply(200, {"ok": True})
        if not self.writes_ok(request, token):
            return reply(403, {"ok": False, "error": "Запрос отклонён."})
        await self.db.revoke_session(wa.token_hash(token, self.config.session_secret))
        response = reply(200, {"ok": True})
        response.del_cookie(wa.COOKIE, path="/")
        return response

    async def logout_all(self, request):
        """Sign out of every device: all sessions of this account are revoked, this cookie included."""
        uid, token = await self.session(request)
        if uid is None:
            return reply(200, {"ok": True})
        if not self.writes_ok(request, token):
            return reply(403, {"ok": False, "error": "Запрос отклонён."})
        await self.db.revoke_user_sessions(uid)
        response = reply(200, {"ok": True})
        response.del_cookie(wa.COOKIE, path="/")
        return response

    async def profile_overview(self, request):
        """Read-only data for the profile tabs: balance movements, own usage counters, active sessions, invite link."""
        uid, _ = await self.session(request)
        if uid is None:
            return reply(401, {"ok": False, "error": "Войдите, чтобы открыть профиль."})
        ops = await self.db.operations(uid)
        tid = await self.db.account_telegram_id(uid)
        bot = self.config.bot_username if self.config.methods()["telegram"] else ""
        ref = f"https://t.me/{bot}?start=ref_{int(tid)}" if bot and tid else ""
        return reply(200, {"ok": True, "id": str(uid), "ref_link": ref,
                           "operations": [public_pending(i) for i in await self.db.pending_intents(uid)] + [public_operation(o) for o in ops],
                           "stats": await self.db.usage_counts(uid),
                           "sessions": [{"created": r["created_at"].isoformat(), "expires": r["expires_at"].isoformat()} for r in await self.db.active_sessions(uid)]})

    async def _json(self, request):
        if not request.content_type.startswith("application/json") or (request.content_length or 0) > 2048:
            return None
        try:
            data = await request.json()
        except ValueError:
            return None
        return data if isinstance(data, dict) else None

    async def email_send(self, request, _checked=False):
        blocked = self.gate()
        if blocked:
            return blocked
        if not self.config.methods()["email"]:
            return reply(503, {"ok": False, "error": "Вход по e-mail пока не настроен."})
        if not _checked and not self.writes_ok(request):
            return reply(403, {"ok": False, "error": "Запрос отклонён."})
        data = await self._json(request)
        email = wa.normalize_email((data or {}).get("email"))
        if not email:
            return reply(400, {"ok": False, "error": "Укажите корректный e-mail."})
        secret = self.config.otp_secret
        code = wa.new_code()
        state = await self.db.issue_otp(wa.email_subject_hash(email, secret), wa.code_hmac(email, code, secret),
                                        wa.ip_hash(client_ip(request), secret))
        if state == "cooldown":
            return reply(429, {"ok": False, "error": "Код уже отправлен. Повторить можно через минуту.", "retry_after": 60})
        if state != "ok":
            return reply(429, {"ok": False, "error": "Слишком много попыток. Попробуйте позже."})
        try:
            await self.mailer(email, code)
        except Exception:
            log.warning("otp mail failed")  # never log the address or the code
            return reply(503, {"ok": False, "error": "Не удалось отправить письмо. Попробуйте позже."})
        return reply(200, {"ok": True, "message": "Если адрес верный, код отправлен.", "retry_after": 60, "ttl": OTP_TTL_MINUTES * 60})

    @staticmethod
    def ref_cookie(request):
        """The referral code saved by a /s/<token>?ref= or landing ?ref= visit (cookie gs_ref): digits only, else None.
        It only becomes a referrer of a brand-new account, and only when that user exists."""
        raw = request.cookies.get("gs_ref", "").strip().upper()
        web = re.fullmatch(r"WEB-([0-9]{1,15})", raw)
        if web:
            return VIRTUAL_BASE + int(web.group(1))  # universal web referral link ?ref=WEB-N
        return int(raw) if re.fullmatch(r"[0-9]{1,15}", raw) else None

    def marketing_login_options(self, request):
        if self.marketing is not None:
            from marketing.runtime import visitor_id
            browser = visitor_id(request)
            if browser is not None:
                return {"marketing_browser": browser}
        return {}

    async def marketing_miniapp(self, tid, who, payload):
        """Called only after signed initData verification. A fresh direct ad
        launch may register the Telegram sender without first opening the bot."""
        if self.marketing is None:
            return
        from marketing.domain import parse_click_payload
        click = parse_click_payload(payload)
        if click is None:
            return
        try:
            async with self.db.engine.connect() as conn:
                verified = await self.marketing.store.verified_click(conn, click, "miniapp")
            if verified is not None:
                await self.db.ensure_user(tid, who.get("username"), marketing_payload=payload, marketing_platform="miniapp")
        except Exception:
            log.warning("Marketing Mini App entry unavailable", exc_info=True)

    async def email_verify(self, request):
        blocked = self.gate()
        if blocked:
            return blocked
        if not self.writes_ok(request):
            return reply(403, {"ok": False, "error": "Запрос отклонён."})
        data = await self._json(request) or {}
        email, code = wa.normalize_email(data.get("email")), data.get("code")
        if not email or not isinstance(code, str) or not (len(code) == 6 and code.isdigit()):
            return reply(400, {"ok": False, "error": GENERIC_CODE_ERROR})
        secret = self.config.otp_secret
        if not await self.db.consume_otp(wa.email_subject_hash(email, secret), wa.code_hmac(email, code, secret)):
            return reply(400, {"ok": False, "error": GENERIC_CODE_ERROR})
        uid = await self.db.login_identity("email", email, referrer_id=self.ref_cookie(request), **self.marketing_login_options(request))
        response = reply(200, {"ok": True})
        await self.start_session(uid, response)  # a brand-new token on every login (rotation)
        return response

    async def yandex_start(self, request, link=False):
        blocked = self.gate()
        if blocked:
            return blocked
        if not self.config.methods()["yandex"]:
            return reply(503, {"ok": False, "error": "Вход через Яндекс пока не настроен."})
        uid = None
        if link:
            uid, _ = await self.session(request)
            if uid is None:
                return web.HTTPFound("/studio?auth=failed", headers=NO_STORE)
        state, (verifier, challenge) = wa.new_token(), wa.pkce_pair()
        blob = base64.urlsafe_b64encode(json.dumps({"s": state, "v": verifier, "l": uid}).encode()).decode()
        url = YANDEX_AUTHORIZE + "?" + urlencode({
            "response_type": "code", "client_id": self.config.yandex_id, "redirect_uri": self.config.yandex_redirect,
            "state": state, "code_challenge": challenge, "code_challenge_method": "S256"})
        response = web.HTTPFound(url, headers=NO_STORE)
        response.set_cookie(wa.OAUTH_COOKIE, f"{blob}.{_sign(self.config, blob)}", max_age=600, secure=True,
                            httponly=True, samesite="Lax", path="/api/auth/yandex")
        return response

    async def yandex_link_start(self, request):
        return await self.yandex_start(request, link=True)

    async def yandex_callback(self, request):
        blocked = self.gate()
        if blocked:
            return blocked
        raw = request.cookies.get(wa.OAUTH_COOKIE, "")
        blob, _, sig = raw.partition(".")
        fail = web.HTTPFound("/studio?auth=failed", headers=NO_STORE)
        fail.del_cookie(wa.OAUTH_COOKIE, path="/api/auth/yandex")
        try:
            if not hmac.compare_digest(_sign(self.config, blob), sig):
                return fail
            saved = json.loads(base64.urlsafe_b64decode(blob))
            code, state = request.query.get("code", ""), request.query.get("state", "")
            if not code or len(code) > 512 or not hmac.compare_digest(str(saved["s"]), state):
                return fail
            profile = await self.exchange(code, saved["v"])
            if saved.get("l") is not None:  # linking to the account that started the flow; the session must still be that account
                cur, _ = await self.session(request)
                if cur is None or cur != saved["l"]:
                    return fail
                result = await self.db.link_identity(cur, "yandex", str(profile["id"]))
                done = web.HTTPFound("/studio?link=" + ("ok" if result in ("linked", "already") else result), headers=NO_STORE)
                done.del_cookie(wa.OAUTH_COOKIE, path="/api/auth/yandex")
                return done
            uid = await self.db.login_identity("yandex", str(profile["id"]), profile.get("name") or None, referrer_id=self.ref_cookie(request), **self.marketing_login_options(request))
        except Exception:
            log.warning("yandex login failed")
            return fail
        response = web.HTTPFound("/studio", headers=NO_STORE)
        response.del_cookie(wa.OAUTH_COOKIE, path="/api/auth/yandex")  # state is single-use
        await self.start_session(uid, response)
        return response

    async def google_start(self, request, link=False):
        blocked = self.gate()
        if blocked:
            return blocked
        if not self.config.methods()["google"]:
            return reply(503, {"ok": False, "error": "Вход через Google пока не настроен."})
        uid = None
        if link:
            uid, _ = await self.session(request)
            if uid is None:
                return web.HTTPFound("/studio?auth=failed", headers=NO_STORE)
        state, (verifier, challenge) = wa.new_token(), wa.pkce_pair()
        blob = base64.urlsafe_b64encode(json.dumps({"s": state, "v": verifier, "l": uid}).encode()).decode()
        url = GOOGLE_AUTHORIZE + "?" + urlencode({
            "response_type": "code", "client_id": self.config.google_id, "redirect_uri": self.config.google_redirect,
            "scope": "openid email profile", "state": state, "code_challenge": challenge, "code_challenge_method": "S256",
            "prompt": "select_account"})
        response = web.HTTPFound(url, headers=NO_STORE)
        response.set_cookie(wa.OAUTH_COOKIE, f"{blob}.{_sign(self.config, blob)}", max_age=600, secure=True,
                            httponly=True, samesite="Lax", path="/api/auth/google")
        return response

    async def google_link_start(self, request):
        return await self.google_start(request, link=True)

    async def google_callback(self, request):
        blocked = self.gate()
        if blocked:
            return blocked
        raw = request.cookies.get(wa.OAUTH_COOKIE, "")
        blob, _, sig = raw.partition(".")
        fail = web.HTTPFound("/studio?auth=failed", headers=NO_STORE)
        fail.del_cookie(wa.OAUTH_COOKIE, path="/api/auth/google")
        try:
            if not self.config.methods()["google"] or not hmac.compare_digest(_sign(self.config, blob), sig):
                return fail
            saved = json.loads(base64.urlsafe_b64decode(blob))
            code, state = request.query.get("code", ""), request.query.get("state", "")
            if not code or len(code) > 512 or not hmac.compare_digest(str(saved["s"]), state):
                return fail
            profile = await self.google_exchange(code, saved["v"])
            if saved.get("l") is not None:
                cur, _ = await self.session(request)
                if cur is None or cur != saved["l"]:
                    return fail
                result = await self.db.link_identity(cur, "google", str(profile["id"]))
                done = web.HTTPFound("/studio?link=" + ("ok" if result in ("linked", "already") else result), headers=NO_STORE)
                done.del_cookie(wa.OAUTH_COOKIE, path="/api/auth/google")
                return done
            email = profile.get("email") if profile.get("email_verified") is True else None  # merge only on a confirmed address
            uid = await self.db.login_google(str(profile["id"]), email, profile.get("name") or None, referrer_id=self.ref_cookie(request), **self.marketing_login_options(request))
        except Exception:
            log.warning("google login failed")
            return fail
        response = web.HTTPFound("/studio", headers=NO_STORE)
        response.del_cookie(wa.OAUTH_COOKIE, path="/api/auth/google")
        await self.start_session(uid, response)
        return response

    # ----------------------------------------------------------------- Telegram login / link through the bot
    TG_COOKIE = "gs_tgc"

    def _tg_cookie(self, response, challenge_id):
        value = f"{challenge_id}.{_sign(self.config, f'tg:{challenge_id}')}"
        response.set_cookie(self.TG_COOKIE, value, max_age=600, secure=True, httponly=True, samesite="Lax", path="/api/auth")

    def _tg_challenge_id(self, request):
        raw = request.cookies.get(self.TG_COOKIE, "")
        ident, _, sig = raw.partition(".")
        if ident.isdigit() and len(ident) < 18 and hmac.compare_digest(_sign(self.config, f"tg:{ident}"), sig):
            return int(ident)
        return None

    async def _tg_start(self, request, kind, uid=None):
        code = wa.challenge_code()
        ident = await self.db.issue_telegram_challenge(kind, wa.challenge_hmac(code, self.config.session_secret),
                                                       wa.ip_hash(client_ip(request), self.config.session_secret), uid)
        if ident is None:
            return reply(429, {"ok": False, "error": "Слишком часто. Попробуйте позже."})
        ref = request.cookies.get("gs_ref", "")
        ref = f"r{ref}" if kind == "telegram_login" and re.fullmatch(r"[0-9]{1,15}", ref) else ""  # share-page referral, applied only to a brand-new account
        response = reply(200, {"ok": True, "link": f"https://t.me/{self.config.bot_username}?start=web_{code}{ref}", "expires_in": 600,
                               "verify": wa.verify_hint(code, self.config.session_secret)})
        self._tg_cookie(response, ident)
        return response

    async def telegram_start(self, request):
        blocked = self.tg_gate()
        if blocked:
            return blocked
        if not self.config.methods()["telegram"]:
            return reply(503, {"ok": False, "error": "Вход через Telegram пока не настроен."})
        if not self.writes_ok(request):
            return reply(403, {"ok": False, "error": "Запрос отклонён."})
        return await self._tg_start(request, "telegram_login")

    BOT_LOGIN_TTL = 300

    async def telegram_bot_start(self, request):
        """Login (or, when signed in, linking) through @bot: a 6-digit code (5 min) + the deep link t.me/<bot>?start=weblogin_<code>.
        The page draws the QR code locally and polls /api/auth/telegram-bot-login/status."""
        blocked = self.tg_gate()
        if blocked:
            return blocked
        if not self.config.methods()["telegram"]:
            return reply(503, {"ok": False, "error": "Вход через Telegram пока не настроен."})
        uid, token = await self.session(request)
        if not self.writes_ok(request, token):
            return reply(403, {"ok": False, "error": "Запрос отклонён."})
        code = wa.short_code()
        kind = "telegram_link" if uid is not None else "telegram_login"
        ident = await self.db.issue_telegram_challenge(kind, wa.challenge_hmac(code, self.config.session_secret),
                                                       wa.ip_hash(client_ip(request), self.config.session_secret), uid, ttl=self.BOT_LOGIN_TTL)
        if ident is None:
            return reply(429, {"ok": False, "error": "Слишком часто. Попробуйте позже."})
        response = reply(200, {"ok": True, "mode": "link" if uid is not None else "login", "code": code, "expires_in": self.BOT_LOGIN_TTL,
                               "verify": wa.verify_hint(code, self.config.session_secret),
                               "bot": self.config.bot_username, "link": f"https://t.me/{self.config.bot_username}?start=weblogin_{code}"})
        self._tg_cookie(response, ident)
        return response

    async def telegram_bot_status(self, request):
        """Polled by the page: pending -> {pending: true}; confirmed -> the session is started (login) or Telegram is linked."""
        uid, _ = await self.session(request)
        if uid is not None:
            return await self.link_verify(request, skip=True)
        return await self.telegram_verify(request, skip=True)

    async def telegram_verify(self, request, skip=False):
        blocked = self.tg_gate()
        if blocked:
            return blocked
        if not skip and not self.writes_ok(request):
            return reply(403, {"ok": False, "error": "Запрос отклонён."})
        ident = self._tg_challenge_id(request)
        taken = await self.db.take_telegram_challenge(ident, "telegram_login") if ident else None
        if taken is None:
            return reply(400, {"ok": False, "error": "Код устарел. Начните вход заново."})
        if taken == "pending":
            return reply(200, {"ok": True, "pending": True})
        uid = await self.db.telegram_account(taken)
        if uid is None:
            return reply(400, {"ok": False, "error": "Сначала отправьте боту /start."})
        if self.marketing is not None:
            from marketing.runtime import visitor_id
            browser = visitor_id(request)
            if browser is not None:
                try:
                    await self.db.marketing_telegram_login(ident, uid, browser)
                except Exception:
                    log.warning("Marketing Telegram login attribution unavailable", exc_info=True)
        response = reply(200, {"ok": True, "pending": False})
        response.del_cookie(self.TG_COOKIE, path="/api/auth")
        await self.start_session(uid, response)
        return response

    async def link_email_send(self, request):
        uid, token = await self.session(request)
        if uid is None:
            return reply(401, {"ok": False, "error": "Войдите, чтобы привязать e-mail."})
        if not self.writes_ok(request, token):
            return reply(403, {"ok": False, "error": "Запрос отклонён."})
        return await self.email_send(request, _checked=True)

    async def link_email_verify(self, request):
        uid, token = await self.session(request)
        if uid is None:
            return reply(401, {"ok": False, "error": "Войдите, чтобы привязать e-mail."})
        if not self.writes_ok(request, token):
            return reply(403, {"ok": False, "error": "Запрос отклонён."})
        data = await self._json(request) or {}
        email, code = wa.normalize_email(data.get("email")), data.get("code")
        if not email or not isinstance(code, str) or not (len(code) == 6 and code.isdigit()):
            return reply(400, {"ok": False, "error": GENERIC_CODE_ERROR})
        secret = self.config.otp_secret
        if not await self.db.consume_otp(wa.email_subject_hash(email, secret), wa.code_hmac(email, code, secret)):
            return reply(400, {"ok": False, "error": GENERIC_CODE_ERROR})
        state = await self.db.link_identity(uid, "email", email)
        if state in ("taken", "has_provider"):
            msg = "Этот e-mail уже привязан к другому аккаунту." if state == "taken" else "К аккаунту уже привязан другой e-mail."
            return reply(409, {"ok": False, "error": msg})
        return reply(200, {"ok": True, "state": state})

    async def link_start(self, request):
        uid, token = await self.session(request)
        if uid is None:
            return reply(401, {"ok": False, "error": "Войдите, чтобы привязать Telegram."})
        if not self.writes_ok(request, token):
            return reply(403, {"ok": False, "error": "Запрос отклонён."})
        if not self.config.methods()["telegram"]:
            return reply(503, {"ok": False, "error": "Привязка Telegram пока не настроена."})
        return await self._tg_start(request, "telegram_link", uid)

    async def link_verify(self, request, skip=False):
        uid, token = await self.session(request)
        if uid is None:
            return reply(401, {"ok": False, "error": "Войдите, чтобы привязать Telegram."})
        if not skip and not self.writes_ok(request, token):
            return reply(403, {"ok": False, "error": "Запрос отклонён."})
        ident = self._tg_challenge_id(request)
        taken = await self.db.take_telegram_challenge(ident, "telegram_link", uid) if ident else None
        if taken is None:
            return reply(400, {"ok": False, "error": "Код устарел. Начните привязку заново."})
        if taken == "pending":
            return reply(200, {"ok": True, "pending": True})
        state = await self.db.link_telegram(uid, taken)
        if state == "conflict":
            if await self.db.merge_empty_web_account(uid, taken) != "merged":
                return reply(409, {"ok": False, "error": "Этот Telegram уже связан с другим аккаунтом, и на веб-аккаунте есть данные. "
                                                         "Автоматическое объединение небезопасно: напишите в поддержку."})
            state, uid = "merged", await self.db.telegram_account(taken)
        bonus = 0
        if state == "linked":
            try:  # the one-time welcome-bonus sum, once per telegram id for good (unlink / relink cannot repeat it)
                bonus = await self.db.grant_link_bonus(uid, taken)
            except Exception:
                log.warning("telegram link bonus was not paid", exc_info=True)
        response = reply(200, {"ok": True, "pending": False, "state": state, "bonus": bonus})
        response.del_cookie(self.TG_COOKIE, path="/api/auth")
        if state in ("linked", "merged"):
            await self.db.revoke_user_sessions(uid)  # rotate every session of the account that changed
            await self.start_session(uid, response)
        return response

    # ----------------------------------------------------------------- history (owner only)
    async def history(self, request):
        uid, _ = await self.session(request)
        if uid is None:
            return reply(401, {"ok": False, "error": "Войдите, чтобы увидеть историю."})
        cursor = None
        if request.query.get("cursor"):
            cursor = decode_cursor(request.query["cursor"])
            if cursor is None:
                return reply(400, {"ok": False, "error": "Некорректный курсор."})
        try:
            limit = int(request.query.get("limit", "20"))
        except ValueError:
            return reply(400, {"ok": False, "error": "Некорректный лимит."})
        kind = request.query.get("kind")
        if kind and kind not in ("text", "image", "video", "edit", "music", "voice", "photo", "visual", "audio"):
            return reply(400, {"ok": False, "error": "Некорректный раздел."})
        search = request.query.get("q", "")[:100]
        order = request.query.get("order", "new")
        if order not in ("new", "old"):
            return reply(400, {"ok": False, "error": "Некорректный порядок."})
        if request.query.get("trash") == "1":
            rows, more = await self.db.list_trash(uid, limit, cursor, q=search)
        else:
            extra = {k: v for k, v in (("kind", kind), ("q", search), ("oldest", order == "old")) if v}
            rows, more = await self.db.list_generations(uid, limit, cursor, **extra)
        mark = await self.watermark_job_id(uid)
        return reply(200, {"ok": True, "items": [public_job(r, mark) for r in rows], "next": encode_cursor(rows[-1]) if more and rows else None})

    async def history_visibility(self, request, hidden):
        uid, token = await self.session(request)
        if uid is None:
            return reply(401, {"ok": False, "error": "Войдите, чтобы управлять работами."})
        if not self.writes_ok(request, token):
            return reply(403, {"ok": False, "error": "Запрос отклонён."})
        outcome = await self.db.set_generation_hidden(uid, request.match_info["gid"], hidden)
        if outcome == "missing":
            return reply(404, {"ok": False, "error": "Не найдено."})
        if outcome == "expired":
            return reply(409, {"ok": False, "error": "Срок хранения этой работы уже истёк, восстановить её нельзя."})
        return reply(200, {"ok": True})

    async def history_hide(self, request):
        return await self.history_visibility(request, True)

    async def history_restore(self, request):
        return await self.history_visibility(request, False)

    async def history_item(self, request):
        uid, _ = await self.session(request)
        if uid is None:
            return reply(401, {"ok": False, "error": "Войдите, чтобы увидеть историю."})
        row = await self.db.get_generation(uid, request.match_info["gid"])
        if row is None:
            return reply(404, {"ok": False, "error": "Не найдено."})
        item = public_job(row, await self.watermark_job_id(uid))
        if row["status"] == "running" and row["action"] == "text_request":
            preview = getattr(self.jobs, "live_explanations", {}).get((uid, str(row["id"])))
            if isinstance(preview, str) and preview:
                item["reasoning_preview"] = preview
            live = getattr(self.jobs, "live_texts", {}).get((uid, str(row["id"])))
            if isinstance(live, str) and live:
                item["text_preview"] = live
        return reply(200, {"ok": True, "item": item})

    # ----------------------------------------------------------------- web chat dialogs (owner only; same tables as the bot)
    @staticmethod
    def _dialog_id(request):
        raw = request.match_info["did"]
        return int(raw) if raw.isdigit() and len(raw) <= 18 else None

    SUPPORT_LIMIT = (3, 3600)  # notes per identity per window (seconds)

    async def support(self, request):
        """«Не нашли нейросеть?»: a short wish for a model is forwarded to the admins. Anonymous allowed (landing page):
        same-origin only, text-only, length-limited, rate-limited per account / IP."""
        if not self.writes_ok(request):
            return reply(403, {"ok": False, "error": "Запрос отклонён."})
        if not request.content_type.startswith("application/json") or (request.content_length or 0) > 2048:
            return reply(400, {"ok": False, "error": "Некорректный запрос."})
        try:
            body = await request.json()
        except Exception:
            body = None
        text = body.get("text") if isinstance(body, dict) else None
        report = isinstance(body, dict) and body.get("kind") == "report"
        ticket = isinstance(body, dict) and body.get("kind") == "ticket"   # «Создать обращение»: a free-form request of a signed-in user
        job_review = isinstance(body, dict) and body.get("kind") == "job_review"  # «🛡 Проверить через поддержку» on a long-running job
        job_error = isinstance(body, dict) and (body.get("kind") == "job_error" or job_review)
        job_id = str(body.get("job_id") or "") if job_error else ""
        message_id = str(body.get("message_id") or "") if report else ""
        if report:  # «⚑ Пожаловаться» on an answer: signed-in users only, bound to a message id of their own dialog
            if not re.fullmatch(r"[0-9A-Za-z_-]{1,40}", message_id) or not (text is None or isinstance(text, str) and len(text) <= 200):
                return reply(400, {"ok": False, "error": "Не удалось отправить жалобу."})
            text = (text or "").strip() or "жалоба на ответ"
        elif job_error:  # «⚑ Пожаловаться на ошибку»: the facts are read on the server from the user's own failed job
            if not re.fullmatch(r"[0-9a-fA-F-]{36}", job_id):
                return reply(400, {"ok": False, "error": "Не удалось отправить жалобу."})
            text = ""
        elif ticket:
            if not isinstance(text, str) or not 5 <= len(text.strip()) <= 500:
                return reply(400, {"ok": False, "error": "Опишите вопрос: от 5 до 500 символов."})
        elif not isinstance(text, str) or not 2 <= len(text.strip()) <= 200 or body.get("kind") not in ("model_request", "term_request"):
            return reply(400, {"ok": False, "error": "Напишите название нейросети или слово (до 200 символов)."})
        uid, _ = await self.session(request)
        if (report or job_error or ticket) and uid is None:
            return reply(401, {"ok": False, "error": "Войдите, чтобы отправить обращение."})
        job_note = ""
        ctx = {}   # ticket context, read on the SERVER from the user's own rows (never trusted from the browser)
        if report:
            target = [m for m in await self.db.support_chat_context(uid, message_id, 0) if m["target"]]   # numeric ids of the user's own dialog only
            ctx = {"message_id": message_id, "model_slot": (target[0]["model"] or None) if target else None}
        if job_error:
            row = await self.db.get_generation(uid, job_id)
            wanted = "reconciliation" if job_review else "failed"
            if row is None or row["status"] != wanted or (job_review and not (row.get("error") or "").startswith("needs_review")):
                return reply(404, {"ok": False, "error": "Не найдено."})
            if job_review:  # facts come from the server's own job row, never from the browser
                full = await self.db.support_job(job_id) or {}
                ctx = {"job_id": job_id, "task_id": full.get("provider_task_id") or None, "model_slot": row["model_slot"],
                       "cost_credits": int((full.get("reserved_paid") or 0) + (full.get("reserved_bonus") or 0))}
                mid = str(body.get("message_id") or "")
                if mid.isdigit() and len(mid) <= 18 and await self.db.support_chat_context(uid, mid, 0):
                    ctx["message_id"] = mid
                job_note = (f"задача {job_id} · модель {model_title(row['model_slot'])} ({row['model_slot']}) · провайдер {public_job(row)['provider']}\n"
                            f"создана {row['created_at'].isoformat()} · ожидание дольше 30 минут, монетки зарезервированы\n"
                            f"промпт: {' '.join((row['prompt'] or '').split())[:500]}")
            else:  # a complaint goes to the admin panel (error_reports), not to Telegram; facts come from the user's own failed job
                raw = split_error(row.get("error"))[1].strip() or (row.get("error") or "").strip() or "(техническая причина не сохранена)"
                await self.db.add_error_report(uid, job_id, row["model_slot"], raw, " ".join((row["prompt"] or "").split())[:1000])
                return reply(200, {"ok": True})
        if job_review and (known := await self.db.open_job_review(uid, job_id)) is not None:
            return reply(200, {"ok": True, "id": int(known), "duplicate": True})   # already with support: no second ticket, no second notice
        who = f"u{uid}" if uid is not None else "ip:" + wa.ip_hash(client_ip(request), self.config.session_secret)
        now, (limit, window) = asyncio.get_running_loop().time(), self.SUPPORT_LIMIT
        recent = [t for t in self._support_log.get(who, []) if now - t < window]
        if len(recent) >= limit:
            return reply(429, {"ok": False, "error": "Вы уже отправили несколько заявок. Попробуйте позже."})
        if len(self._support_log) > 5000:
            self._support_log = {k: v for k, v in self._support_log.items() if v and now - v[-1] < window}
        self._support_log[who] = [*recent, now]
        clean = " ".join(text.split())
        kind = "job_review" if job_review else "report" if report else body.get("kind")
        try:  # Every note is kept in the admin panel; notify admins after a signed-in support ticket is saved.
            rid = await self.db.add_support_request(uid, kind, job_note if job_error else (f"[сообщение {message_id}] " if report else "") + clean, **ctx)
            if self.support_route is not None and uid is not None and kind in ("ticket", "report", "job_review", "job_error"):
                self.support_route(rid, source="Сайт / Mini App")
            elif self.triager is not None and uid is not None:   # AI first line: never blocks or fails the user's request
                task = asyncio.create_task(self.triage_ticket(rid))
                self._bg.add(task)
                task.add_done_callback(self._bg.discard)
        except Exception:
            log.warning("support note was not stored")
            return reply(503, {"ok": False, "error": "Не удалось отправить. Попробуйте позже."})
        if self.support_route is None and rid is not None and uid is not None and kind in ("ticket", "report", "job_error", "job_review"):
            self.queue_support_notice(rid)
        return reply(200, {"ok": True, "id": int(rid) if rid is not None else None})

    def queue_support_notice(self, rid, updated=False):
        if self.support_notify is None:
            return

        async def send():
            try:
                await self.support_notify(support_media.notice_text(rid, source="Сайт / Mini App", updated=updated))
            except Exception:
                log.warning("support notice was not delivered")

        task = asyncio.create_task(send())
        self._bg.add(task)
        task.add_done_callback(self._bg.discard)

    async def support_user_reply(self, request):
        """POST /api/web/support/{rid}/reply {text}: the owner continues their own open ticket thread."""
        uid, token = await self.session(request)
        if uid is None:
            return reply(401, {"ok": False, "error": "Войдите, чтобы ответить."})
        if not self.writes_ok(request, token):
            return reply(403, {"ok": False, "error": "Запрос отклонён."})
        body = await self._json(request)
        text = " ".join(str(body.get("text") or "").split()) if body else ""
        rid = request.match_info["rid"]
        if not rid.isdigit() or len(rid) > 18 or not 2 <= len(text) <= 1000:
            return reply(400, {"ok": False, "error": "Ответ: от 2 до 1000 символов."})
        now, window = asyncio.get_running_loop().time(), self.SUPPORT_LIMIT[1]
        recent = [t for t in self._support_log.get(f"ur{uid}", []) if now - t < window]
        if len(recent) >= 20:   # replies inside own threads: a looser cap than new tickets
            return reply(429, {"ok": False, "error": "Слишком много сообщений. Попробуйте позже."})
        self._support_log[f"ur{uid}"] = [*recent, now]
        outcome = await self.db.add_user_support_message(rid, uid, text)
        if outcome != "ok":
            errors = {"closed": "Обращение закрыто. Создайте новое.", "full": "В обращении слишком много сообщений. Создайте новое."}
            return reply(404 if outcome == "missing" else 409, {"ok": False, "error": errors.get(outcome, "Обращение не найдено.")})
        if self.support_route is not None:
            self.support_route(int(rid), source="Сайт / Mini App", updated=True)
        else:
            self.queue_support_notice(rid, updated=True)
        return reply(200, {"ok": True})

    async def support_threads(self, request):
        """GET /api/web/support/threads: the signed-in user's own tickets with admin / AI replies («Обращения в поддержку»)."""
        uid, _ = await self.session(request)
        if uid is None:
            return reply(401, {"ok": False, "error": "Войдите, чтобы увидеть обращения."})
        return reply(200, {"ok": True, "threads": await self.db.user_support_threads(uid)})

    # ----------------------------------------------------------------- live support chat (widget on the landing page and in the studio)
    async def chat_owner(self, request):
        """(uid, session token, visitor hash). A signed-in account owns its threads; the pre-login `gs_sv` cookie is claimed by the account on first use."""
        uid, token = await self.session(request)
        vh = sc.visitor_hash(request.cookies.get(sc.COOKIE), self.config.session_secret) if self.config.secrets_ok else None
        if uid is not None and vh:
            try:
                await self.db.claim_visitor_chats(vh, uid)
            except Exception:
                log.warning("support chat visitor threads were not claimed")
        return uid, token, vh

    def chat_rate(self, key, limit, window=3600):
        now = asyncio.get_running_loop().time()
        recent = [t for t in self._support_log.get(key, []) if now - t < window]
        if len(recent) >= limit:
            return False
        self._support_log[key] = [*recent, now]
        return True

    async def support_chat_thread(self, request):
        """GET /api/web/support-chat/thread?after=<id>: the owner's chat (account or visitor cookie) + live availability. Empty for a stranger."""
        uid, _, vh = await self.chat_owner(request)
        out = {"ok": True, "authed": uid is not None, "availability": sc.availability(), "faq": sc.faq_public(), "messages": [], "unread": 0, "contact": ""}
        if uid is not None or vh:
            after = request.query.get("after", "0")
            data = await self.db.chat_messages(user_id=uid, visitor_hash=None if uid is not None else vh, after=int(after) if after.isdigit() and len(after) <= 18 else 0)
            out.update(messages=data["messages"], contact=data["contact"], status=data["status"])
            out["unread"] = await self.db.chat_unread(user_id=uid, visitor_hash=None if uid is not None else vh)
        return reply(200, out)

    async def support_chat_unread(self, request):
        """GET /api/web/support-chat/unread: badge polling; strangers cost no database query."""
        uid, _, vh = await self.chat_owner(request)
        n = await self.db.chat_unread(user_id=uid, visitor_hash=None if uid is not None else vh) if (uid is not None or vh) else 0
        return reply(200, {"ok": True, "unread": n, "online": sc.availability()["online"]})

    async def support_chat_message(self, request):
        """POST /api/web/support-chat/message {text, contact?}: a signed-in user (CSRF) or a visitor (same-origin + cookie) writes to the operators."""
        uid, token, vh = await self.chat_owner(request)
        if not self.writes_ok(request, token):
            return reply(403, {"ok": False, "error": "Запрос отклонён."})
        if not request.content_type.startswith("application/json") or (request.content_length or 0) > 4096:
            return reply(400, {"ok": False, "error": "Некорректный запрос."})
        body = await self._json(request)
        text = sc.clean_text(body.get("text")) if isinstance(body, dict) else None
        if text is None:
            return reply(400, {"ok": False, "error": f"Сообщение: от {sc.MIN_TEXT} до {sc.MAX_TEXT} символов."})
        contact = sc.clean_contact(body.get("contact")) if uid is None else ""
        new_token = None
        if uid is None:
            if not self.config.secrets_ok:
                return reply(503, {"ok": False, "error": "Чат временно недоступен."})
            if vh is None:
                new_token = sc.new_visitor_token()
                vh = sc.visitor_hash(new_token, self.config.session_secret)
            ip = "ip:" + wa.ip_hash(client_ip(request), self.config.session_secret)
            if not (self.chat_rate("chv" + vh, 12) and self.chat_rate("chi" + ip, 30)):
                return reply(429, {"ok": False, "error": "Слишком много сообщений. Попробуйте позже."})
        elif not self.chat_rate(f"chu{uid}", 40):
            return reply(429, {"ok": False, "error": "Слишком много сообщений. Попробуйте позже."})
        try:
            rid, _mid, first = await self.db.chat_send(text, user_id=uid, visitor_hash=None if uid is not None else vh, contact=contact or None)
        except Exception:
            log.warning("support chat message was not stored")
            return reply(503, {"ok": False, "error": "Не удалось отправить. Попробуйте позже."})
        if self.support_route is not None:
            self.support_route(rid, source="Чат на сайте", updated=not first, force=True)   # same Telegram card as a ticket; Reply posts back into this chat
        else:
            self.queue_support_notice(rid, updated=not first)
        response = reply(200, {"ok": True, "availability": sc.availability()})
        if new_token:
            response.set_cookie(sc.COOKIE, new_token, max_age=sc.COOKIE_TTL, secure=True, httponly=True, samesite="Lax", path="/")
        return response

    async def support_chat_read(self, request):
        """POST /api/web/support-chat/read: the owner opened the chat, so the unread badge resets."""
        uid, token, vh = await self.chat_owner(request)
        if not self.writes_ok(request, token):
            return reply(403, {"ok": False, "error": "Запрос отклонён."})
        if uid is not None or vh:
            await self.db.chat_mark_read(user_id=uid, visitor_hash=None if uid is not None else vh)
        return reply(200, {"ok": True})

    async def support_chat_faq(self, request):
        """GET /api/web/support-chat/faq: four instant-answer chips (static, no AI call, no ticket)."""
        return reply(200, {"ok": True, "faq": sc.faq_public(), "availability": sc.availability()})

    async def dialogs(self, request):
        uid, _ = await self.session(request)
        if uid is None:
            return reply(401, {"ok": False, "error": "Войдите, чтобы увидеть диалоги."})
        rows, current = await self.db.list_dialogs(uid)
        return reply(200, {"ok": True, "current": str(current) if current is not None else None, "items": [public_dialog(r) for r in rows]})

    async def dialog_messages(self, request):
        uid, _ = await self.session(request)
        if uid is None:
            return reply(401, {"ok": False, "error": "Войдите, чтобы увидеть диалог."})
        did = self._dialog_id(request)
        rows = await self.db.dialog_messages(uid, did) if did is not None else None
        if rows is None:
            return reply(404, {"ok": False, "error": "Не найдено."})
        return reply(200, {"ok": True, "items": [public_message(r) for r in rows]})

    async def dialog_new(self, request):
        uid, token = await self.session(request)
        if uid is None:
            return reply(401, {"ok": False, "error": "Войдите, чтобы начать чат."})
        if not self.writes_ok(request, token):
            return reply(403, {"ok": False, "error": "Запрос отклонён."})
        return reply(200, {"ok": True, "current": str(await self.db.fresh_dialog(uid))})

    async def dialog_select(self, request):
        uid, token = await self.session(request)
        if uid is None:
            return reply(401, {"ok": False, "error": "Войдите, чтобы открыть диалог."})
        if not self.writes_ok(request, token):
            return reply(403, {"ok": False, "error": "Запрос отклонён."})
        did = self._dialog_id(request)
        if did is None or not await self.db.activate_dialog(uid, did):
            return reply(404, {"ok": False, "error": "Не найдено."})
        return reply(200, {"ok": True, "current": str(did)})

    async def dialog_hide(self, request):
        uid, token = await self.session(request)
        if uid is None:
            return reply(401, {"ok": False, "error": "Войдите, чтобы управлять чатами."})
        if not self.writes_ok(request, token):
            return reply(403, {"ok": False, "error": "Запрос отклонён."})
        did = self._dialog_id(request)
        if did is None or not await self.db.hide_dialog(uid, did):
            return reply(404, {"ok": False, "error": "Не найдено."})
        return reply(200, {"ok": True})

    # ----------------------------------------------------------------- history retention / manual clear (owner only)
    async def history_settings(self, request):
        uid, _ = await self.session(request)
        if uid is None:
            return reply(401, {"ok": False, "error": "Войдите, чтобы управлять историей."})
        return reply(200, {"ok": True, "history_retention": await self.db.history_retention(uid)})

    async def history_settings_save(self, request):
        uid, token = await self.session(request)
        if uid is None:
            return reply(401, {"ok": False, "error": "Войдите, чтобы управлять историей."})
        if not self.writes_ok(request, token):
            return reply(403, {"ok": False, "error": "Запрос отклонён."})
        try:
            body = await request.json()
        except Exception:
            body = None
        value = body.get("history_retention") if isinstance(body, dict) else None
        if not isinstance(value, str) or not await self.db.set_history_retention(uid, value):
            return reply(400, {"ok": False, "error": "Выберите срок: 1 час, 1 день, 1 неделя или 1 месяц."})
        return reply(200, {"ok": True, "history_retention": value})

    async def history_clear(self, request):
        uid, token = await self.session(request)
        if uid is None:
            return reply(401, {"ok": False, "error": "Войдите, чтобы очистить историю."})
        if not self.writes_ok(request, token):
            return reply(403, {"ok": False, "error": "Запрос отклонён."})
        await self.db.hide_history(uid)
        return reply(200, {"ok": True})

    # ----------------------------------------------------------------- personal prompt library (soft delete)
    PROMPT_CATEGORIES = ("chat", "image", "video", "photo_editor")

    async def saved_prompts(self, request):
        uid, _ = await self.session(request)
        if uid is None:
            return reply(401, {"ok": False, "error": "Войдите, чтобы открыть «Мои промпты»."})
        category = request.query.get("category")
        if category is not None and category not in self.PROMPT_CATEGORIES:
            return reply(400, {"ok": False, "error": "Неизвестная категория."})
        return reply(200, {"ok": True, "prompts": await self.db.list_saved_prompts(uid, category)})

    async def saved_prompt_create(self, request):
        uid, token = await self.session(request)
        if uid is None:
            return reply(401, {"ok": False, "error": "Войдите, чтобы сохранять промпты."})
        if not self.writes_ok(request, token):
            return reply(403, {"ok": False, "error": "Запрос отклонён."})
        try:
            body = await request.json()
        except Exception:
            body = None
        body = body if isinstance(body, dict) else {}
        text, title, category = body.get("prompt_text"), body.get("title"), body.get("category")
        if (not isinstance(text, str) or not text.strip() or len(text) > 4000 or category not in self.PROMPT_CATEGORIES
                or not (title is None or isinstance(title, str))):
            return reply(400, {"ok": False, "error": "Введите текст промпта (до 4000 символов) и выберите раздел."})
        text = text.strip()
        title = " ".join((title or "").split())[:120] or " ".join(text.split())[:60]
        if not await moderation.is_allowed(f"{title}\n{text}", visual=category != "chat"):
            return reply(422, {"ok": False, "error": moderation.BLOCK_MESSAGE})
        pid = await self.db.create_saved_prompt(uid, title, category, text)
        if pid is None:
            return reply(409, {"ok": False, "error": "Достигнут лимит: 200 сохранённых промптов. Удалите ненужные."})
        return reply(200, {"ok": True, "id": pid})

    async def saved_prompt_delete(self, request):
        uid, token = await self.session(request)
        if uid is None:
            return reply(401, {"ok": False, "error": "Войдите, чтобы управлять промптами."})
        if not self.writes_ok(request, token):
            return reply(403, {"ok": False, "error": "Запрос отклонён."})
        try:
            pid = int(request.match_info["pid"])
        except ValueError:
            return reply(400, {"ok": False, "error": "Некорректный промпт."})
        if not await self.db.archive_saved_prompt(uid, pid):
            return reply(404, {"ok": False, "error": "Промпт не найден."})
        return reply(200, {"ok": True})

    async def saved_prompt_category(self, request):
        """Move a saved template to another section (chat / image / video / photo_editor); moderation re-checks it for visual sections."""
        uid, token = await self.session(request)
        if uid is None:
            return reply(401, {"ok": False, "error": "Войдите, чтобы управлять промптами."})
        if not self.writes_ok(request, token):
            return reply(403, {"ok": False, "error": "Запрос отклонён."})
        try:
            pid = int(request.match_info["pid"])
        except ValueError:
            return reply(400, {"ok": False, "error": "Некорректный промпт."})
        category = (await self._json(request) or {}).get("category")
        if category not in self.PROMPT_CATEGORIES:
            return reply(400, {"ok": False, "error": "Неизвестная категория."})
        if not await self.db.set_saved_prompt_category(uid, pid, category):
            return reply(404, {"ok": False, "error": "Промпт не найден."})
        return reply(200, {"ok": True, "category": category})

    # ----------------------------------------------------------------- notification bell (history is kept per account)
    @staticmethod
    def notification_public(row):
        return {"id": int(row["id"]), "kind": row["kind"], "title": row["title"], "body": row["body"], "link": row["link"],
                "ref": row.get("ref"), "at": row["created_at"], "read": bool(row["read"])}

    async def notifications(self, request):
        uid, _ = await self.session(request)
        if uid is None:
            return reply(401, {"ok": False, "error": "Войдите, чтобы видеть уведомления."})
        rows, unread, promos = await self.db.list_notifications(uid)
        return reply(200, {"ok": True, "items": [self.notification_public(r) for r in rows], "unread": unread, "promos": promos},
                     headers={"Cache-Control": "no-store"})

    async def notifications_read(self, request):
        uid, token = await self.session(request)
        if uid is None:
            return reply(401, {"ok": False, "error": "Войдите, чтобы видеть уведомления."})
        if not self.writes_ok(request, token):
            return reply(403, {"ok": False, "error": "Запрос отклонён."})
        data = await self._json(request) or {}
        ids = data.get("ids")
        if ids is not None and (not isinstance(ids, list) or len(ids) > 100 or not all(isinstance(i, int) and not isinstance(i, bool) for i in ids)):
            return reply(400, {"ok": False, "error": "Некорректный запрос."})
        await self.db.mark_notifications_read(uid, ids)
        return reply(200, {"ok": True})

    async def notifications_settings(self, request):
        uid, token = await self.session(request)
        if uid is None:
            return reply(401, {"ok": False, "error": "Войдите, чтобы менять настройки."})
        if not self.writes_ok(request, token):
            return reply(403, {"ok": False, "error": "Запрос отклонён."})
        data = await self._json(request) or {}
        if not isinstance(data.get("promos"), bool):
            return reply(400, {"ok": False, "error": "Некорректное значение."})
        await self.db.set_promo_consent(uid, data["promos"])
        return reply(200, {"ok": True, "promos": data["promos"]})

    async def admin_notifications_broadcast(self, request):
        """Staff announcement: reaches only accounts that agreed to promotions / announcements in their profile."""
        uid, denied = await self.admin_gate(request, True)
        if denied:
            return denied
        data = await self._json(request) or {}
        title, body, link = data.get("title"), data.get("body", ""), data.get("link", "")
        if (not isinstance(title, str) or not 3 <= len(title.strip()) <= 120 or not isinstance(body, str) or len(body) > 300
                or not isinstance(link, str) or len(link) > 200 or (link and not re.fullmatch(r"#[a-z]{2,20}|/[A-Za-z0-9/_?=&#.-]{0,190}", link))):
            return reply(400, {"ok": False, "error": "Заголовок 3–120 знаков, текст до 300, ссылка вида #library или /app."})
        sent = await self.db.broadcast_promo(title.strip(), body.strip(), link)
        await self.db.audit(uid, "notification_broadcast", "notifications", {"title": title.strip()[:60], "sent": sent})
        return reply(200, {"ok": True, "sent": sent})

    # ----------------------------------------------------------------- prompt enhancer (1 credit, Reserve -> model -> Capture / Refund)
    ENHANCE_PRICE = 1  # default / floor when no daily price is configured
    ENHANCE_MODES = ("fast", "creative")
    ENHANCE_KINDS = ("image", "video")
    ENHANCE_MAX_INPUT = aa.WEB_MEDIA_PROMPT
    ENHANCE_TIMEOUT = 25  # seconds for the whole OpenRouter call
    # Composer «Стили»: id -> modifier. The client appends the same text to the image prompt on generation (app.html STYLES, a test keeps
    # them equal); here it only tells the enhancer which style the rewrite has to fit. Unknown ids are rejected.
    ENHANCE_STYLES = {
        "photoreal": "Фотореализм, студийный свет, высокая детализация, натуральная текстура кожи и материалов, резкий фокус, глубина резкости как у полнокадровой камеры",
        "cinema": "Кинематографичный кадр, глубокая цветокоррекция, анаморфная оптика, драматичный контровой свет, широкоформатная композиция",
        "anime": "Аниме-иллюстрация, чёткие линии, выразительные глаза, плоская заливка цветом с мягкими тенями, яркая палитра, детализированный фон в духе студийной анимации",
        "render3d": "3D-рендер в стиле Pixar, мягкий свет, округлые формы, гладкие материалы, тёплая палитра, объёмные тени",
        "watercolor": "Акварельная иллюстрация, мягкие переходы, прозрачные лессировки, расплывающиеся края пятен, фактура бумаги, светлая пастельная палитра",
        "neon": "Неон и киберпанк, ночной город, яркое свечение вывесок, отражения на мокром асфальте, контраст розового и голубого",
        "minimal": "Минимализм, чистая композиция, много воздуха, один акцент, спокойная ограниченная палитра, ровный мягкий свет",
        "sovietretro": "Советское ретро-фото, плёночное зерно, выцветшие тёплые тона, 1970-е, мягкий фокус, лёгкая виньетка, бытовая атмосфера эпохи",
        "interior": "Интерьерный рендер, архитектурная визуализация, мягкий дневной свет, реалистичные материалы, широкоугольный ракурс, выверенная перспектива",
        "anim3d": "3D-анимация, выразительные персонажи, объёмный свет, яркие цвета, мягкая глубина резкости, кадр из полнометражного мультфильма",
        "cyberpunk": "Киберпанк, неоновые огни, дождь, футуристичный мегаполис, голограммы, плотный туман, высокий контраст и холодные тени",
        "film35": "Киноплёнка 35мм, зерно, винтажная цветокоррекция, кинематографичный кадр, мягкое halation вокруг светов, приглушённые чёрные",
    }

    def enhance_price(self, mode):
        try:
            value = int(self.enhance_prices()[mode]) if self.enhance_prices else self.ENHANCE_PRICE
        except Exception:
            value = self.ENHANCE_PRICE
        return value if value >= 1 else self.ENHANCE_PRICE

    def enhance_price_map(self):
        return {mode: self.enhance_price(mode) for mode in self.ENHANCE_MODES}

    async def prompt_enhance(self, request):
        uid, token = await self.session(request)
        if uid is None:
            return reply(401, {"ok": False, "error": "Войдите, чтобы улучшить промпт."})
        if not self.writes_ok(request, token):
            return reply(403, {"ok": False, "error": "Запрос отклонён."})
        try:
            body = await request.json()
        except Exception:
            body = None
        prompt = body.get("prompt") if isinstance(body, dict) else None
        mode, kind = (body.get("mode"), body.get("kind")) if isinstance(body, dict) else (None, None)
        style_id = body.get("style") if isinstance(body, dict) else None
        if style_id in ("", None):
            style_id = None
        if (not isinstance(prompt, str) or not prompt.strip() or len(prompt) > self.ENHANCE_MAX_INPUT
                or not isinstance(mode, str) or mode not in self.ENHANCE_MODES or not isinstance(kind, str) or kind not in self.ENHANCE_KINDS
                or (style_id is not None and (not isinstance(style_id, str) or style_id not in self.ENHANCE_STYLES))):
            return reply(400, {"ok": False, "error": f"Опишите идею (до {self.ENHANCE_MAX_INPUT} символов) и выберите режим."})
        prompt = prompt.strip()
        price = self.enhance_price(mode)
        if self.enhancer is None:
            return reply(503, {"ok": False, "error": "Помощник временно недоступен."})
        if not await moderation.is_allowed(prompt, visual=True):
            return reply(422, {"ok": False, "error": moderation.BLOCK_MESSAGE})
        # Idempotency: a client retry (network drop, timeout) of the same request id never pays twice.
        rid = body.get("request_id") if isinstance(body, dict) else None
        rid = rid if isinstance(rid, str) and re.fullmatch(r"[A-Za-z0-9_-]{8,64}", rid) else None
        if rid:
            fingerprint = hashlib.sha256(json.dumps([mode, kind, prompt, style_id] if style_id else [mode, kind, prompt], ensure_ascii=False).encode()).hexdigest()
            state, saved = await self.db.enhance_claim(uid, rid, fingerprint)
            if state == "conflict":
                return reply(409, {"ok": False, "error": "Этот запрос уже использован с другим текстом."})
            if state == "pending":
                return reply(409, {"ok": False, "error": "Запрос ещё выполняется. Подождите."})
            if state == "done":
                return reply(200, {"ok": True, "prompt": saved["result_text"], "credits": saved["credits"], "replayed": True})
            if state == "failed":
                return reply(502, {"ok": False, "error": "Не удалось улучшить промпт. Кредит возвращён."})
        if uid in self._enhancing:
            return reply(429, {"ok": False, "error": "Подождите завершения предыдущего запроса."})
        self._enhancing.add(uid)
        try:
            budget = self.guard.budget(price) if self.guard is not None else None  # atomic per-user cap inside the reserve
            try:
                reservation = await self.db.reserve_credits(uid, price, "Улучшение промпта", paid_only=mode == "creative", budget=budget)
            except BudgetExceeded:
                return reply(429, {"ok": False, "error": aa.ERR_USER_LIMIT.format(limit=self.guard.user_cr_per_hour)})
            if reservation is None:
                return reply(402, {"ok": False, "error": f"Недостаточно монеток: нужно {price}."})
            # The reservation is a durable ledger row (split included): a crash before the capture is refunded by the stale
            # reservation sweep. The refund is committed BEFORE the user is told that the credit is back.
            failure = None
            try:
                call = self.enhancer(mode, kind, prompt, style=self.ENHANCE_STYLES[style_id]) if style_id else self.enhancer(mode, kind, prompt)
                text, api_usd, estimated, model = await asyncio.wait_for(call, self.ENHANCE_TIMEOUT)
                if not isinstance(text, str) or not text.strip():
                    raise AIError("empty")
            except asyncio.CancelledError:
                try:
                    await asyncio.shield(self.db.refund_credits(uid, reservation, "Возврат: улучшение промпта"))
                except Exception:
                    log.exception("prompt enhance refund failed")
                raise
            except Exception as error:
                log.warning("prompt enhance failed: %s", type(error).__name__)
                failure = error
            if failure is None:
                try:
                    await self.db.capture_credits(uid, reservation, price, "Улучшение промпта", api_usd=api_usd,
                                                  model=model, api_estimated=estimated)
                    if rid:
                        await self._enhance_finish(uid, rid, "done", text.strip(), price)
                    return reply(200, {"ok": True, "prompt": text.strip(), "credits": price})
                except Exception as error:  # the capture did not commit: nothing was charged -> release below
                    log.warning("prompt enhance capture failed: %s", type(error).__name__)
                    failure = error
            try:
                refunded = await asyncio.shield(self.db.refund_credits(uid, reservation, "Возврат: улучшение промпта"))
                if rid:
                    await self._enhance_finish(uid, rid, "failed")
            except Exception:
                log.exception("prompt enhance refund failed")
                return reply(502, {"ok": False, "error": "Не удалось улучшить промпт. Возврат монеток будет выполнен автоматически."})
            return reply(502, {"ok": False, "error": "Не удалось улучшить промпт. Кредит возвращён." if refunded is not False
                                                       else "Не удалось улучшить промпт."})
        finally:
            self._enhancing.discard(uid)

    async def _enhance_finish(self, uid, rid, state, text=None, credits=None):
        try:
            await self.db.enhance_finish(uid, rid, state, text, credits)
        except Exception:
            log.exception("enhance request state was not saved")  # the next retry sees 'pending' -> expires -> refunded sweep

    # ----------------------------------------------------------------- trends showcase + private share links
    async def is_admin(self, uid):
        """ADMIN_IDS (Telegram id of the account) or WEB_ADMIN_EMAILS (verified e-mail identity); decided on the server only."""
        ids, emails = admin_ids(), admin_emails()
        if ids:
            tid = await self.db.account_telegram_id(uid)
            if tid is not None and int(tid) in ids:
                return True
        if emails:
            mail = await self.db.account_email(uid)
            return bool(mail) and mail.lower() in emails
        return False

    def public_base(self):
        return self.config.base_url or "https://gptstudioai.ru"

    async def ref_code(self, uid):
        """The author's referral code = the id of the bot's /start ref_<id> link; empty for a web-only account."""
        tid = await self.db.account_telegram_id(uid)
        return str(int(tid)) if tid else ""

    def before_file(self, row):
        """(path, mime) of the small «До» copy of an image-to-image work (stored with the result), else (None, None)."""
        result = row.get("result") if isinstance(row.get("result"), dict) else {}
        entry = result.get("before") if isinstance(result.get("before"), dict) else None
        path = wa.safe_result_path(self.config.storage_path, entry.get("key")) if entry and self.config.storage_path else None
        mime = entry.get("mime") if entry else None
        return (path, mime) if path and mime == "image/webp" and os.path.isfile(path) else (None, None)

    def ref_video_file(self, row):
        """(path, mime) of the reference clip a video work was made from (public only for an approved trend), else (None, None)."""
        result = row.get("result") if isinstance(row.get("result"), dict) else {}
        entry = result.get("ref_video") if isinstance(result.get("ref_video"), dict) else None
        path = wa.safe_result_path(self.config.storage_path, entry.get("key")) if entry and self.config.storage_path else None
        return (path, "video/mp4") if path and os.path.isfile(path) else (None, None)

    def style_ref_file(self, row):
        """(path, mime) of the explicitly chosen public «Референс стиля» (a small WEBP copy), else (None, None)."""
        key, mime = row.get("style_ref_key"), row.get("style_ref_mime")
        path = wa.safe_result_path(self.config.storage_path, key) if key and self.config.storage_path else None
        return (path, mime) if path and mime == "image/webp" and os.path.isfile(path) else (None, None)

    def input_ref_file(self, row, index):
        refs = Database_input_refs(row.get("result"))
        entry = refs[index] if 0 <= index < len(refs) else None
        path = wa.safe_result_path(self.config.storage_path, entry.get("key")) if entry and self.config.storage_path else None
        return (path, "image/webp") if path and os.path.isfile(path) else (None, None)

    def work_file(self, row, index=0):
        files = ((row.get("result") or {}).get("files") or []) if isinstance(row.get("result"), dict) else []
        entry = files[index] if 0 <= index < len(files) and isinstance(files[index], dict) else None
        path = wa.safe_result_path(self.config.storage_path, entry.get("key")) if entry and self.config.storage_path else None
        mime = entry.get("mime") if entry and entry.get("mime") in MEDIA_MIMES else None
        return (path, mime) if path and mime and os.path.isfile(path) else (None, None)

    async def history_input_ref(self, request):
        """The author's own small copy of one input photo (for the «Референс стиля» picker); never public."""
        uid, _ = await self.session(request)
        if uid is None:
            return reply(401, {"ok": False, "error": "Войдите."})
        row = await self.db.get_generation(uid, request.match_info["gid"])
        try:
            index, result = int(request.match_info["n"]), (row or {}).get("result") or {}
            if index == 0 and result.get("before") and not result.get("input_refs"):   # one source photo: the «До» copy
                row = {"result": {"input_refs": [result["before"]]}}
            path, mime = self.input_ref_file(row or {}, index)
        except ValueError:
            path = None
        if not path:
            return reply(404, {"ok": False, "error": "Не найдено."})
        return web.FileResponse(path, headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff", "Content-Type": mime,
                                               "Content-Disposition": "inline", "Referrer-Policy": "no-referrer"})

    # ----------------------------------------------------------------- «Роли» чата
    async def roles_list(self, request):
        uid, _ = await self.session(request)
        if uid is None:
            return reply(401, {"ok": False, "error": "Войдите."})
        mine = await self.db.list_chat_roles(uid)
        return reply(200, {"ok": True, "builtin": [chat_roles.public(r) for r in chat_roles.BUILTIN], "custom": [chat_roles.public(r) for r in mine], "limit": chat_roles.CUSTOM_LIMIT})

    async def roles_save(self, request):
        uid, token = await self.session(request)
        if uid is None:
            return reply(401, {"ok": False, "error": "Войдите."})
        if not self.writes_ok(request, token) or (request.content_length or 0) > 8192:
            return reply(403, {"ok": False, "error": "Запрос отклонён."})
        try:
            data = await request.json()
            name, icon, desc, prompt = chat_roles.clean(data)
        except chat_roles.RoleError as error:
            return reply(400, {"ok": False, "error": str(error)})
        except Exception:
            return reply(400, {"ok": False, "error": "Некорректные данные роли."})
        rid = request.match_info.get("rid")
        if rid is not None and not chat_roles.ROLE_ID.fullmatch(rid) or (rid or "c:").startswith("b:"):
            return reply(404, {"ok": False, "error": "Роль не найдена."})
        if not await moderation.is_allowed(f"{name}\n{desc}\n{prompt}"):
            return reply(422, {"ok": False, "error": moderation.BLOCK_MESSAGE})
        saved = await self.db.save_chat_role(uid, rid, name, icon, desc, prompt, chat_roles.CUSTOM_LIMIT)
        if saved == "limit":
            return reply(409, {"ok": False, "error": f"Можно создать не больше {chat_roles.CUSTOM_LIMIT} своих ролей."})
        if saved is None:
            return reply(404, {"ok": False, "error": "Роль не найдена."})
        return reply(200, {"ok": True, "role": chat_roles.public(saved)})

    async def roles_delete(self, request):
        uid, token = await self.session(request)
        if uid is None:
            return reply(401, {"ok": False, "error": "Войдите."})
        if not self.writes_ok(request, token):
            return reply(403, {"ok": False, "error": "Запрос отклонён."})
        if not await self.db.delete_chat_role(uid, request.match_info["rid"]):
            return reply(404, {"ok": False, "error": "Роль не найдена."})
        return reply(200, {"ok": True})

    # ----------------------------------------------------------------- «Проекты»: группировка чатов и работ (project_id — только метка)
    async def _project_ctx(self, request, write=False):
        """-> (uid, None) or (None, error response). Writes need same-origin + CSRF like the other account mutations."""
        uid, token = await self.session(request)
        if uid is None:
            return None, reply(401, {"ok": False, "error": "Войдите."})
        if write and (not self.writes_ok(request, token) or (request.content_length or 0) > 16384):
            return None, reply(403, {"ok": False, "error": "Запрос отклонён."})
        return uid, None

    @staticmethod
    def _project_id(request):
        raw = request.match_info["pid"]
        return int(raw) if proj.PROJECT_ID.fullmatch(raw) else None

    async def projects_list(self, request):
        uid, err = await self._project_ctx(request)
        if err:
            return err
        return reply(200, {"ok": True, "items": [proj.public(r) for r in await self.projects.list(uid)], "limit": proj.LIMIT})

    async def projects_save(self, request):
        uid, err = await self._project_ctx(request, write=True)
        if err:
            return err
        pid = None
        if "pid" in request.match_info:
            pid = self._project_id(request)
            if pid is None:
                return reply(404, {"ok": False, "error": "Проект не найден."})
        try:
            title, icon, desc = proj.clean(await request.json())
        except proj.ProjectError as error:
            return reply(400, {"ok": False, "error": str(error)})
        except Exception:
            return reply(400, {"ok": False, "error": "Некорректные данные проекта."})
        if not await moderation.is_allowed(f"{title}\n{desc}"):
            return reply(422, {"ok": False, "error": moderation.BLOCK_MESSAGE})
        saved = await self.projects.save(uid, pid, title, icon, desc)
        if saved == "limit":
            return reply(409, {"ok": False, "error": f"Можно создать не больше {proj.LIMIT} проектов."})
        if saved is None:
            return reply(404, {"ok": False, "error": "Проект не найден."})
        return reply(200, {"ok": True, "project": proj.public(saved)})

    async def projects_delete(self, request):
        uid, err = await self._project_ctx(request, write=True)
        if err:
            return err
        pid = self._project_id(request)
        if pid is None or not await self.projects.delete(uid, pid):
            return reply(404, {"ok": False, "error": "Проект не найден."})
        return reply(200, {"ok": True})

    async def projects_assign(self, request):
        uid, err = await self._project_ctx(request, write=True)
        if err:
            return err
        try:
            kind, ids, pid = proj.parse_assign(await request.json())
        except proj.ProjectError as error:
            return reply(400, {"ok": False, "error": str(error)})
        except Exception:
            return reply(400, {"ok": False, "error": "Некорректный запрос."})
        moved = await self.projects.assign(uid, kind, ids, pid)
        if moved is None:
            return reply(404, {"ok": False, "error": "Проект не найден."})
        return reply(200, {"ok": True, "moved": moved})

    async def projects_feed(self, request):
        uid, err = await self._project_ctx(request)
        if err:
            return err
        pid = self._project_id(request)
        cursor = None
        if request.query.get("cursor"):
            cursor = proj.decode_cursor(request.query["cursor"])
            if cursor is None:
                return reply(400, {"ok": False, "error": "Некорректный курсор."})
        try:
            limit = int(request.query.get("limit", "20"))
        except ValueError:
            return reply(400, {"ok": False, "error": "Некорректный лимит."})
        kind = request.query.get("kind") or None
        if kind is not None and kind not in proj.KINDS:
            return reply(400, {"ok": False, "error": "Некорректный раздел."})
        got = await self.projects.feed(uid, pid, limit, cursor, kind) if pid is not None else None
        if got is None:
            return reply(404, {"ok": False, "error": "Проект не найден."})
        rows, more = got
        mark = await self.watermark_job_id(uid)
        items = [{"kind": r["kind"], **(public_job(r["row"], mark) if "row" in r else {"id": r["id"], "title": r["title"], "total": r["total"], "at": r["ts"].isoformat()})} for r in rows]
        return reply(200, {"ok": True, "items": items, "next": proj.encode_cursor(rows[-1]["ts"], rows[-1]["key"]) if more and rows else None})

    async def trend_publish(self, request):
        uid, token = await self.session(request)
        if uid is None:
            return reply(401, {"ok": False, "error": "Войдите, чтобы опубликовать работу."})
        if not self.writes_ok(request, token):
            return reply(403, {"ok": False, "error": "Запрос отклонён."})
        gid = request.match_info["gid"]
        row = await self.db.get_generation(uid, gid)
        kind = work_kind(row) if row and row["status"] == "succeeded" and row["action"] in ("generate", "photo_edit") else None
        if kind is None:
            return reply(404, {"ok": False, "error": "Опубликовать можно только готовое фото, видео или музыку."})
        if not await moderation.is_allowed(row["prompt"], visual=True):
            return reply(422, {"ok": False, "error": moderation.BLOCK_MESSAGE})
        admin = await self.is_admin(uid)
        try:
            body = await request.json() if request.can_read_body and (request.content_length or 0) <= 512 else {}
        except Exception:
            body = {}
        style_ref = body.get("style_ref") if isinstance(body, dict) else None
        state, saved = await self.db.set_trend_status(uid, gid, "approved" if admin else "pending", pending_limit=TREND_PENDING_LIMIT, style_ref=style_ref)
        if state == "style_ref":
            return reply(400, {"ok": False, "error": "Выберите «Референс стиля» среди ваших фото или «Без фото-референса».", "style_ref_required": True})
        if state == "missing":
            return reply(404, {"ok": False, "error": "Не найдено."})
        if state == "rejected":
            return reply(409, {"ok": False, "error": "Эта работа не прошла модерацию Идей."})
        if state == "limit":
            return reply(429, {"ok": False, "error": "Слишком много работ ждут проверки. Дождитесь решения по прежним."})
        if state == "already":
            return reply(200, {"ok": True, "status": saved["trend_status"], "message": "Работа уже в Идеях." if saved["trend_status"] == "approved" else "Работа уже на модерации."})
        if admin:
            return reply(200, {"ok": True, "status": "approved", "message": "Опубликовано в Идеях"})
        if self.trend_notify is not None:
            path, mime = self.work_file(saved)
            try:
                await self.trend_notify({"id": str(saved["id"]), "kind": kind, "model": model_title(saved["model_slot"]),
                                         "prompt": saved["prompt"][:800], "path": path, "mime": mime})
            except Exception:
                log.warning("trend moderation notice was not delivered", exc_info=True)
        return reply(200, {"ok": True, "status": "pending", "message": "Отправлено на модерацию — после проверки появится в Идеях"})

    def trend_public(self, row):
        kind = work_kind(row)
        slot = row["model_slot"]
        files = row["result"]["files"]
        item = {"id": str(row["id"]), "kind": kind, "mode": kind, "model": slot if slot in mc.ALL else "", "label": model_title(slot),
                "prompt": row["prompt"][:mc.PRODUCT_PROMPT], "title": short_title(row["prompt"], kind), "mime": files[0].get("mime"),
                "media_url": f"/api/public/trends/{row['id']}/media"}
        if item["title"].startswith("Идея для "):
            item["title"] += f" · {item['label']} · {item['id'][:6]}"
        if kind == "music":  # genre prompt = `prompt`; the chart also shows the track title, a lyrics snippet and the cover
            tracks = _public_tracks(row["result"])
            first = tracks[0] if tracks else {}
            item["track_title"] = first.get("title", "")
            item["lyrics"] = first.get("lyrics", "")[:300]
            if cover_index(row) is not None:
                item["cover_url"] = f"/api/public/trends/{row['id']}/media?part=cover"
        elif kind == "image" and self.before_file(row)[0]:
            item["before_url"] = f"/api/public/trends/{row['id']}/media?part=before"
        if kind == "video" and self.ref_video_file(row)[0]:
            item["ref_video_url"] = f"/api/public/trends/{row['id']}/media?part=refvideo"
            item["ref_video_seconds"] = (row["result"]["ref_video"].get("seconds") or 0)
            item["refs"] = 1
        if kind == "image" and self.style_ref_file(row)[0]:
            item["style_ref_url"] = f"/api/public/trends/{row['id']}/media?part=style"
            item["refs"] = 1
        return item

    async def public_trends(self, request):
        rows = [r for r in await self.db.list_trends(24) if work_kind(r)]
        items = [self.trend_public(r) for r in rows if self.work_file(r)[0]]
        try:
            stats = await self.db.entity_like_stats("user_trend", [i["id"] for i in items])
        except Exception:
            stats = {}
        for it in items:
            it["likes_count"] = stats.get(it["id"], (0, False))[0]
        return reply(200, {"ok": True, "items": items},
                     headers={"Cache-Control": "public, max-age=60", "X-Content-Type-Options": "nosniff"})

    async def watermark_job_id(self, uid):
        """Id of the account's free-trial job that is still watermarked (None once the account has paid, or without a trial)."""
        fn = getattr(self.db, "watermark_job", None)
        if fn is None:
            return None
        try:
            return await fn(uid)
        except Exception:
            log.warning("watermark state is unavailable", exc_info=True)
            return None

    async def marked(self, path, mime):
        """FileResponse-less delivery of a watermarked COPY of an image (the original stays on disk); None when it cannot be drawn."""
        import watermark

        def draw():
            with open(path, "rb") as handle:
                return watermark.apply(handle.read(), mime)
        try:
            return await asyncio.to_thread(draw)
        except Exception:
            log.warning("watermark failed", exc_info=True)
            return None

    async def is_trial_work(self, row):
        """A public / shared copy of a free-trial result keeps the watermark until its author has paid."""
        fn = getattr(self.db, "trial_work_marked", None)
        if fn is None or not row or not row.get("id"):
            return False
        try:
            return bool(await fn(row["id"]))
        except Exception:
            return False

    async def media_response_marked(self, row, cache):
        path, mime = self.work_file(row)
        if path and mime in ("image/png", "image/jpeg", "image/webp") and await self.is_trial_work(row):
            done = await self.marked(path, mime)
            if done is None:
                return reply(404, {"ok": False, "error": "Не найдено."})
            return web.Response(body=done[0], headers={"Cache-Control": "private, no-store" if cache.startswith("private") else "public, max-age=60", "X-Content-Type-Options": "nosniff",
                                                       "Content-Type": done[1], "Content-Disposition": "inline", "Referrer-Policy": "no-referrer"})
        return self.media_response(row, cache)

    def media_response(self, row, cache):
        path, mime = self.work_file(row)
        if not path:
            return reply(404, {"ok": False, "error": "Не найдено."})
        return web.FileResponse(path, headers={"Cache-Control": cache, "X-Content-Type-Options": "nosniff", "Content-Type": mime,
                                               "Content-Disposition": "inline", "Referrer-Policy": "no-referrer"})

    async def _trend_poster(self, path):
        """One bounded decoder per process. Call only after checking public visibility."""
        import subprocess
        import time

        def decode():
            try:
                result = subprocess.run(
                    ["ffmpeg", "-nostdin", "-v", "error", "-protocol_whitelist", "file",
                     "-format_whitelist", "mov,matroska,webm", "-threads", "1", "-i", os.fspath(path),
                     "-an", "-sn", "-frames:v", "1", "-vf",
                     "scale=480:480:force_original_aspect_ratio=decrease,thumbnail=12",
                     "-threads", "1", "-q:v", "4", "-f", "image2pipe", "-vcodec", "mjpeg", "-"],
                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=6, check=True)
                if result.stdout.startswith(bytes.fromhex("ffd8")) and len(result.stdout) <= 512 * 1024:
                    return result.stdout
            except (OSError, subprocess.SubprocessError):
                return None

        try:
            stat = os.stat(path)
        except OSError:
            return web.Response(status=404)
        key = (os.fspath(path), stat.st_mtime_ns, stat.st_size)
        async with self._poster_lock:
            expires, data = self._poster_cache.get(key, (0, None))
            if expires <= time.monotonic():
                data = await asyncio.to_thread(decode)
                if len(self._poster_cache) >= 128:
                    self._poster_cache.pop(next(iter(self._poster_cache)))
                self._poster_cache[key] = (time.monotonic() + (3600 if data else 60), data)
        if not data:
            return web.Response(status=404)
        return web.Response(body=data, content_type="image/jpeg",
                            headers={"Cache-Control": "public, max-age=300", "X-Content-Type-Options": "nosniff"})

    async def public_trend_media(self, request):
        row = await self.db.get_trend(request.match_info["gid"]) or {}
        if request.query.get("part") == "poster":
            path, mime = self.work_file(row)
            if path and (mime or "").startswith("video/"):
                return await self._trend_poster(path)
            return web.Response(status=404)
        if request.query.get("part") == "cover":
            return await self.cover_response(row, "public, max-age=300")
        if request.query.get("part") == "refvideo":
            path, mime = self.ref_video_file(row) if row else (None, None)
            return web.FileResponse(path, headers={"Cache-Control": "public, max-age=300", "X-Content-Type-Options": "nosniff", "Content-Type": mime,
                                                   "Content-Disposition": "inline", "Referrer-Policy": "no-referrer"}) if path else web.Response(status=404)
        if request.query.get("part") == "style":
            path, mime = self.style_ref_file(row) if row else (None, None)
            return web.FileResponse(path, headers={"Cache-Control": "public, max-age=300", "X-Content-Type-Options": "nosniff", "Content-Type": mime,
                                                   "Content-Disposition": "inline", "Referrer-Policy": "no-referrer"}) if path else web.Response(status=404)
        if request.query.get("part") == "before":
            path, mime = self.before_file(row)
            return self.media_response({**row, "result": {"files": [{"key": row["result"]["before"]["key"], "mime": mime}]}}, "public, max-age=300") if path else web.Response(status=404)
        return await self.media_response_marked(row, "public, max-age=300")

    async def cover_response(self, row, cache):
        """The cover image of a music work as its own response (404 for any work without one)."""
        idx = cover_index(row) if row else None
        if idx is None:
            return reply(404, {"ok": False, "error": "Не найдено."})
        return await self.media_response_marked({**row, "result": {"files": [row["result"]["files"][idx]]}}, cache)

    # ----------------------------------------------------------------- admin-managed trend cards (hero «летающие карточки» + «Идеи»)
    SITE_IMAGE_MAX, SITE_VIDEO_MAX, SITE_TEXT_MAX = 8 * 1024 * 1024, 20 * 1024 * 1024, 20000
    SITE_AUDIO_MAX = 10 * 1024 * 1024   # the optional audio track of a trend card (MP3 / M4A / WAV)
    SITE_LIMITS = {"title": 80, "badge": 30, "category": 40, "description": 400, "prompt": 4000, "model": 60}

    def site_storage(self):
        root = self.config.storage_path
        return ResultStorage(os.path.join(root, "site")) if root else None

    @staticmethod
    def sniff_media(data):
        """Real file signature (never the client's Content-Type): JPEG / PNG / WEBP images and MP4 video."""
        if data[:3] == b"\xff\xd8\xff":
            return "image/jpeg"
        if data[:8] == b"\x89PNG\r\n\x1a\n":
            return "image/png"
        if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
            return "image/webp"
        if data[4:8] == b"ftyp":
            return "video/mp4"
        return None

    async def support_moderator_ids(self):
        """Accounts the super-admin made support moderators (app_settings `support_moderators`, comma-separated user / Telegram ids)."""
        raw = (await self.db.get_settings("support_moderators")).get("support_moderators") or ""
        return {int(x) for x in raw.split(",") if x.strip().isdigit()}

    async def is_support_moderator(self, uid):
        """A scoped role: ONLY the support desk (admin_gate scope="support"). It never implies is_admin."""
        ids = await self.support_moderator_ids()
        if not ids:
            return False
        if int(uid) in ids:
            return True
        tid = await self.db.account_telegram_id(uid)
        return tid is not None and int(tid) in ids

    async def admin_gate(self, request, write, scope="admin"):
        """(uid, None) for a signed-in administrator, else (None, error response): 404 anybody else, 403 bad CSRF.
        scope="support" additionally lets a support moderator in; a moderator on any other (default) scope gets 403."""
        uid, token = await self.session(request)
        if uid is None:
            return None, not_found()
        if not await self.is_admin(uid):
            if not await self.is_support_moderator(uid):
                return None, not_found()  # Zero-Exposure: to everybody else the admin API simply does not exist
            if scope != "support":
                return None, reply(403, {"ok": False, "error": "Недостаточно прав."})
        if write and not self.writes_ok(request, token):
            return None, reply(403, {"ok": False, "error": "Запрос отклонён."})
        return uid, None

    @staticmethod
    def in_place(row, placement):
        """Is the card shown in the Trends showcase ('trend') / the Hero rotation ('hero'); rows older than the two switches use `placement`."""
        if "in_trends" in row and "in_hero" in row:
            return bool(row["in_hero"] if placement == "hero" else row["in_trends"])
        return row.get("placement") == placement

    def site_item(self, row, admin=False, viewer=None):
        spec = mc.ALL.get(row["model"])
        mode = spec.kind if spec and spec.kind in ("image", "video", "music") else ("video" if row["kind"] == "video" else "image")
        stamp = int(row["updated_at"].timestamp())
        title = row["title"]
        if not admin and (not title.strip() or ti.prompt_title(title, row["prompt"])):
            title = ti.idea_title(row["prompt"])
        item = {"id": row["id"], "placement": row["placement"], "kind": row["kind"], "title": title, "badge": row["badge"],
                "category": row["category"], "description": row["description"], "prompt": row["prompt"], "model": row["model"], "mode": mode,
                "label": model_title(row["model"]) if spec else (row["badge"] or ""), "official": bool(row["official"]),
                "mime": row["media_mime"], "media_url": f"/api/public/site-trends/{row['id']}/media?v={stamp}",
                "sort_order": row["sort_order"], "in_trends": self.in_place(row, "trend"), "in_hero": self.in_place(row, "hero"),
                "refs": int(row.get("reference_count") or 0), "ref_id": row.get("ref_id") or "", "stars": int(row.get("uses") or 0),
                "likes_count": int(row.get("likes_count") or 0)}
        if row["model"] == "faceswap_multi":
            item["label"] = "Замена двух лиц"
        if admin and not row["enabled"]:
            item["media_url"] = f"/api/web/admin/site-trends/{row['id']}/preview?v={stamp}"
        if row.get("before_key"):
            item["before_url"] = f"/api/public/site-trends/{row['id']}/media?part=before&v={stamp}"
        if row.get("drive_key") and spec and spec.model in mc.DRIVE_MODELS:
            item["drive_url"] = f"/api/public/site-trends/{row['id']}/media?part=drive&v={stamp}"
        if row.get("audio_key"):
            item["audio_url"] = f"/api/public/site-trends/{row['id']}/media?part=audio&v={stamp}"
        if admin:
            item.update(enabled=bool(row["enabled"]), mine=viewer is not None and row.get("created_by") == viewer, manual=bool(row.get("manual_edit")),
                        disabled_reason=row.get("disabled_reason") or "", has_demo=bool(row.get("demo_prompt")))
        return item

    async def public_site_trends(self, request):
        placement = request.query.get("placement")
        if placement not in ("hero", "trend"):
            return reply(400, {"ok": False, "error": "Некорректный запрос."})
        try:
            rows = [r for r in await self.db.list_site_trends(None, enabled_only=True) if self.in_place(r, placement)][:SITE_TRENDS_PUBLIC_CAP]
        except Exception:
            log.warning("site trends are unavailable", exc_info=True)
            rows = []  # the pages fall back to their built-in cards
        return reply(200, {"ok": True, "items": [self.site_item(r) for r in rows]}, headers={"Cache-Control": "public, max-age=60"})

    async def admin_site_preview(self, request):
        _, denied = await self.admin_gate(request, False)
        if denied:
            return denied
        tid = request.match_info["tid"]
        row = await self.db.get_site_trend(int(tid)) if tid.isascii() and tid.isdigit() and len(tid) <= 9 else None
        storage = self.site_storage()
        path = storage.path(row["media_key"]) if row and storage else None
        if not path or not os.path.isfile(path):
            return web.Response(status=404)
        return web.FileResponse(path, headers={"Cache-Control": "private, no-store", "Content-Type": row["media_mime"],
                                               "X-Content-Type-Options": "nosniff"})

    async def public_site_trend_media(self, request):
        try:
            row = await self.db.get_site_trend(int(request.match_info["tid"]))
        except (ValueError, OverflowError):
            row = None
        part = request.query.get("part")
        if part == "drive" and row and row["model"] == "faceswap_multi":
            return web.Response(status=404)
        key, mime = (row.get(part + "_key"), row.get(part + "_mime")) if row and part in ("before", "drive", "audio") else (row["media_key"], row["media_mime"]) if row else (None, None)
        storage = self.site_storage()
        path = storage.path(key) if storage and row and row["enabled"] and key else None
        if not path or not os.path.isfile(path):
            return reply(404, {"ok": False, "error": "Не найдено."})
        if part == "poster":
            if not (mime or "").startswith("video/"):
                return web.Response(status=404)
            return await self._trend_poster(path)
        return web.FileResponse(path, headers={"Cache-Control": "public, max-age=300", "X-Content-Type-Options": "nosniff", "Content-Type": mime,
                                               "Content-Disposition": "inline", "Referrer-Policy": "no-referrer"})

    async def admin_site_trends(self, request):
        uid, denied = await self.admin_gate(request, False)
        if denied:
            return denied
        placement, scope = request.query.get("placement"), request.query.get("scope", "all")
        rows = await self.db.list_site_trends(None)
        if placement in ("hero", "trend"):
            rows = [r for r in rows if self.in_place(r, placement)]
        if scope == "mine":
            rows = [r for r in rows if r.get("created_by") == uid]
        items = [self.site_item(r, True, uid) for r in rows]
        import face_templates as ft
        keys = [ft.setting(r) for r in rows if r["model"] == ft.MULTI]
        if keys:
            settings = await self.db.get_settings(*keys)
            for item, row in zip(items, rows):
                if row["model"] == ft.MULTI:
                    item["roles_ready"] = bool(ft.binding(row, settings))
        return reply(200, {"ok": True, "items": items,
                           "models": [{"key": m.key, "name": m.title, "kind": m.kind, "max_prompt": mc.prompt_cap(m)} for m in mc.CATALOG if not m.hidden and m.kind in ("image", "video", "music")]})

    async def read_site_form(self, request):
        """({field: text}, {media|before: bytes}) of a multipart body; every size is enforced while streaming."""
        fields, files = {}, {}
        reader = await request.multipart()
        while True:
            part = await reader.next()
            if part is None:
                break
            limit = self.SITE_VIDEO_MAX if part.name in ("media", "before", "drive", "audio") else self.SITE_TEXT_MAX
            buf = bytearray()
            while True:
                chunk = await part.read_chunk(65536)
                if not chunk:
                    break
                buf.extend(chunk)
                if len(buf) > limit:
                    raise ValueError("size")
            if part.name in ("media", "before", "drive", "audio"):
                if buf:
                    files[part.name] = bytes(buf)
            elif part.name in (*self.SITE_LIMITS, "preview_from_drive", "placement", "kind", "sort_order", "enabled", "official", "in_trends", "in_hero"):
                fields[part.name] = bytes(buf).decode("utf-8", "replace").strip()
        return fields, files

    def clean_site(self, fields, files, row):
        """-> (changes, error). `row` = the existing card (None on create). Server decides every value; the client only suggests."""
        data = {}
        for name, limit in self.SITE_LIMITS.items():
            if name in fields:
                value = " ".join(fields[name].split()) if name != "prompt" else fields[name].replace("\r", "").strip()
                if len(value) > limit:
                    return None, f"Слишком длинное поле «{name}» (до {limit})."
                data[name] = value
        if row is None:
            data["placement"] = fields.get("placement") or ("trend" if "in_trends" in fields or "in_hero" in fields else None)
            if data["placement"] not in ("hero", "trend"):
                return None, "Выберите блок: hero или trend."
            if "in_trends" not in fields and "in_hero" not in fields:  # the old single-placement form
                data["in_hero"], data["in_trends"] = data["placement"] == "hero", data["placement"] == "trend"
        place = row["placement"] if row else data["placement"]
        if ("title" in data or "prompt" in data) and ti.prompt_title(
                data.get("title", (row or {}).get("title")), data.get("prompt", (row or {}).get("prompt"))):
            return None, "Укажите название вместо начала промпта."
        if "title" in data and not 2 <= len(data["title"]) or row is None and not data.get("title"):
            return None, "Укажите название (2–80 символов)."
        if data.get("model") and data["model"] != "faceswap_multi" and data["model"] not in mc.ALL:
            return None, "Неизвестная модель каталога."
        for name in ("enabled", "official", "in_trends", "in_hero"):
            if name in fields:
                data[name] = fields[name].lower() in ("1", "true", "on", "yes")
        if "sort_order" in fields:
            try:
                data["sort_order"] = max(-9999, min(9999, int(fields["sort_order"])))
            except ValueError:
                return None, "Порядок — целое число."
        kind = fields.get("kind", row["kind"] if row else None)
        if kind not in ("image", "video", "before_after"):
            return None, "Тип карточки: фото, видео или «До / После»."
        data["kind"] = kind
        for name, mime_col, key_col in (("media", "media_mime", "media_key"), ("before", "before_mime", "before_key")):
            if name in files:
                mime = self.sniff_media(files[name])
                size_ok = mime and len(files[name]) <= (self.SITE_VIDEO_MAX if mime == "video/mp4" else self.SITE_IMAGE_MAX)
                if not size_ok or (name == "before" and mime == "video/mp4"):
                    return None, "Нужен файл JPG, PNG, WEBP (до 8 МБ) или MP4 (до 20 МБ)."
                data[mime_col] = mime
        mime = data.get("media_mime", row["media_mime"] if row else None)
        has_before = "before" in files or bool(row and row["before_key"])
        if mime is None:
            return None, "Загрузите фото или видео."
        if kind == "video" and mime != "video/mp4" or kind != "video" and mime == "video/mp4":
            return None, "Тип карточки не совпадает с загруженным файлом."
        if kind == "before_after" and not has_before:
            return None, "Для «До / После» загрузите оба фото."
        error = self.clean_drive(data, files, row) or self.clean_audio(data, files, row)
        return (None, error) if error else (data, None)

    @staticmethod
    def sniff_audio(raw):
        """MIME of an MP3 / M4A / WAV file by its signature (never by the client's name or type), else None."""
        head = bytes(raw[:12])
        if head[:3] == b"ID3" or (len(head) > 1 and head[0] == 0xFF and head[1] & 0xE0 == 0xE0):
            return "audio/mpeg"
        if head[:4] == b"RIFF" and head[8:12] == b"WAVE":
            return "audio/wav"
        if head[4:8] == b"ftyp" and bytes(raw[8:12]) in (b"M4A ", b"M4B ", b"mp42", b"isom"):
            return "audio/mp4"
        return None

    def clean_audio(self, data, files, row):
        """The optional audio track of a card: sets audio_mime in `data` for a new file. -> an error or None. `audio_clear=1` is not supported: replace or delete the card."""
        if "audio" not in files:
            if row and row.get("audio_key") and data["kind"] != "video":
                data["audio_key"] = data["audio_mime"] = None   # a card that stops being a video drops its track
            return None
        mime = self.sniff_audio(files["audio"])
        if not mime or len(files["audio"]) > self.SITE_AUDIO_MAX:
            return "Аудиодорожка: MP3, M4A или WAV до 10 МБ."
        if data["kind"] != "video":
            return "Аудиодорожка доступна только для карточки с типом «Видео»."
        data["audio_mime"] = mime
        return None

    def clean_drive(self, data, files, row):
        """The motion clip of a Motion Control card (MP4, 3-30 s, read from the file itself). Sets drive_* in `data`; -> an error or None.
        A card switched to another model drops its clip, as a card that stops being a pair drops its «До» photo."""
        had = bool(row and row.get("drive_key"))
        model = data.get("model", row["model"] if row else "")
        if model == "faceswap_multi":
            if "drive" not in files and not had:
                return "Добавьте исходное видео для замены двух лиц."
            if "audio" in files or row and row.get("audio_key"):
                return "Для замены двух лиц используйте видео со встроенным звуком."
            if not data.get("prompt", row["prompt"] if row else ""):
                data["prompt"] = "Загрузите по одному фото для каждой роли."
            if "drive" in files or row["model"] != model:
                data["enabled"] = False
        elif row and row["model"] == "faceswap_multi" and had and "drive" not in files:
            return "Для смены модели загрузите новый исходник."
        if "drive" not in files and not had:
            return None
        spec = mc.ALL.get("faceswap_video" if model == "faceswap_multi" else model)
        if spec is None or spec.model not in mc.DRIVE_MODELS:
            if "drive" in files:
                return "Видео движения доступно только для моделей Motion Control и «Замена лица (Видео)»."
            data["drive_key"] = data["drive_mime"] = None
            return None
        if data["kind"] != "video":
            return "С видео движения тип карточки — «Видео» (результат на питомце)."
        if not data.get("prompt", row["prompt"] if row else ""):
            return "Для тренда с видео движения нужен промпт."
        if "drive" in files:
            try:
                mini_app.check_reference_media("ref_video", files["drive"], *(mc.FACESWAP_SECONDS if spec.model == mc.FACESWAP_VIDEO_MODEL else mc.MOTION_SECONDS))
            except mini_app.FormError as exc:
                return str(exc)
            data["drive_mime"] = "video/mp4"
        return None

    async def admin_site_save(self, request):
        """POST (create) / PUT (update) of one card: multipart fields + optional files `media` (the photo / video / «После») and `before`."""
        uid, denied = await self.admin_gate(request, True)
        if denied:
            return denied
        storage = self.site_storage()
        if storage is None:
            return reply(503, {"ok": False, "error": "Хранилище не настроено."})
        creating = request.method == "POST"
        row = None
        if not creating:
            try:
                row = await self.db.get_site_trend(int(request.match_info["tid"]))
            except (ValueError, OverflowError):
                row = None
            if row is None:
                return reply(404, {"ok": False, "error": "Не найдено."})
        if not request.content_type.startswith("multipart/"):
            return reply(400, {"ok": False, "error": "Некорректный запрос."})
        try:
            fields, files = await self.read_site_form(request)
        except ValueError:
            return reply(413, {"ok": False, "error": "Файл слишком большой."})
        if fields.get("preview_from_drive") == "1":
            if row or fields.get("model") != "faceswap_multi" or "media" in files or "drive" not in files:
                return reply(400, {"ok": False, "error": "Загрузите исходный MP4 для новой карточки с двумя лицами."})
            # Independent storage keys so replacing either file never deletes the other.
            files["media"] = files["drive"]
        data, error = self.clean_site(fields, files, row)
        if error:
            return reply(400, {"ok": False, "error": error})
        if row and data.get("model", row["model"]) == "faceswap_multi" and data.get("enabled"):
            from face_templates import configured
            if not await configured(self.db, row):
                return reply(409, {"ok": False, "error": "Сначала распознайте лица и назначьте роли."})
        new_keys = []
        if row is not None and row.get("ref_id"):
            data["manual_edit"] = True  # a later re-import asks before overwriting this hand-made change
        if "media" in files:
            data["media_sha"] = hashlib.sha256(files["media"]).hexdigest()
        try:
            for name in ("media", "before", "drive", "audio"):
                key_col = name + "_key"
                if name in files:
                    data[key_col] = storage.save(files[name], data[name + "_mime"])
                    new_keys.append(data[key_col])
            if row is not None and data["kind"] != "before_after" and row["before_key"]:
                data["before_key"], data["before_mime"] = None, None  # the pair is no longer a pair
            if creating:
                data.setdefault("badge", ""), data.setdefault("category", ""), data.setdefault("description", ""), data.setdefault("prompt", "")
                data.setdefault("model", "")
                data.setdefault("official", False), data.setdefault("enabled", True), data.setdefault("sort_order", 0)
                data.setdefault("before_key", None), data.setdefault("before_mime", None)
                saved = await self.db.create_site_trend(uid, data)
            else:
                saved = await self.db.update_site_trend(uid, row["id"], data)
        except Exception:
            for key in new_keys:
                storage.delete(key)
            log.exception("site trend was not saved")
            return reply(500, {"ok": False, "error": "Не удалось сохранить карточку."})
        if row is not None:  # replaced files are no longer referenced (unless another card still uses the same file)
            await self.release_media(storage, [row[c] for c in ("media_key", "before_key", "drive_key", "audio_key") if row.get(c) and saved and saved.get(c) != row[c]])
        return reply(200 if row else 201, {"ok": True, "item": self.site_item(saved, True, uid)})

    async def admin_site_delete(self, request):
        uid, denied = await self.admin_gate(request, True)
        if denied:
            return denied
        try:
            row = await self.db.delete_site_trend(uid, int(request.match_info["tid"]))
        except (ValueError, OverflowError):
            row = None
        if row is None:
            return reply(404, {"ok": False, "error": "Не найдено."})
        await self.release_media(self.site_storage(), [row["media_key"], row.get("before_key"), row.get("drive_key"), row.get("audio_key")])
        return reply(200, {"ok": True})

    async def release_media(self, storage, keys):
        """Delete stored files that no card references any more; a file shared by another card stays."""
        keys = [k for k in keys if k]
        if not keys or storage is None:
            return
        try:
            used = {k for r in await self.db.list_site_trends(None) for k in (r.get("media_key"), r.get("before_key"), r.get("drive_key"), r.get("audio_key")) if k}
        except Exception:
            log.warning("media usage could not be checked; files are kept", exc_info=True)
            return
        for key in keys:
            if key not in used:
                storage.delete(key)

    # ----------------------------------------------------------------- bulk import (ZIP / JSON) with a dry-run preview
    @staticmethod
    def parse_package(data):
        pkg = ti.Package(data)
        try:
            return ti.parse_items(pkg)
        finally:
            pkg.close()

    async def read_import_form(self, request):
        fields, blob = {}, None
        reader = await request.multipart()
        while True:
            part = await reader.next()
            if part is None:
                break
            limit = ti.MAX_PACKAGE if part.name == "file" else 64
            buf = bytearray()
            while True:
                chunk = await part.read_chunk(65536)
                if not chunk:
                    break
                buf.extend(chunk)
                if len(buf) > limit:
                    raise ValueError("size")
            if part.name == "file":
                blob = bytes(buf)
            elif part.name in ("mode", "overwrite"):
                fields[part.name] = bytes(buf).decode("utf-8", "replace").strip().lower()
        return fields, blob

    def import_report(self, steps, errors):
        counts = {"create": 0, "update": 0, "adopt": 0, "skip": 0, "conflict": 0, "error": len(errors), "disabled": 0}
        rows = []
        for st in steps:
            item = st["item"]
            counts[st["action"]] = counts.get(st["action"], 0) + 1
            counts["error"] += st["action"] == "error"
            counts["disabled"] += not item["enabled"] and st["action"] in ("create", "update", "adopt")
            spec = mc.ALL.get(item["model"])
            rows.append({"ref": item["ref_id"], "title": item["title"], "action": st["action"], "reason": st["reason"], "kind": item["kind"],
                         "model": item["model"], "model_name": spec.title if spec else "", "enabled": item["enabled"], "disabled_reason": item["disabled_reason"]})
        rows += [{"ref": e["ref"], "title": e["title"], "action": "error", "reason": e["error"], "kind": "", "model": "", "model_name": "", "enabled": False, "disabled_reason": ""} for e in errors]
        return {"counts": counts, "items": rows}

    async def admin_site_import(self, request):
        """multipart: file (.zip with launch_catalog.json + media, or a bare .json), mode=dry|commit, overwrite=0|1.
        dry: the full report, nothing is written. commit: refused while the package has errors; otherwise ALL cards are written in one transaction."""
        uid, denied = await self.admin_gate(request, True)
        if denied:
            return denied
        storage = self.site_storage()
        if storage is None:
            return reply(503, {"ok": False, "error": "Хранилище не настроено."})
        if not request.content_type.startswith("multipart/"):
            return reply(400, {"ok": False, "error": "Некорректный запрос."})
        try:
            fields, blob = await self.read_import_form(request)
        except ValueError:
            return reply(413, {"ok": False, "error": "Файл слишком большой (до 40 МБ)."})
        commit, overwrite = fields.get("mode") == "commit", fields.get("overwrite") in ("1", "true", "on", "yes")
        try:
            items, errors = await asyncio.to_thread(self.parse_package, blob or b"")
        except ti.ImportError_ as exc:
            return reply(400, {"ok": False, "error": str(exc)})
        except Exception:
            log.exception("trend package could not be read")
            return reply(400, {"ok": False, "error": "Не удалось прочитать пакет."})
        rows = await self.db.list_site_trends(None)
        steps = ti.plan(items, rows, overwrite)
        report = self.import_report(steps, errors)
        if not commit:
            return reply(200, {"ok": True, "dry_run": True, **report})
        if report["counts"]["error"]:
            return reply(409, {"ok": False, "error": "В пакете есть ошибки — исправьте их и повторите. Ничего не записано.", **report})
        new_keys, ops, old_keys = [], [], []
        try:
            for st in steps:
                if st["action"] in ("skip", "conflict"):
                    continue
                item, row = st["item"], st["row"]
                if st["action"] == "adopt":
                    ops.append(("update", row["id"], {"ref_id": item["ref_id"], "source_hash": item["source_hash"], "demo_prompt": item["demo_prompt"],
                                                       "reference_count": item["reference_count"], "media_sha": row.get("media_sha") or item["media_sha"]}))
                    continue
                data = {k: item[k] for k in ("title", "category", "description", "badge", "prompt", "demo_prompt", "model", "reference_count",
                                             "kind", "disabled_reason", "ref_id", "source_hash", "media_sha")}
                data.update(enabled=item["enabled"], manual_edit=False)
                same = row is not None and row.get("media_sha") == item["media_sha"] and row.get("media_key")
                if item["media"] is not None and not same:
                    data["media_key"] = storage.save(item["media"], item["media_mime"])
                    data["media_mime"] = item["media_mime"]
                    new_keys.append(data["media_key"])
                if item["kind"] == "before_after" and item["before"] is not None and not (same and row.get("before_key")):
                    data["before_key"] = storage.save(item["before"], item["before_mime"])
                    data["before_mime"] = item["before_mime"]
                    new_keys.append(data["before_key"])
                if item["kind"] != "before_after":
                    data["before_key"], data["before_mime"] = None, None
                if st["action"] == "create":
                    data.update(placement="trend", official=False, in_trends=True, in_hero=True, sort_order=item["sort_order"])
                    data.setdefault("before_key", None), data.setdefault("before_mime", None)
                    ops.append(("create", None, data))
                else:
                    old_keys += [row[c] for c in ("media_key", "before_key") if row.get(c) and data.get(c, row[c]) != row[c]]
                    ops.append(("update", row["id"], data))
            saved = await self.db.apply_site_import(uid, ops) if ops else []
        except Exception:
            for key in new_keys:
                storage.delete(key)
            log.exception("trend import was not saved")
            return reply(500, {"ok": False, "error": "Не удалось записать карточки. Ничего не изменено."})
        await self.release_media(storage, old_keys)
        return reply(200, {"ok": True, "dry_run": False, "saved": len(saved), **report})

    # ----------------------------------------------------------------- user submissions («Предложить свою идею») moderation
    async def admin_submissions(self, request):
        uid, denied = await self.admin_gate(request, False)
        if denied:
            return denied
        rows = [r for r in await self.db.list_pending_trends(50) if work_kind(r)]
        return reply(200, {"ok": True, "items": [{"id": str(r["id"]), "kind": work_kind(r), "model": model_title(r["model_slot"]),
                                                    "prompt": r["prompt"][:600], "created_at": r["created_at"].isoformat(),
                                                    "media_url": f"/api/web/admin/trend-submissions/{r['id']}/media",
                                                    "inputs": [f"/api/web/admin/trend-submissions/{r['id']}/media?part=input&i={n}" for n in range(len(Database_input_refs(r["result"])))],
                                                    "style_ref_url": f"/api/web/admin/trend-submissions/{r['id']}/media?part=style" if self.style_ref_file(r)[0] else "",
                                                    "style_ref": self._style_index(r)} for r in rows if self.work_file(r)[0]]})

    @staticmethod
    def _style_index(row):
        refs = Database_input_refs(row.get("result"))
        return next((n for n, r in enumerate(refs) if r.get("key") == row.get("style_ref_key")), None) if row.get("style_ref_key") else None

    async def admin_submission_style(self, request):
        """Admin confirms / switches / clears the public «Референс стиля» of a pending or published user trend."""
        uid, denied = await self.admin_gate(request, True)
        if denied:
            return denied
        try:
            value = (await request.json()).get("style_ref")
        except Exception:
            value = False
        outcome = await self.db.set_style_ref(request.match_info["gid"], value)
        if outcome != "ok":
            return reply(404 if outcome == "missing" else 400, {"ok": False, "error": "Не найдено." if outcome == "missing" else "Некорректный выбор."})
        await self.db.audit(uid, "trend_style_ref", request.match_info["gid"], {"style_ref": value})
        return reply(200, {"ok": True})

    async def admin_submission_media(self, request):
        uid, denied = await self.admin_gate(request, False)
        if denied:
            return denied
        row = await self.db.get_pending_trend(request.match_info["gid"]) or {}
        part = request.query.get("part")
        if part in ("input", "style"):
            try:
                path, mime = self.input_ref_file(row, int(request.query.get("i", "0"))) if part == "input" else self.style_ref_file(row)
            except ValueError:
                path = None
            return web.FileResponse(path, headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff", "Content-Type": mime,
                                                   "Content-Disposition": "inline", "Referrer-Policy": "no-referrer"}) if path else reply(404, {"ok": False, "error": "Не найдено."})
        return self.media_response(row, "private, no-store")

    async def admin_submission_decide(self, request):
        uid, denied = await self.admin_gate(request, True)
        if denied:
            return denied
        try:
            decision = (await request.json()).get("decision")
        except Exception:
            decision = None
        if decision not in ("approve", "reject"):
            return reply(400, {"ok": False, "error": "Некорректный запрос."})
        outcome = await self.db.moderate_trend(request.match_info["gid"], decision == "approve")
        if outcome == "missing":
            return reply(404, {"ok": False, "error": "Работа не найдена."})
        if outcome == "done":
            return reply(409, {"ok": False, "error": "Решение уже принято."})
        await self.db.audit(uid, "trend_submission_" + decision, request.match_info["gid"], {})
        return reply(200, {"ok": True, "status": "approved" if decision == "approve" else "rejected"})

    async def site_trend_use(self, request):
        """The signed-in user took a published card as a base: +1 to its «⭐» counter (once per user and card)."""
        uid, token = await self.session(request)
        if uid is None:
            return reply(401, {"ok": False, "error": "Войдите."})
        if not self.writes_ok(request, token):
            return reply(403, {"ok": False, "error": "Запрос отклонён."})
        tid = request.match_info["tid"]
        if not tid.isdigit() or len(tid) > 18:
            return reply(404, {"ok": False, "error": "Не найдено."})
        return reply(200, {"ok": True, "counted": await self.db.use_site_trend(uid, tid)})

    async def site_trend_like(self, request):
        """Toggle the signed-in user's like on a published card (guests keep their likes in localStorage only)."""
        uid, token = await self.session(request)
        if uid is None:
            return reply(401, {"ok": False, "error": "Войдите."})
        if not self.writes_ok(request, token):
            return reply(403, {"ok": False, "error": "Запрос отклонён."})
        tid = request.match_info["tid"]
        if not tid.isdigit() or len(tid) > 18:
            return reply(404, {"ok": False, "error": "Не найдено."})
        result = await self.db.toggle_site_trend_like(uid, tid)
        if result is None:
            return reply(404, {"ok": False, "error": "Не найдено."})
        return reply(200, {"ok": True, "liked": result[0], "likes_count": result[1]})

    async def trend_export(self, request):
        """GET ?template= -> price and state; POST {template} -> buy the watermark-free pass (TREND_EXPORT_CREDITS, only after a real deposit).
        The video itself is rendered in the browser, so this gates the normal UI flow, not the pixels."""
        uid, token = await self.session(request)
        if uid is None:
            return reply(401, {"ok": False, "error": "Войдите."})
        buying = request.method == "POST"
        if buying and not self.writes_ok(request, token):
            return reply(403, {"ok": False, "error": "Запрос отклонён."})
        template = request.query.get("template")
        if buying:
            try:
                body = await request.json()
                template = body.get("template")
            except Exception:
                template = None
        if template not in mini_app.trend_templates():
            return reply(404, {"ok": False, "error": "Не найдено."})
        price, label = mini_app.trend_export_credits(), f"Экспорт тренда «{template}»"
        unlocked = price > 0 and await self.db.has_trend_pass(uid, label)
        if not buying:
            return reply(200, {"ok": True, "price": price, "unlocked": unlocked, "eligible": unlocked or await self.db.has_net_deposit(uid)})
        if price <= 0:
            return reply(409, {"ok": False, "error": "Экспорт без водяного знака сейчас недоступен."})
        if unlocked:
            return reply(200, {"ok": True, "unlocked": True, "charged": 0})
        if not await self.db.has_net_deposit(uid):
            return reply(402, {"ok": False, "code": "deposit_required", "error": "Экспорт без водяного знака открывается после первого пополнения."})
        state = await self.db.buy_trend_pass(uid, price, label)
        if state == "funds":
            return reply(402, {"ok": False, "code": "funds", "error": f"Недостаточно монеток на основном балансе: нужно {price}."})
        return reply(200, {"ok": True, "unlocked": True, "charged": price if state == "charged" else 0})

    async def likes_toggle(self, request):
        """POST /api/likes/toggle {entity_type: site_trend|user_trend, entity_id} -> {liked, likes_count}; guests get 401 (no local-only likes)."""
        uid, token = await self.session(request)
        if uid is None:
            return reply(401, {"ok": False, "error": "Войдите."})
        if not self.writes_ok(request, token):
            return reply(403, {"ok": False, "error": "Запрос отклонён."})
        try:
            body = await request.json()
        except Exception:
            body = None
        body = body if isinstance(body, dict) else {}
        kind, eid = body.get("entity_type"), str(body.get("entity_id") or "")
        if kind == "site_trend" and eid.isdigit() and len(eid) <= 18:
            result = await self.db.toggle_site_trend_like(uid, eid)
        elif kind == "user_trend" and len(eid) <= 40:
            result = await self.db.toggle_entity_like(uid, kind, eid)
        else:
            result = None
        if result is None:
            return reply(404, {"ok": False, "error": "Не найдено."})
        return reply(200, {"ok": True, "liked": result[0], "likes_count": result[1]})

    async def admin_error_reports(self, request):
        uid, denied = await self.admin_gate(request, False)
        if denied:
            return denied
        rows, total = await self.db.list_error_reports()
        return reply(200, {"ok": True, "unresolved": total, "items": [
            {"id": int(r["id"]), "user_id": int(r["user_id"]), "account": r.get("username") or f"аккаунт {r['user_id']}", "job_id": str(r["job_id"]),
             "model": model_title(r["model_slot"]), "error": r["raw_error"], "prompt": r["prompt"], "created_at": r["created_at"].isoformat()} for r in rows]})

    async def admin_error_report_resolve(self, request):
        uid, denied = await self.admin_gate(request, True)
        if denied:
            return denied
        rid = request.match_info["rid"]
        if not rid.isdigit() or len(rid) > 18 or not await self.db.resolve_error_report(uid, rid):
            return reply(404, {"ok": False, "error": "Жалоба не найдена или уже разобрана."})
        await self.db.audit(uid, "error_report_resolved", rid, {})
        return reply(200, {"ok": True})

    async def admin_review_list(self, request):
        uid, denied = await self.admin_gate(request, False)
        if denied:
            return denied
        rows = await self.db.admin_review_jobs()
        return reply(200, {"ok": True, "items": [
            {"id": str(r["id"]), "model": model_title(r["model_slot"]), "action": r["action"], "prompt": r["prompt"], "credits": int(r["credits"] or 0),
             "created_at": r["created_at"].isoformat()} for r in rows]})

    async def admin_review_refund(self, request):
        """One-click «Вернуть монетки» for a needs_review job: the existing journaled resolve_reconciliation('refund'); settles at most once."""
        uid, denied = await self.admin_gate(request, True)
        if denied:
            return denied
        try:
            job_id = str(uuid.UUID(request.match_info["jid"]))
        except ValueError:
            return reply(404, {"ok": False, "error": "Не найдено."})
        job = await self.db.job_by_id(job_id)
        if job is None or job["status"] != "reconciliation" or not (job.get("error") or "").startswith("needs_review"):
            return reply(409, {"ok": False, "error": "Задача уже не на проверке."})
        outcome = await self.db.resolve_reconciliation(uid, job_id, "refund", "needs_review: возврат из админки")
        if outcome != "refunded":
            return reply(409, {"ok": False, "error": "Не удалось вернуть монетки: задача уже обработана."})
        return reply(200, {"ok": True})

    async def share_create(self, request):
        uid, token = await self.session(request)
        if uid is None:
            return reply(401, {"ok": False, "error": "Войдите, чтобы поделиться работой."})
        if not self.writes_ok(request, token):
            return reply(403, {"ok": False, "error": "Запрос отклонён."})
        gid = request.match_info["gid"]
        row = await self.db.get_generation(uid, gid)
        if not row or row["status"] != "succeeded" or work_kind(row) is None:
            return reply(404, {"ok": False, "error": "Поделиться можно готовым фото, видео или музыкой."})
        ref = await self.ref_code(uid)
        value = await self.db.ensure_private_share(uid, gid, ref)
        if value is None:
            return reply(404, {"ok": False, "error": "Не найдено."})
        url = f"{self.public_base()}/s/{value}" + (f"?ref={ref}" if ref else "")
        return reply(200, {"ok": True, "url": url, "model": model_title(row["model_slot"])})

    SHARE_404_LIMIT, SHARE_404_WINDOW = 20, 600

    def share_blocked(self, request, miss=False):
        """Per-visitor limit of unknown /s/* codes: True once a visitor has had too many misses in the window; `miss` records one."""
        import time
        ip = wa.ip_hash(client_ip(request), self.config.session_secret or "share")
        hits = self.__dict__.setdefault("_share_miss", {})
        now = time.monotonic()
        bucket = hits.setdefault(ip, [])
        bucket[:] = [t for t in bucket if now - t < self.SHARE_404_WINDOW]
        if miss:
            bucket.append(now)
            if len(hits) > 5000:
                hits.clear()
        return len(bucket) >= self.SHARE_404_LIMIT

    def share_missing(self, request):
        blocked = self.share_blocked(request)
        if not blocked:
            self.share_blocked(request, miss=True)
        return web.Response(status=429 if blocked else 404, text="Слишком много запросов." if blocked else "Ссылка не найдена или работа удалена.",
                            content_type="text/plain", charset="utf-8", headers={**NO_STORE, "X-Robots-Tag": "noindex"})

    async def share_page(self, request):
        if self.share_blocked(request):
            return self.share_missing(request)
        row = await self.db.get_shared(request.match_info["token"])
        kind = work_kind(row) if row else None
        if not row or kind is None or not self.work_file(row)[0]:
            return self.share_missing(request)
        tok = request.match_info["token"]
        ref = request.query.get("ref", "")
        ref = ref if re.fullmatch(r"[0-9]{1,19}", ref) else (row.get("shared_by_ref_code") or "")
        base = self.public_base()
        url, media_url = f"{base}/s/{tok}", f"{base}/s/{tok}/media"
        e = htmllib.escape
        model = model_title(row["model_slot"])
        title = f"Работа в GPT Studio · {model}"
        desc = " ".join(row["prompt"].split())[:180]
        mime = row["result"]["files"][0].get("mime", "")
        logo = f'<meta property="og:image" content="{e(base)}/social-preview-v3.jpg">'
        lyrics, name = "", ""
        if kind == "image":
            og, card, media = f'<meta property="og:image" content="{e(media_url)}">', "summary_large_image", f'<img src="/s/{e(tok)}/media" alt="Работа">'
        elif kind == "video":
            og = logo + f'<meta property="og:video" content="{e(media_url)}"><meta property="og:video:type" content="{e(mime)}">'
            card, media = "summary_large_image", f'<video src="/s/{e(tok)}/media" controls playsinline preload="metadata"></video>'
        else:
            tracks = _public_tracks(row["result"])
            lyrics, name = (tracks[0].get("lyrics", ""), tracks[0].get("title", "")) if tracks else ("", "")
            has_cover = cover_index(row) is not None
            cover_url = f"{base}/s/{tok}/cover"
            og = (f'<meta property="og:image" content="{e(cover_url)}">' if has_cover else logo) + \
                f'<meta property="og:audio" content="{e(media_url)}"><meta property="og:audio:type" content="{e(mime)}">'
            card = "summary_large_image" if has_cover else "summary"
            media = (f'<img src="/s/{e(tok)}/cover" alt="Обложка">' if has_cover else "") + f'<audio src="/s/{e(tok)}/media" controls preload="none"></audio>'
        if name:
            title = f"{name} · {model}"
        lyr = f'<div class="lbl">Текст</div><div class="prompt lyr">{e(lyrics)}</div>' if lyrics else ""
        data = json.dumps({"ref": ref, "mode": kind, "model": row["model_slot"] if row["model_slot"] in mc.ALL else "",
                           "prompt": row["prompt"][:1500], "section": {"image": "images", "video": "video", "music": "music"}[kind]},
                          ensure_ascii=False).replace("<", "\\u003c")
        body = SHARE_PAGE.format(title=e(title), desc=e(desc), url=e(url), og_media=og, card=card, media=media, model=e(model),
                                 prompt=e(row["prompt"][:1500]), lyrics=lyr, data=data)
        return web.Response(text=body, content_type="text/html", charset="utf-8",
                            headers={"Cache-Control": "private, max-age=60", "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer",
                                     "X-Robots-Tag": "noindex, nofollow", **SHARE_CSP})

    async def share_media(self, request):
        if self.share_blocked(request):
            return self.share_missing(request)
        row = await self.db.get_shared(request.match_info["token"])
        return await self.media_response_marked(row, "public, max-age=300") if row else self.share_missing(request)

    async def share_cover(self, request):
        """GET /s/{token}/cover: the cover of a shared music work. Scoped to the share token; no cover or an unknown token -> 404."""
        if self.share_blocked(request):
            return self.share_missing(request)
        row = await self.db.get_shared(request.match_info["token"])
        if not row or work_kind(row) != "music" or cover_index(row) is None:
            return self.share_missing(request)
        return await self.cover_response(row, "public, max-age=300")

    async def download(self, request):
        uid, _ = await self.session(request)
        if uid is None:
            return reply(401, {"ok": False, "error": "Войдите, чтобы скачать результат."})
        try:
            index = int(request.query.get("i", "0"))
        except ValueError:
            return reply(404, {"ok": False, "error": "Не найдено."})
        preview = request.query.get("preview") == "1"
        return await self.account_file(uid, request.match_info["gid"], index, preview=preview, trash=preview and request.query.get("trash") == "1")

    async def account_file(self, uid, gid, index, *, preview, trash=False):
        """Shared by authenticated web and Telegram library reads, including trial watermarking.
        trash (preview only) lets the owner see a trashed work before restoring it."""
        row = await (self.db.get_generation(uid, gid, trash=True) if trash else self.db.get_generation(uid, gid))
        files = ((row or {}).get("result") or {}).get("files") or []
        entry = files[index] if row and row["status"] == "succeeded" and 0 <= index < len(files) else None
        path = wa.safe_result_path(self.config.storage_path, entry.get("key")) if entry and self.config.storage_path else None
        if not path or not os.path.isfile(path):
            return reply(404, {"ok": False, "error": "Не найдено."})
        mime = entry.get("mime") if entry.get("mime") in ("image/png", "image/jpeg", "image/webp", "video/mp4", "audio/mpeg", "audio/wav") else "application/octet-stream"
        disposition = "inline" if preview and mime != "application/octet-stream" else "attachment"
        kind = {"image": "image", "video": "video", "music": "music"}.get(MEDIA_MIMES.get(mime), "file")
        if getattr(mc.ALL.get(row["model_slot"]), "kind", None) == "voice":
            kind = "voice"
        name = f"gptstudio_{kind}_{str(row['id'])[:8]}" + (f"-{index + 1}" if index else "") + os.path.splitext(path)[1]
        if mime in ("image/png", "image/jpeg", "image/webp") and str(row["id"]) == str(await self.watermark_job_id(uid) or ""):
            done = await self.marked(path, mime)  # free trial, never paid: every delivery (preview and download) is the watermarked copy
            if done is None:
                return reply(404, {"ok": False, "error": "Не найдено."})
            return web.Response(body=done[0], headers={**NO_STORE, "Content-Type": done[1], "Content-Disposition": f'{disposition}; filename="{name}"'})
        return web.FileResponse(path, headers={**NO_STORE, "Content-Type": mime,
                                               "Content-Disposition": f'{disposition}; filename="{name}"'})

    async def reel_quote(self, request):
        """POST /api/web/reel/quote {action, ...} -> {credits}. Display only: the price is computed again when the job is reserved."""
        from mini_app import FormError
        uid, token = await self.session(request)
        if uid is None:
            return reply(401, {"ok": False, "error": "Войдите."})
        if not self.writes_ok(request, token) or (request.content_length or 0) > 16384:
            return reply(403, {"ok": False, "error": "Запрос отклонён."})
        if self.jobs is None:
            return reply(503, {"ok": False, "error": "Генерация в браузере пока не включена."})
        try:
            body = await request.json()
            if not isinstance(body, dict) or body.get("action") not in (*reel.ACTIONS, reel.ESTIMATE, reel.FRAME) or not all(isinstance(v, str) for v in body.values()):
                raise ValueError("schema")
            if body["action"] == reel.FRAME:
                return reply(*await reel.quote_frame(self.jobs, uid, reel.validate_frame(body, FormError)))
            if body["action"] == reel.ESTIMATE:
                return reply(*await reel.estimate(self.jobs, uid, reel.validate_estimate({**body, "request_id": "quote"}, FormError)))
            fields = {**({"prompt": "quote"} if body["action"] == reel.DRAFT else {}), **body, "request_id": "quote"}
            form = reel.validate_form(fields, FormError)
        except FormError as error:
            return reply(400, {"ok": False, "error": str(error)})
        except (ValueError, TypeError, UnicodeError):
            return reply(400, {"ok": False, "error": "Некорректный запрос стоимости."})
        return reply(*await reel.preview(self.jobs, uid, form))

    async def reel_presets(self, request):
        """GET /api/web/reel/presets -> the one-tap stories with their live stage-1 price (`credits` is null for a guest)."""
        uid, _ = await self.session(request)
        if self.jobs is None:
            uid = None
        return reply(200, {"ok": True, "presets": await reel.preset_quotes(self.jobs, uid), "models": reel.video_choices()})

    # ----------------------------------------------------------------- «Голос»: exact price of a voice-over by its length
    VOICE_QUOTE_MAX = 6  # characters of the `chars` query value

    async def voice_quote(self, request):
        """GET /api/voice/quote?model=voice_tts&chars=120 -> the price in credits for exactly that many characters. Display only:
        the real price is computed again on the server when the job is accepted and reserved."""
        spec = mc.ALL.get(request.query.get("model", ""))
        raw = request.query.get("chars", "")
        if getattr(spec, "kind", None) != "voice" or not (raw.isascii() and raw.isdigit() and len(raw) <= self.VOICE_QUOTE_MAX):
            return reply(400, {"ok": False, "error": "Некорректный запрос стоимости."})
        chars = int(raw)
        if not 1 <= chars <= spec.max_chars:
            return reply(400, {"ok": False, "error": f"Текст озвучки: от 1 до {spec.max_chars} символов.", "max_chars": spec.max_chars})
        backend = getattr(self.jobs, "backend", None)
        if backend is None:
            return reply(503, {"ok": False, "error": "Озвучка временно недоступна."})
        q = await backend.quote(spec, chars=chars)
        return reply(200, {"ok": True, "model": spec.key, "chars": chars, "credits": int(q.credits), "available": bool(q.available),
                           "max_chars": spec.max_chars})

    # ----------------------------------------------------------------- colour themes: public config, anonymous analytics, admin stats
    THEME_EVENTS_PER_HOUR = 40
    THEME_SPLIT_ARMS = ("platinum", "titanium", "sapphire", "aqua")   # control + candidates; app_settings.theme_split_arms (comma list) overrides

    @classmethod
    def split_arms(cls, raw):
        """The A/B arms: known themes only, de-duplicated, 2..6 of them, else the default set (a typo in the setting never breaks the page)."""
        arms = list(dict.fromkeys(t.strip() for t in str(raw or "").split(",") if t.strip() in THEMES))
        return arms[:6] if len(arms) >= 2 else cls.wave_arms()

    @classmethod
    def wave_arms(cls, today=None):
        """Default A/B set: the control ("platinum") plus a wave of 3 other themes, rotating weekly so every theme gets its turn."""
        from datetime import datetime, timezone
        others = [t for t in THEMES if t not in ("default", "platinum")]
        if len(others) < 3:
            return list(cls.THEME_SPLIT_ARMS)
        waves = -(-len(others) // 3)
        week = (today or datetime.now(timezone.utc)).isocalendar()[1] % waves
        return ["platinum"] + [others[(week * 3 + i) % len(others)] for i in range(3)]

    async def theme_config(self, request):
        auto, glow, arms = False, "ribbons", list(self.THEME_SPLIT_ARMS)
        try:
            conf = await self.db.get_settings("theme_auto_split", "bg_glow", "theme_split_arms")
            auto = conf.get("theme_auto_split") != "0"   # on by default; admin can switch it off ("0")
            glow = "classic" if conf.get("bg_glow") == "classic" else "ribbons"
            arms = self.split_arms(conf.get("theme_split_arms"))
        except Exception:
            log.warning("theme config is unavailable", exc_info=True)
        return reply(200, {"ok": True, "auto_split": auto, "glow": glow, "arms": arms}, headers={"Cache-Control": "public, max-age=60"})

    async def theme_event(self, request):
        """POST {visitor_id, theme, event: view | switch | active}. Anonymous and aggregated: only counters are stored, the visitor id is hashed
        and used for a once-a-day dedupe of views. 'active' (signed in) attributes the account's later payments to the theme."""
        if not self.writes_ok(request) or (request.content_length or 0) > 512:
            return reply(400, {"ok": False, "error": "Некорректный запрос."})
        data = await self._json(request) or {}
        visitor, theme, event = data.get("visitor_id"), data.get("theme"), data.get("event")
        theme = THEME_ALIASES.get(theme, theme) if isinstance(theme, str) else theme
        if (not isinstance(visitor, str) or not re.fullmatch(r"[A-Za-z0-9_-]{8,64}", visitor) or theme not in THEMES
                or event not in ("view", "switch", "active")):
            return reply(400, {"ok": False, "error": "Некорректный запрос."})
        secret = self.config.session_secret or "theme"
        vhash = hashlib.sha256(f"{secret}|theme|{visitor}".encode()).hexdigest()[:32]
        now = int(asyncio.get_running_loop().time())
        hits = self.__dict__.setdefault("_theme_hits", {})
        bucket = hits.setdefault(vhash, [])
        bucket[:] = [t for t in bucket if now - t < 3600]
        if len(bucket) >= self.THEME_EVENTS_PER_HOUR:
            return reply(429, {"ok": False, "error": "Слишком часто."})
        bucket.append(now)
        if len(hits) > 5000:
            hits.clear()
        try:
            if event == "active":
                uid, _ = await self.session(request)
                if uid is not None and not await self.is_admin(uid):   # staff / test accounts must not skew the experiment
                    await self.db.theme_user_active(uid, theme)
            else:
                await self.db.theme_event(vhash, theme, event)
        except Exception:
            log.warning("theme event was not stored", exc_info=True)
        return reply(200, {"ok": True})

    async def admin_theme_stats(self, request):
        uid, denied = await self.admin_gate(request, False)
        if denied:
            return denied
        try:
            days = max(1, min(int(request.query.get("days", "30")), 365))
        except ValueError:
            days = 30
        rows = await self.db.theme_stats(days)
        totals = {t: {"views": 0, "switches": 0, "registrations": 0, "paid_users": 0, "revenue_rub": 0.0} for t in THEMES}
        out = []
        for r in rows:
            item = {"day": r["day"].isoformat(), "theme": r["theme"], "views": int(r["views"]), "switches": int(r["switches"]),
                    "registrations": int(r["registrations"]), "paid_users": int(r["paid_users"]), "revenue_rub": float(r["revenue_rub"])}
            item["theme"] = THEME_ALIASES.get(item["theme"], item["theme"])
            out.append(item)
            if item["theme"] in totals:
                for key in totals[item["theme"]]:
                    totals[item["theme"]][key] += item[key]
        for t in totals.values():
            t["revenue_rub"] = round(t["revenue_rub"], 2)
            t["reg_rate"] = round(t["registrations"] / t["views"], 4) if t["views"] else 0.0
            t["pay_rate"] = round(t["paid_users"] / t["registrations"], 4) if t["registrations"] else 0.0
        conf = await self.db.get_settings("theme_auto_split", "bg_glow")
        return reply(200, {"ok": True, "auto_split": conf.get("theme_auto_split") != "0", "glow": "classic" if conf.get("bg_glow") == "classic" else "ribbons",
                           "totals": totals, "days": out})

    async def admin_bg_glow(self, request):
        """POST {glow: ribbons | classic}: the site-wide background glow (glowing 3D ribbons by default, or the classic cloud)."""
        uid, denied = await self.admin_gate(request, True)
        if denied:
            return denied
        data = await self._json(request)
        data = data if isinstance(data, dict) else {}
        if data.get("glow") not in ("ribbons", "classic"):
            return reply(400, {"ok": False, "error": "Некорректное значение."})
        await self.db.set_setting("bg_glow", data["glow"])
        await self.db.audit(uid, "bg_glow_changed", "themes", {"glow": data["glow"]})
        return reply(200, {"ok": True, "glow": data["glow"]})

    async def admin_theme_split(self, request):
        uid, denied = await self.admin_gate(request, True)
        if denied:
            return denied
        data = await self._json(request)
        if data is None and (request.content_length or 0) <= 2048:  # tolerate a missing / wrong Content-Type from older cached admin scripts
            try:
                data = await request.json()
            except ValueError:
                data = None
        data = data if isinstance(data, dict) else {}
        if not isinstance(data.get("enabled"), bool):
            return reply(400, {"ok": False, "error": "Некорректное значение."})
        await self.db.set_setting("theme_auto_split", "1" if data["enabled"] else "0")
        await self.db.audit(uid, "theme_split_changed", "themes", {"enabled": data["enabled"]})
        return reply(200, {"ok": True, "auto_split": data["enabled"]})

    def install(self, app):
        app["web_config"] = self.config
        for line in self.config.warnings():
            log.warning(line)
        add = app.router.add_route
        add("GET", "/api/auth/methods", self.methods)
        add("GET", "/api/voice/quote", self.voice_quote)
        add("GET", "/api/auth/me", self.me)
        add("GET", "/api/web/topup", self.topup)
        add("GET", "/api/web/price-test", self.price_test)
        add("GET", "/api/public/job-input/{token}", self.job_input)
        add("HEAD", "/api/public/job-input/{token}", self.job_input)   # providers (VModel) read the size with HEAD before fetching
        add("GET", "/api/web/topup/status", self.topup_status)
        add("GET", "/api/web/topup/resume", self.topup_resume)
        add("POST", "/api/web/topup/yookassa", self.topup_yookassa)
        add("POST", "/api/web/topup/crypto", self.topup_crypto)
        add("POST", "/api/webhooks/yookassa", self.yookassa_webhook)
        add("POST", "/api/webhooks/cryptobot", self.cryptobot_webhook)
        add("GET", "/api/user/avatar", self.user_avatar)
        add("POST", "/api/auth/logout", self.logout)
        add("POST", "/api/auth/logout-all", self.logout_all)
        add("GET", "/api/profile/overview", self.profile_overview)
        add("POST", "/api/auth/email/send-code", self.email_send)
        add("POST", "/api/auth/email/verify-code", self.email_verify)
        add("POST", "/api/auth/telegram/start", self.telegram_start)
        add("POST", "/api/auth/telegram/verify", self.telegram_verify)
        add("POST", "/api/auth/telegram-bot-login/start", self.telegram_bot_start)
        add("GET", "/api/auth/telegram-bot-login/status", self.telegram_bot_status)
        add("POST", "/api/auth/link/telegram/start", self.link_start)
        add("POST", "/api/auth/link/telegram/verify", self.link_verify)
        add("POST", "/api/auth/link/email/send-code", self.link_email_send)
        add("POST", "/api/auth/link/email/verify-code", self.link_email_verify)
        add("GET", "/api/auth/link/yandex/start", self.yandex_link_start)
        add("GET", "/api/auth/yandex/start", self.yandex_start)
        add("GET", "/api/auth/yandex/callback", self.yandex_callback)
        add("GET", "/api/auth/link/google/start", self.google_link_start)
        add("GET", "/api/auth/google/start", self.google_start)
        add("GET", "/api/auth/google/callback", self.google_callback)
        add("GET", "/api/miniapp/history", self.history)
        add("GET", "/api/miniapp/history/{gid}", self.history_item)
        add("GET", "/api/miniapp/history/{gid}/download", self.download)
        add("POST", "/api/history/{gid}/hide", self.history_hide)
        add("POST", "/api/history/{gid}/restore", self.history_restore)
        add("GET", "/api/history/settings", self.history_settings)
        add("POST", "/api/history/settings", self.history_settings_save)
        add("POST", "/api/history/clear", self.history_clear)
        add("GET", "/api/prompts/saved", self.saved_prompts)
        add("POST", "/api/prompts/saved", self.saved_prompt_create)
        add("POST", "/api/prompts/saved/{pid}/delete", self.saved_prompt_delete)
        add("POST", "/api/prompts/saved/{pid}/category", self.saved_prompt_category)
        add("GET", "/api/web/notifications", self.notifications)
        add("POST", "/api/web/notifications/read", self.notifications_read)
        add("POST", "/api/web/notifications/settings", self.notifications_settings)
        add("POST", "/api/web/admin/notifications/broadcast", self.admin_notifications_broadcast)
        add("POST", "/api/prompts/enhance", self.prompt_enhance)
        add("POST", "/api/history/{gid}/trend", self.trend_publish)
        add("GET", "/api/history/{gid}/input/{n}", self.history_input_ref)
        add("GET", "/api/projects", self.projects_list)
        add("POST", "/api/projects", self.projects_save)
        add("POST", "/api/projects/assign", self.projects_assign)
        add("PUT", "/api/projects/{pid}", self.projects_save)
        add("DELETE", "/api/projects/{pid}", self.projects_delete)
        add("GET", "/api/projects/{pid}/feed", self.projects_feed)
        add("GET", "/api/web/roles", self.roles_list)
        add("POST", "/api/web/roles", self.roles_save)
        add("PUT", "/api/web/roles/{rid}", self.roles_save)
        add("DELETE", "/api/web/roles/{rid}", self.roles_delete)
        add("POST", "/api/history/{gid}/share", self.share_create)
        add("GET", "/api/public/trends", self.public_trends)
        add("GET", "/api/public/trends/{gid}/media", self.public_trend_media)
        add("GET", "/api/public/site-trends", self.public_site_trends)
        add("GET", "/api/public/site-trends/{tid}/media", self.public_site_trend_media)
        add("GET", "/api/web/admin/site-trends/{tid}/preview", self.admin_site_preview)
        add("GET", "/api/web/admin/site-trends", self.admin_site_trends)
        add("POST", "/api/web/admin/site-trends", self.admin_site_save)
        add("PUT", "/api/web/admin/site-trends/{tid}", self.admin_site_save)
        add("DELETE", "/api/web/admin/site-trends/{tid}", self.admin_site_delete)
        add("POST", "/api/web/admin/site-trends/import", self.admin_site_import)
        add("GET", "/api/web/admin/trend-submissions", self.admin_submissions)
        add("GET", "/api/web/admin/trend-submissions/{gid}/media", self.admin_submission_media)
        add("POST", "/api/web/admin/trend-submissions/{gid}", self.admin_submission_decide)
        add("POST", "/api/web/admin/trend-submissions/{gid}/style-ref", self.admin_submission_style)
        add("POST", "/api/web/site-trends/{tid}/use", self.site_trend_use)
        add("POST", "/api/web/trends/{tid}/like", self.site_trend_like)
        add("POST", "/api/likes/toggle", self.likes_toggle)
        add("POST", "/api/web/reel/quote", self.reel_quote)
        add("GET", "/api/web/reel/presets", self.reel_presets)
        add("GET", "/api/web/trend-export", self.trend_export)
        add("POST", "/api/web/trend-export", self.trend_export)
        add("GET", "/api/web/admin/theme-stats", self.admin_theme_stats)
        add("POST", "/api/web/admin/theme-split", self.admin_theme_split)
        add("POST", "/api/web/admin/bg-glow", self.admin_bg_glow)
        add("GET", "/api/public/theme-config", self.theme_config)
        add("POST", "/api/web/theme-event", self.theme_event)
        add("GET", "/api/web/admin/error-reports", self.admin_error_reports)
        add("POST", "/api/web/admin/error-reports/{rid}/resolve", self.admin_error_report_resolve)
        add("GET", "/api/web/admin/review-jobs", self.admin_review_list)
        add("POST", "/api/web/admin/review-jobs/{jid}/refund", self.admin_review_refund)
        for r in [r for r in app.router.routes() if r.resource and r.resource.canonical.startswith("/api/web/admin/")]:
            add(r.method, r.resource.canonical.replace("/api/web/admin/", "/api/admin/", 1), r.handler)
        add("GET", "/api/admin/panel-bundle", self.admin_panel_bundle)
        add("GET", "/api/admin/user-publications", self.admin_publications)
        add("POST", "/api/admin/user-publications/{gid}/unpublish", self.admin_publication_remove)
        add("DELETE", "/api/admin/user-publications/{gid}", self.admin_publication_remove)
        add("GET", "/api/admin/support-requests", self.admin_support_list)
        add("GET", "/api/admin/support/queue", self.admin_support_queue)
        add("GET", "/api/admin/support/moderators", self.admin_support_moderators)
        add("POST", "/api/admin/support/moderators", self.admin_support_moderators)
        add("GET", "/api/admin/support/{rid}/desk", self.admin_support_desk)
        add("POST", "/api/admin/support-requests/{rid}", self.admin_support_status)
        add("GET", "/api/admin/support/settings", self.admin_support_settings)
        add("POST", "/api/admin/support/settings", self.admin_support_settings)
        add("GET", "/api/admin/support/{rid}/context", self.admin_support_context)
        add("GET", "/api/admin/support/{rid}/file", self.admin_support_file)
        add("GET", "/api/admin/support/{rid}/attachment/{mid}", self.admin_support_attachment)
        add("POST", "/api/admin/support/{rid}/recheck", self.admin_support_recheck)
        add("GET", "/api/admin/support/{rid}/assets", self.admin_support_assets)
        add("POST", "/api/admin/support/{rid}/attach-result", self.admin_support_attach_result)
        add("POST", "/api/admin/support/{rid}/refund", self.admin_support_refund)
        add("POST", "/api/admin/support/{rid}/jobs/{jid}/refund", self.admin_support_job_refund)
        add("POST", "/api/admin/support/{rid}/reply", self.admin_support_reply)
        add("DELETE", "/api/admin/support/{rid}", self.admin_support_delete)
        add("GET", "/api/admin/limits", self.admin_limits_get)
        add("POST", "/api/admin/limits", self.admin_limits_set)
        add("GET", "/api/admin/finance", self.admin_finance)
        add("GET", "/api/admin/margin-audit", self.admin_margin_audit)
        add("GET", "/api/admin/provider-balances", self.admin_provider_balances)
        add("GET", "/api/admin/pricing", self.admin_pricing)
        add("POST", "/api/admin/pricing/sync", self.admin_pricing_sync)
        add("POST", "/api/admin/pricing/promo", self.admin_promo_toggle)
        add("POST", "/api/admin/pricing/unpin", self.admin_price_unpin)
        add("GET", "/api/admin/pricing/history", self.admin_price_history)
        add("POST", "/api/admin/pricing/revert", self.admin_price_revert)
        add("POST", "/api/admin/models/{model_key}/provider", self.admin_model_provider)
        add("POST", "/api/admin/models/{model_key}/chain", self.admin_model_chain)
        add("POST", "/api/admin/pricing/kie-routes", self.admin_kie_routes)
        add("GET", "/api/admin/competitors", self.admin_competitors)
        add("POST", "/api/admin/competitors", self.admin_competitors)
        add("POST", "/api/admin/competitors/scrape", self.admin_competitors_scrape)
        add("GET", "/api/admin/pricing/recommend", self.admin_pricing_recommend)
        add("POST", "/api/admin/pricing/apply", self.admin_pricing_apply)
        add("GET", "/api/admin/photo-edit", self.admin_photo_edit)
        add("POST", "/api/admin/photo-edit", self.admin_photo_edit)
        add("GET", "/api/admin/price-experiment", self.admin_price_experiment)
        add("POST", "/api/admin/price-experiment", self.admin_price_experiment)
        add("GET", "/api/admin/finance-report.csv", self.admin_finance_csv)
        add("GET", "/api/public/trends-feed", self.trends_feed)
        add("POST", "/api/history/{gid}/unpublish", self.trend_unpublish)
        if self.marketing is not None:
            self.marketing.install(app)
        add("*", "/api/admin/{tail:.*}", self.admin_not_found)
        add("*", "/api/web/admin/{tail:.*}", self.admin_not_found)
        add("GET", "/s/{token}", self.share_page)
        add("GET", "/s/{token}/media", self.share_media)
        add("GET", "/s/{token}/cover", self.share_cover)
        add("POST", "/api/web/support", self.support)
        add("GET", "/api/web/support/threads", self.support_threads)
        add("GET", "/api/web/support-chat/thread", self.support_chat_thread)
        add("GET", "/api/web/support-chat/unread", self.support_chat_unread)
        add("GET", "/api/web/support-chat/faq", self.support_chat_faq)
        add("POST", "/api/web/support-chat/message", self.support_chat_message)
        add("POST", "/api/web/support-chat/read", self.support_chat_read)
        add("POST", "/api/web/support/{rid}/reply", self.support_user_reply)
        add("GET", "/api/web/dialogs", self.dialogs)
        add("POST", "/api/web/dialogs", self.dialog_new)
        add("GET", "/api/web/dialogs/{did}/messages", self.dialog_messages)
        add("POST", "/api/web/dialogs/{did}/select", self.dialog_select)
        add("POST", "/api/web/dialogs/{did}/hide", self.dialog_hide)
