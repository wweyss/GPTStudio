"""Administrator-only and unified-Trends handlers of the web platform (mixed into WebPlatform).

Zero exposure: every /api/admin/* route answers a plain 404 to anybody who is not a confirmed administrator, and the whole panel
(markup, styles, scripts) lives in admin_panel.js, served only by /api/admin/panel-bundle after the server-side check."""
import datetime as dt
import json
import logging
import os
import asyncio
import ipaddress
import re
import socket
import time
import uuid
from decimal import Decimal
from urllib.parse import urlsplit

import aiohttp
from aiohttp import web

import competitor_prices
import kie_client
import models_catalog as mc
import openrouter_pricing
import price_experiments
import pricing
import provider_balances
import provider_prices
import provider_registry
import web_auth as wa
from web_storage import ResultStorage
from cbr_rate import get_usd_rub

PANEL_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "admin_panel.js")
MSK = dt.timezone(dt.timedelta(hours=3))
log = logging.getLogger(__name__)
VIRTUAL_BASE = 5000000000000000

# prompt keywords -> trend category (first match wins; the admin-set category of an official card always wins)
CATEGORY_KEYWORDS = (
    ("Портреты", ("портрет", "portrait", "селфи", "selfie", "лицо", "face", "headshot")),
    ("Аниме и арт", ("аниме", "anime", "манга", "manga", "иллюстрац", "illustration", "арт", "painting", "живопис", "cartoon", "мульт")),
    ("Видео-эффекты", ("видео", "video", "анимац", "animation", "движен", "motion", "кинемат", "cinematic")),
    ("Продукты и реклама", ("продукт", "product", "реклам", "advert", "упаков", "packaging", "логотип", "logo", "баннер", "banner")),
    ("Природа и пейзаж", ("пейзаж", "landscape", "природ", "nature", "горы", "mountain", "море", "ocean", "лес", "forest", "закат", "sunset")),
    ("Город и интерьер", ("город", "city", "улиц", "street", "интерьер", "interior", "архитектур", "architecture", "здание")),
    ("Фэнтези и сай-фай", ("фэнтези", "fantasy", "дракон", "dragon", "космос", "space", "робот", "robot", "киберпанк", "cyberpunk", "sci-fi")),
    ("Еда", ("еда", "food", "блюдо", "dish", "десерт", "dessert", "кофе", "coffee")),
)


MEDIA_LIMIT = 80 * 1024 * 1024
MEDIA_TYPES = ("image/png", "image/jpeg", "image/webp", "video/mp4", "audio/mpeg", "audio/wav")


async def fetch_media(url, limit=MEDIA_LIMIT):
    """Download a result file an admin pasted by URL: https only, public addresses only (no SSRF into the private network),
    no redirects, a whitelisted media type and a size cap. Returns (bytes, mime); ValueError carries a safe message."""
    parts = urlsplit(str(url or "").strip())
    if parts.scheme != "https" or not parts.hostname or parts.username or parts.password or len(str(url)) > 1500:
        raise ValueError("Нужна прямая ссылка https на файл.")
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(parts.hostname, parts.port or 443, type=socket.SOCK_STREAM)
    except OSError:
        raise ValueError("Адрес недоступен.")
    if not infos or any(not ipaddress.ip_address(i[4][0]).is_global for i in infos):
        raise ValueError("Адрес не разрешён.")
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=90), trust_env=False) as session:
            async with session.get(str(url).strip(), allow_redirects=False) as resp:
                if resp.status != 200:
                    raise ValueError(f"Файл не получен (HTTP {resp.status}).")
                mime = resp.headers.get("Content-Type", "").split(";")[0].strip().lower()
                if mime not in MEDIA_TYPES:
                    raise ValueError("Поддерживаются PNG, JPEG, WebP, MP4, MP3 и WAV.")
                data = bytearray()
                async for chunk in resp.content.iter_chunked(1 << 20):
                    data += chunk
                    if len(data) > limit:
                        raise ValueError("Файл больше 80 МБ.")
    except aiohttp.ClientError:
        raise ValueError("Не удалось скачать файл.")
    if not data:
        raise ValueError("Файл пустой.")
    return bytes(data), mime


def wa_ext(mime):
    return {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp", "video/mp4": "mp4", "audio/mpeg": "mp3", "audio/wav": "wav"}.get(mime, "bin")


def classify(prompt, fallback="Разное"):
    text = (prompt or "").lower()
    for name, words in CATEGORY_KEYWORDS:
        if any(w in text for w in words):
            return name
    return fallback


def web_label(uid):
    """#WEB-N for a virtual browser account, 'TG <id>' for a Telegram id."""
    uid = int(uid)
    return f"#WEB-{uid - VIRTUAL_BASE}" if uid >= VIRTUAL_BASE else f"TG {uid}"


def parse_account(text):
    """'#WEB-4' / 'WEB-4' / '5000000000000004' / a Telegram id -> int user id, else None."""
    text = str(text or "").strip()
    m = re.fullmatch(r"#?WEB-(\d{1,15})", text, re.I)
    if m:
        return VIRTUAL_BASE + int(m.group(1))
    return int(text) if text.isdigit() and len(text) <= 18 else None


def mc_title(slot):
    spec = mc.ALL.get(slot or "") or mc.TEXT_BY_KEY.get(slot or "") or mc.EDIT_TIERS.get(slot or "")
    return spec.title if spec else (slot or "")


def not_found():
    return web.json_response({"ok": False, "error": "Not Found"}, status=404, headers={"Cache-Control": "no-store"})


class AdminMixin:
    PROVIDER_BUDGET_KEYS = ("daily_provider_budget_usd",)

    # ----------------------------------------------------------------- panel bundle (Zero-Exposure)
    async def admin_panel_bundle(self, request):
        uid, denied = await self.admin_gate(request, False, scope="support")
        if denied:
            return denied
        try:
            with open(PANEL_FILE, "rb") as f:
                body = f.read()
            if getattr(self, "marketing", None) is not None and await self.is_admin(uid):   # a support moderator gets the desk only
                marketing_file = os.path.join(os.path.dirname(PANEL_FILE), "marketing", "admin.js")
                with open(marketing_file, "rb") as f:
                    body = f.read() + b"\n" + body
        except OSError:
            return not_found()
        return web.Response(body=body, content_type="application/javascript", charset="utf-8",
                            headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})

    async def admin_not_found(self, request):
        """Any other /api/admin/* path: 404 for everybody (an administrator gets the same, so nothing leaks through probing)."""
        return not_found()

    # ----------------------------------------------------------------- unified Trends feed (official cards + approved user works)
    async def trends_feed(self, request):
        sort = "new" if request.query.get("sort") == "new" else "popular"
        try:
            site = [r for r in await self.db.list_site_trends("trend", enabled_only=True)]
        except Exception:
            site = []
        try:
            users = [r for r in await self.db.list_user_publications(200) if self.work_file(r)[0]]
        except Exception:
            users = []
        viewer, _ = await self.session(request)
        try:
            liked = await self.db.liked_site_trend_ids(viewer) if viewer is not None else set()
        except Exception:
            liked = set()
        try:
            ustats = await self.db.entity_like_stats("user_trend", [str(r["id"]) for r in users], viewer)
        except Exception:
            ustats = {}
        items = []
        for r in site:
            it = self.site_item(r)
            it["liked"] = int(r["id"]) in liked
            it.update(source="official", created_at=r["created_at"].isoformat(), stars=it.get("stars", 0), author="")
            it["category"] = it.get("category") or classify(it.get("prompt"))
            items.append(it)
        for r in users:
            it = self.trend_public(r)
            it.update(source="user", id="u:" + it["id"], gid=it["id"], created_at=r["created_at"].isoformat(), stars=0,
                      category=classify(r["prompt"]), description="", badge="", official=False, mine=viewer is not None and int(r["user_id"]) == int(viewer))
            it["likes_count"], it["liked"] = ustats.get(str(r["id"]), (0, False))
            items.append(it)
        if sort == "new":
            items.sort(key=lambda i: i["created_at"], reverse=True)
        else:
            items.sort(key=lambda i: i["created_at"], reverse=True)  # stable: newest first inside equal popularity
            items.sort(key=lambda i: -int(i.get("stars") or 0))
        return web.json_response({"ok": True, "items": items[:400]}, headers={"Cache-Control": "private, max-age=30"})

    async def trend_unpublish(self, request):
        """The author takes an own approved work out of Trends (approved -> none)."""
        uid, token = await self.session(request)
        if uid is None:
            return web.json_response({"ok": False, "error": "Войдите."}, status=401)
        if not self.writes_ok(request, token):
            return web.json_response({"ok": False, "error": "Запрос отклонён."}, status=403)
        if not await self.db.unpublish_trend(request.match_info["gid"], user_id=uid):
            return web.json_response({"ok": False, "error": "Не найдено."}, status=404)
        return web.json_response({"ok": True, "status": "none"})

    # ----------------------------------------------------------------- admin: user publications
    async def admin_publications(self, request):
        uid, denied = await self.admin_gate(request, False)
        if denied:
            return denied
        rows = [r for r in await self.db.list_user_publications(300) if self.work_file(r)[0]]
        items = []
        for r in rows:
            pub = self.trend_public(r)
            items.append({"id": pub["id"], "kind": pub["kind"], "model": pub["label"], "prompt": r["prompt"][:1500], "category": classify(r["prompt"]),
                          "author": web_label(r["user_id"]), "author_id": int(r["user_id"]), "created_at": r["created_at"].isoformat(),
                          "media_url": pub["media_url"]})
        return web.json_response({"ok": True, "total": len(items), "items": items}, headers={"Cache-Control": "no-store"})

    async def admin_publication_remove(self, request):
        """POST .../unpublish -> approved -> none; DELETE -> approved -> rejected (cannot be re-published)."""
        uid, denied = await self.admin_gate(request, True)
        if denied:
            return denied
        gid, hard = request.match_info["gid"], request.method == "DELETE"
        if not await self.db.unpublish_trend(gid, reject=hard):
            return web.json_response({"ok": False, "error": "Не найдено."}, status=404)
        await self.db.audit(uid, "user_publication_deleted" if hard else "user_publication_unpublished", gid, {})
        return web.json_response({"ok": True})

    # ----------------------------------------------------------------- admin: support requests
    SUPPORT_STATUS_SET = ("new", "in_progress", "done", "rejected", "answered", "auto")

    async def admin_support_list(self, request):
        uid, denied = await self.admin_gate(request, False, scope="support")
        if denied:
            return denied
        status = request.query.get("status")
        rows, new = await self.db.list_support_requests(status if status in self.SUPPORT_STATUS_SET else None)
        conf = await self.db.get_settings("support_auto_reply")
        return web.json_response({"ok": True, "new": new, "auto_reply": conf.get("support_auto_reply") == "1", "items": [
            {"id": int(r["id"]), "kind": r["kind"], "text": r["text"], "status": r["status"], "created_at": r["created_at"].isoformat(),
             "author": web_label(r["user_id"]) if r["user_id"] is not None else "Гость", "author_id": int(r["user_id"]) if r["user_id"] is not None else None,
             "has_job": r.get("job_id") is not None, "has_message": bool(r.get("message_id")), "model": mc_title(r.get("model_slot")),
             "cost": r.get("cost_credits"), "task_id": r.get("task_id"), "reply": r.get("admin_reply"),
             "ai": {"category": r.get("ai_category"), "needs_human": r.get("ai_needs_human"), "draft": r.get("ai_draft"), "replied": bool(r.get("ai_replied"))}} for r in rows]},
            headers={"Cache-Control": "no-store"})

    # ----------------------------------------------------------------- admin: refused for lack of coins
    async def admin_funds_refusals(self, request):
        """GET /api/admin/funds-refusals: who asked what and which model, how many coins were missing, whether they paid afterwards (30 days)."""
        uid, denied = await self.admin_gate(request, False)
        if denied:
            return denied

        def model(slot):
            spec = mc.ALL.get(slot) or mc.TEXT_BY_KEY.get(slot) or mc.EDIT_TIERS.get(slot)
            return spec.title if spec else slot
        rows, summary = await self.db.list_funds_refusals(), await self.db.funds_refusal_summary()
        items = [{"id": int(r["id"]), "author": web_label(r["user_id"]), "author_id": int(r["user_id"]), "action": r["action"],
                  "model": model(r["model_slot"]), "need": int(r["need"]), "have": int(r["have"]), "short": max(0, int(r["need"]) - int(r["have"])),
                  "prompt": r["prompt"], "attempts": int(r["attempts"]), "created_at": r["created_at"].isoformat(),
                  "last_at": r["last_at"].isoformat(), "paid_after": bool(r["paid_after"])} for r in rows]
        return web.json_response({"ok": True, "items": items, "summary": [{**s, "model": model(s["model_slot"])} for s in summary]},
                                 headers={"Cache-Control": "no-store"})

    # ----------------------------------------------------------------- admin: support desk (2-pane inbox; also open to support moderators)
    MODERATORS_MAX = 10

    async def admin_support_queue(self, request):
        """GET /api/admin/support/queue[?closed=1]: the live queue; `waiting_s` = how long the last customer message has been unanswered."""
        uid, denied = await self.admin_gate(request, False, scope="support")
        if denied:
            return denied
        rows = await self.db.support_desk_queue(closed=request.query.get("closed") == "1", include_all=request.query.get("all") == "1")
        items = []
        for r in rows:
            waiting = r["status"] in ("new", "in_progress") and (r["last_author"] or "user") == "user"
            items.append({"id": int(r["id"]), "kind": r["kind"], "channel": r["channel"], "status": r["status"],
                          "author": web_label(r["user_id"]) if r["user_id"] is not None else (r["contact_hint"] or "Гость"),
                          "preview": (r["last_text"] or r["text"] or "")[:140], "last_author": r["last_author"] or "user",
                          "waiting": waiting, "waiting_s": int(r["age_s"]) if waiting else 0, "age_s": int(r["age_s"]),
                          "author_id": int(r["user_id"]) if r["user_id"] is not None else None, "unread": int(r.get("unread") or 0)})
        return web.json_response({"ok": True, "waiting": sum(1 for i in items if i["waiting"]), "items": items}, headers={"Cache-Control": "no-store"})

    async def admin_support_desk(self, request):
        """GET /api/admin/support/{rid}/desk: the whole right pane in one read-only call: thread, customer card (balance, recent jobs)."""
        uid, denied = await self.admin_gate(request, False, scope="support")
        if denied:
            return denied
        ticket = await self._ticket(request)
        if ticket is None:
            return web.json_response({"ok": False, "error": "Обращение не найдено."}, status=404)
        owner = ticket["user_id"]
        thread = await self.db.support_thread(ticket["id"])
        messages = [{"id": m["id"], "author": m["author"], "text": m["text"], "at": m["at"], "source": m["source"],
                     "has_attachment": bool(m.get("has_attachment"))} for m in thread["messages"]]
        if thread["channel"] != "chat":
            messages.insert(0, {"id": 0, "author": "user", "text": ticket["text"], "at": ticket["created_at"].isoformat(), "source": "web", "has_attachment": False})
        admin = await self.is_admin(uid)
        user = None
        if owner is not None:
            bal = await self.db.balances(owner) or {}
            jobs = await self.db.user_recent_jobs(owner)
            tg, email = await self.db.account_telegram_id(owner), await self.db.user_email(owner)
            user = {"id": int(owner), "label": web_label(owner), "telegram_id": int(tg) if tg else None, "email": email or None,
                    "paid": int(bal.get("paid_credits") or 0), "bonus": int(bal.get("bonus_credits") or 0),
                    "jobs": [{"id": str(j["id"]), "model": mc_title(j["model_slot"]), "status": j["status"], "at": j["created_at"].isoformat(),
                              "charged": j["charged_credits"], "refunded": bool(j["refunded"]), "reserved": int(j.get("reserved") or 0),
                              "refundable": admin and self._job_refundable(j), "error": (j["error"] or "") if j["status"] == "failed" else ""} for j in jobs]}
        return web.json_response({"ok": True, "ticket": {"id": int(ticket["id"]), "status": ticket["status"], "kind": ticket["kind"], "channel": thread["channel"],
                                                         "contact": thread["contact"], "job_id": str(ticket["job_id"]) if ticket.get("job_id") else None},
                                  "messages": messages, "user": user,
                                  "ai_draft": ((ticket.get("ai_draft") or "")[:1500] if not ticket.get("ai_replied") and ticket["status"] not in ("done", "rejected") else ""),
                                  "can_refund": bool(ticket.get("job_id")) and admin}, headers={"Cache-Control": "no-store"})

    async def admin_support_moderators(self, request):
        """GET/POST /api/admin/support/moderators {add|remove}: only the super-admin hands out the `support` role (default scope: moderators get 403)."""
        uid, denied = await self.admin_gate(request, request.method != "GET")
        if denied:
            return denied
        ids = sorted(await self.support_moderator_ids())
        if request.method == "POST":
            try:
                body = await request.json()
                target = parse_account(body.get("add") if body.get("add") is not None else body.get("remove"))
            except Exception:
                target, body = None, {}
            if target is None:
                return web.json_response({"ok": False, "error": "Укажите ID аккаунта (Telegram ID или #WEB-N)."}, status=400)
            if body.get("add") is not None:
                if target not in ids and len(ids) >= self.MODERATORS_MAX:
                    return web.json_response({"ok": False, "error": f"Не больше {self.MODERATORS_MAX} модераторов."}, status=400)
                ids = sorted({*ids, target})
            else:
                ids = [i for i in ids if i != target]
            await self.db.set_setting("support_moderators", ",".join(str(i) for i in ids))
            await self.db.audit(uid, "support_moderator_set", target, {"add": body.get("add") is not None})
        return web.json_response({"ok": True, "items": [{"id": i, "label": web_label(i)} for i in ids]}, headers={"Cache-Control": "no-store"})

    async def admin_support_status(self, request):
        uid, denied = await self.admin_gate(request, True, scope="support")
        if denied:
            return denied
        try:
            status = (await request.json()).get("status")
            ok = isinstance(status, str) and request.match_info["rid"].isdigit() and await self.db.set_support_status(request.match_info["rid"], status)
        except Exception:
            ok = False
        return web.json_response({"ok": bool(ok)}, status=200 if ok else 400)

    # ----------------------------------------------------------------- admin: support CRM (context, recheck, refund, reply, delete)
    async def _ticket(self, request):
        rid = request.match_info["rid"]
        if not rid.isdigit() or len(rid) > 18:
            return None
        return await self.db.get_support_request(rid)

    @staticmethod
    def _job_view(job):
        result = job.get("result") if isinstance(job.get("result"), dict) else {}
        files = [{"index": i, "mime": f.get("mime", "")} for i, f in enumerate(result.get("files") or []) if isinstance(f, dict)]
        return {"id": str(job["id"]), "status": job["status"], "action": job["action"], "model": mc_title(job["model_slot"]), "model_slot": job["model_slot"],
                "actual_model": job.get("actual_model") or "", "prompt": (job["prompt"] or "")[:3000],
                "cost": int((job.get("reserved_paid") or 0) + (job.get("reserved_bonus") or 0)), "charged": job.get("charged_credits"),
                "refunded": bool(job.get("refunded")), "task_id": job.get("provider_task_id") or "", "provider_status": job.get("error") or job["status"],
                "created_at": job["created_at"].isoformat(), "response": (result.get("text") or "")[:6000] if job["status"] == "succeeded" else "",
                "files": files if job["status"] == "succeeded" else []}

    async def admin_support_context(self, request):
        """GET /api/admin/support/{rid}/context: everything the admin needs to judge a ticket in one modal."""
        uid, denied = await self.admin_gate(request, False, scope="support")
        if denied:
            return denied
        ticket = await self._ticket(request)
        if ticket is None:
            return web.json_response({"ok": False, "error": "Обращение не найдено."}, status=404)
        owner = ticket["user_id"]
        job = await self.db.support_job(ticket.get("job_id")) if ticket.get("job_id") else None
        chat = await self.db.support_chat_context(owner, ticket["message_id"]) if owner is not None and ticket.get("message_id") else []
        tg = await self.db.account_telegram_id(owner) if owner is not None else None
        threads = [t for t in await self.db.user_support_threads(owner) if t["id"] == int(ticket["id"])] if owner is not None else []
        return web.json_response({"ok": True, "ticket": {"id": int(ticket["id"]), "kind": ticket["kind"], "status": ticket["status"], "text": ticket["text"],
                                                          "created_at": ticket["created_at"].isoformat(), "user_id": owner, "telegram_id": tg or (owner if owner and owner < VIRTUAL_BASE else None),
                                                          "author": web_label(owner) if owner is not None else "Гость"},
                                  "job": self._job_view(job) if job else None, "chat": chat, "thread": threads[0]["messages"] if threads else [],
                                  "attachments": [{"id": int(a["id"]), "at": a["created_at"].isoformat()} for a in await self.db.support_attachments(ticket["id"])],
                                  "model": mc_title(ticket.get("model_slot")), "cost": ticket.get("cost_credits")}, headers={"Cache-Control": "no-store"})

    async def admin_support_file(self, request):
        """GET /api/admin/support/{rid}/file?i=0: preview of a result file of the ticket's own job (admin only, inline)."""
        uid, denied = await self.admin_gate(request, False, scope="support")
        if denied:
            return denied
        ticket = await self._ticket(request)
        job = await self.db.support_job(ticket.get("job_id")) if ticket and ticket.get("job_id") else None
        try:
            index = int(request.query.get("i", "0"))
        except ValueError:
            return not_found()
        files = ((job or {}).get("result") or {}).get("files") or []
        entry = files[index] if job and job["status"] == "succeeded" and 0 <= index < len(files) else None
        path = wa.safe_result_path(self.config.storage_path, entry.get("key")) if entry and self.config.storage_path else None
        if not path or not os.path.isfile(path):
            return not_found()
        mime = entry.get("mime") if entry.get("mime") in ("image/png", "image/jpeg", "image/webp", "video/mp4", "audio/mpeg", "audio/wav") else "application/octet-stream"
        return web.FileResponse(path, headers={"Cache-Control": "no-store", "Content-Type": mime, "Content-Disposition": "inline", "X-Content-Type-Options": "nosniff"})

    async def admin_support_attachment(self, request):
        """Read a screenshot by message ID scoped to the requested ticket. No storage keys in public responses."""
        uid, denied = await self.admin_gate(request, False, scope="support")
        if denied:
            return denied
        ticket = await self._ticket(request)
        mid = request.match_info["mid"]
        if ticket is None or not mid.isdigit() or len(mid) > 18 or not self.config.storage_path:
            return not_found()
        entry = next((a for a in await self.db.support_attachments(ticket["id"]) if str(a["id"]) == mid), None)
        path = wa.safe_result_path(self.config.storage_path, entry["attachment_key"]) if entry else None
        if not path or not path.endswith(".jpg") or not os.path.isfile(path):
            return not_found()
        return web.FileResponse(path, headers={"Cache-Control": "private, no-store", "Content-Type": "image/jpeg",
                                               "Content-Disposition": "inline", "X-Content-Type-Options": "nosniff"})

    async def deliver_support_reply(self, rid, text, *, author, status, admin_id=None, group_reply=None):
        """Thread row + ticket status + the user's in-app notification (+ Telegram when the account is linked). False = no such ticket / already answered."""
        extra = {"group_reply": group_reply} if group_reply is not None else {}
        owner = await self.db.add_support_reply(rid, author, text, status, admin_id, **extra)
        if owner is False:
            return False
        if owner is not None:
            try:
                await self.db.add_notification(owner, "support_reply", "Ответ поддержки" if author == "admin" else "Ответ ИИ-ассистента",
                                               text[:300], "#support", ref=f"sr{rid}:{int(time.time() * 1000)}")
            except Exception:
                log.warning("support reply notification was not saved")
            await self.telegram_note(owner, ("💬 Ответ поддержки GPT Studio" if author == "admin" else "🤖 Ответ ИИ-ассистента GPT Studio")
                                     + f" №{rid}\n\n" + text + "\n\nМои обращения — /support")
        return True

    async def telegram_note(self, user_id, text):
        """Best-effort Telegram message to the account's linked bot chat (main.py provides the sender); never raises."""
        sender = getattr(self, "user_notify", None)
        if sender is None or user_id is None:
            return
        try:
            tg = await self.db.account_telegram_id(user_id) or (user_id if user_id < VIRTUAL_BASE else None)
            if tg:
                await sender(int(tg), text[:3500])
        except Exception:
            log.warning("telegram notice was not delivered")

    async def admin_support_reply(self, request):
        """POST /api/admin/support/{rid}/reply {text}: reply to the user (in-app notification + Telegram), status «Отвечено»."""
        uid, denied = await self.admin_gate(request, True, scope="support")
        if denied:
            return denied
        try:
            text = str((await request.json()).get("text") or "").strip()
        except Exception:
            text = ""
        if not 2 <= len(text) <= 1500:
            return web.json_response({"ok": False, "error": "Ответ: от 2 до 1500 символов."}, status=400)
        ticket = await self._ticket(request)
        if ticket is None or not await self.deliver_support_reply(ticket["id"], text, author="admin", status="answered", admin_id=uid):
            return web.json_response({"ok": False, "error": "Обращение не найдено."}, status=404)
        await self.db.audit(uid, "support_reply", ticket["id"], {"len": len(text)})
        return web.json_response({"ok": True, "status": "answered"})

    async def admin_support_delete(self, request):
        """DELETE /api/admin/support/{rid}: only resolved / rejected / spam tickets can be removed."""
        uid, denied = await self.admin_gate(request, True)
        if denied:
            return denied
        rid = request.match_info["rid"]
        removed = []
        outcome = await self.db.delete_support_request(rid, removed_attachments=removed) if rid.isdigit() and len(rid) <= 18 else "missing"
        if outcome != "deleted":
            return web.json_response({"ok": False, "error": "Удалить можно только решённое, отклонённое или спам-обращение." if outcome == "forbidden" else "Не найдено."},
                                     status=409 if outcome == "forbidden" else 404)
        if self.config.storage_path:
            storage = ResultStorage(self.config.storage_path)
            for key in removed:
                await asyncio.to_thread(storage.delete, key)
        await self.db.audit(uid, "support_deleted", rid, {})
        return web.json_response({"ok": True})

    @staticmethod
    def _job_refundable(job):
        """A job that was never settled: not succeeded / failed, no capture, no refund yet."""
        return job["status"] not in ("succeeded", "failed") and not job.get("refunded") and job.get("charged_credits") is None

    async def _refund_ticket_job(self, uid, ticket, job, *, close):
        """Cancel one unsettled job of the ticket's owner and return 100% of its reservation (ledger row, once); tell the user."""
        if not self._job_refundable(job):
            return web.json_response({"ok": False, "error": "Задача уже завершена или возвращена."}, status=409)
        amount = int((job.get("reserved_paid") or 0) + (job.get("reserved_bonus") or 0))
        if job["status"] == "running" and self.jobs is not None:
            # a still «running» job may be finishing right now (and the provider charges us for it): ask the provider first.
            # Only a job with no provider task to poll ('unknown') or a failed one may be refunded here.
            state = await self.jobs.recheck(job["id"])
            if state in ("succeeded", "queued", "pending"):
                await self.db.audit(uid, "support_refund_blocked", ticket["id"], {"state": state})
                return web.json_response({"ok": False, "state": state, "error": "Задача ещё выполняется у провайдера или результат уже готов — "
                                                                                 "возврат сейчас не нужен. Проверьте её позже."}, status=409)
            fresh = await self.db.support_job(job["id"]) or job
            if not self._job_refundable(fresh):
                return web.json_response({"ok": False, "error": "Задача уже завершена или возвращена."}, status=409)
        outcome = await self.db.resolve_reconciliation(uid, job["id"], "refund", f"ticket {ticket['id']}")
        if outcome != "refunded":
            return web.json_response({"ok": False, "error": "Возврат не выполнен: задача уже обработана."}, status=409)
        text = f"Генерация отменена, {amount} 🪙 возвращены на баланс. Приносим извинения за задержку."
        status = "done" if close else "answered"
        await self.deliver_support_reply(ticket["id"], text, author="admin", status=status, admin_id=uid)
        if close:
            await self.db.set_support_status(ticket["id"], "done")
        return web.json_response({"ok": True, "refunded": amount})

    async def admin_support_refund(self, request):
        """POST /api/admin/support/{rid}/refund: cancel the ticket's stuck pending / running job and return 100% of the reserved credits to the
        exact paid / bonus buckets (ledger row, once), then tell the user."""
        uid, denied = await self.admin_gate(request, True)
        if denied:
            return denied
        ticket = await self._ticket(request)
        job = await self.db.support_job(ticket.get("job_id")) if ticket and ticket.get("job_id") else None
        if ticket is None or job is None:
            return web.json_response({"ok": False, "error": "К обращению не привязана задача."}, status=404)
        return await self._refund_ticket_job(uid, ticket, job, close=True)

    async def admin_support_job_refund(self, request):
        """POST /api/admin/support/{rid}/jobs/{jid}/refund: refund any unsettled job of the ticket owner (super-admin only; same journaled path)."""
        uid, denied = await self.admin_gate(request, True)
        if denied:
            return denied
        ticket = await self._ticket(request)
        try:
            jid = str(uuid.UUID(request.match_info["jid"]))
        except ValueError:
            jid = None
        job = await self.db.support_job(jid) if jid and ticket else None
        if ticket is None or job is None or ticket["user_id"] is None or job["user_id"] != ticket["user_id"]:
            return web.json_response({"ok": False, "error": "Задача не найдена у этого клиента."}, status=404)
        return await self._refund_ticket_job(uid, ticket, job, close=False)

    def _asset_keys(self, entries):
        """Stored result files that really exist on disk (keys of a job result / finished subjobs)."""
        found = []
        for entry in entries:
            key = entry.get("key") or entry.get("storage_key") if isinstance(entry, dict) else None
            path = wa.safe_result_path(self.config.storage_path, key) if key and self.config.storage_path else None
            if path and os.path.isfile(path):
                found.append(key)
        return found

    async def _job_assets(self, job):
        result = job.get("result") if isinstance(job.get("result"), dict) else {}
        entries = list(result.get("files") or [])
        try:
            entries += [r for r in await self.db.subjobs(job["id"]) if r.get("storage_key")]
        except Exception:
            log.warning("subjobs of a support job were not readable")
        return self._asset_keys(entries)

    async def admin_support_recheck(self, request):
        """POST /api/admin/support/{rid}/recheck: resolve the ticket's internal job to the saved upstream task id (job.provider_task_id, the ticket's
        task_id or a finished subjob's provider_request_id), look for an output that is already stored, then ask the provider again.
        A finished result is attached to the user's library / chat, the user is notified and the ticket is resolved."""
        uid, denied = await self.admin_gate(request, True)
        if denied:
            return denied
        ticket = await self._ticket(request)
        job = await self.db.support_job(ticket.get("job_id")) if ticket and ticket.get("job_id") else None
        if ticket is None or job is None:
            return web.json_response({"ok": False, "error": "К обращению не привязана задача."}, status=404)
        if self.jobs is None:
            return web.json_response({"ok": False, "error": "Обработчик задач недоступен."}, status=503)
        try:
            subs = await self.db.subjobs(job["id"])
        except Exception:
            subs = []
        upstream = job.get("provider_task_id") or ticket.get("task_id") or next((r["provider_request_id"] for r in subs if r.get("provider_request_id")), None)
        if upstream and not job.get("provider_task_id") and job["status"] not in ("succeeded", "failed"):
            await self.db.set_provider_task(job["id"], upstream)   # polling resumes from the stored upstream id, never from our internal job id
            job = await self.db.support_job(job["id"]) or job
        assets = await self._job_assets(job)
        state = await self.jobs.recheck(job["id"])
        fresh = await self.db.support_job(job["id"]) or job
        info = {"provider_task_id": upstream or "", "assets_found": len(assets)}
        if state == "succeeded" or fresh["status"] == "succeeded":
            await self.deliver_support_reply(ticket["id"], "Результат готов и добавлен в вашу библиотеку / чат. Спасибо за ожидание!", author="admin", status="done", admin_id=uid)
            await self.db.set_support_status(ticket["id"], "done")
            await self.db.audit(uid, "support_recheck", ticket["id"], {"state": "succeeded", **info})
            return web.json_response({"ok": True, "state": "succeeded", **info,
                                      "message": "Результат уже был в хранилище и прикреплён, пользователь уведомлён." if assets else "Результат прикреплён, пользователь уведомлён."})
        await self.db.audit(uid, "support_recheck", ticket["id"], {"state": state, **info})
        messages = {"queued": "Проверка запущена: провайдер опрошен по сохранённому номеру задачи" + (", готовые файлы сохранены" if assets else "") + ", результат появится автоматически.",
                    "failed": "Задача завершилась ошибкой — используйте «Отменить и вернуть монеты».",
                    "unknown": "У задачи нет номера у провайдера — проверить нельзя. Можно отменить и вернуть монеты или прикрепить результат вручную.",
                    "pending": "Результат ещё не готов. Попробуйте позже."}
        return web.json_response({"ok": True, "state": state, **info, "message": messages.get(state, "Результат ещё не готов.")})

    async def admin_support_assets(self, request):
        """GET /api/admin/support/{rid}/assets: the ticket owner's recent stored results (for «Прикрепить результат вручную»)."""
        uid, denied = await self.admin_gate(request, False)
        if denied:
            return denied
        ticket = await self._ticket(request)
        if ticket is None:
            return web.json_response({"ok": False, "error": "Обращение не найдено."}, status=404)
        return web.json_response({"ok": True, "items": await self._owner_assets(ticket["user_id"])}, headers={"Cache-Control": "no-store"})

    async def _owner_assets(self, owner):
        if owner is None:
            return []
        rows, _ = await self.db.list_generations(owner, limit=30)
        items = []
        for row in rows:
            result = row.get("result") if isinstance(row.get("result"), dict) else {}
            for entry in result.get("files") or []:
                if isinstance(entry, dict) and entry.get("key") and entry.get("mime") in MEDIA_TYPES:
                    items.append({"key": entry["key"], "mime": entry["mime"], "prompt": (row.get("prompt") or "")[:80], "created_at": row["created_at"].isoformat()})
        return [i for i in items if self._asset_keys([i])][:30]

    async def admin_support_attach_result(self, request):
        """POST /api/admin/support/{rid}/attach-result {url | key}: attach a file by hand to the ticket's stuck job. `url` = a public https media
        link (downloaded safely into private storage), `key` = one of the owner's recent stored results. The job is then settled exactly like a
        normal success (the reserved credits are captured once), the user is notified and the ticket is closed."""
        uid, denied = await self.admin_gate(request, True)
        if denied:
            return denied
        try:
            body = await request.json()
        except Exception:
            body = None
        body = body if isinstance(body, dict) else {}
        ticket = await self._ticket(request)
        job = await self.db.support_job(ticket.get("job_id")) if ticket and ticket.get("job_id") else None
        if ticket is None or job is None:
            return web.json_response({"ok": False, "error": "К обращению не привязана задача."}, status=404)
        if self.jobs is None or not getattr(self.jobs, "storage", None) or not self.jobs.storage.root:
            return web.json_response({"ok": False, "error": "Хранилище результатов недоступно."}, status=503)
        if job["status"] == "succeeded" or job.get("charged_credits") is not None:
            return web.json_response({"ok": False, "error": "У задачи уже есть результат."}, status=409)
        if job["status"] == "failed" or job.get("refunded") or job["action"] == "text_request":
            return web.json_response({"ok": False, "error": "Задача отменена или это текстовый ответ — прикрепить файл нельзя."}, status=409)
        url, key = body.get("url"), body.get("key")
        try:
            if isinstance(key, str) and key:
                known = {i["key"]: i for i in await self._owner_assets(ticket["user_id"])}
                if key not in known:
                    return web.json_response({"ok": False, "error": "Файл не найден среди недавних результатов пользователя."}, status=404)
                mime = known[key]["mime"]
            elif isinstance(url, str) and url:
                data, mime = await fetch_media(url)
                key = await asyncio.get_running_loop().run_in_executor(None, self.jobs.storage.save, data, mime)
            else:
                return web.json_response({"ok": False, "error": "Укажите ссылку на файл или выберите из недавних."}, status=400)
        except ValueError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)
        await self.db.mark_reconciliation(job["id"], "manual attach")
        job = await self.db.support_job(job["id"]) or job
        stored = {"files": [{"key": key, "mime": mime, "name": "result." + wa_ext(mime)}], "final": int((job.get("reserved_paid") or 0) + (job.get("reserved_bonus") or 0))}
        await self.db.save_job_result(job["id"], stored)
        if not await self.jobs._settle(job, stored):
            return web.json_response({"ok": False, "error": "Не удалось завершить задачу: она уже обработана или будет сверена позже."}, status=409)
        await self.deliver_support_reply(ticket["id"], "Результат добавлен в вашу библиотеку. Спасибо за ожидание!", author="admin", status="done", admin_id=uid)
        await self.db.set_support_status(ticket["id"], "done")
        await self.db.audit(uid, "support_attach_result", ticket["id"], {"mime": mime, "source": "key" if body.get("key") else "url"})
        return web.json_response({"ok": True, "message": "Результат прикреплён, пользователь уведомлён, обращение закрыто."})

    async def admin_support_settings(self, request):
        """GET/POST /api/admin/support/settings: the «Автоответ ИИ на простые вопросы» switch (OFF by default)."""
        uid, denied = await self.admin_gate(request, request.method == "POST")
        if denied:
            return denied
        if request.method == "POST":
            try:
                body = await request.json()
                on = body.get("auto_reply") is True
            except Exception:
                return web.json_response({"ok": False, "error": "Некорректный запрос."}, status=400)
            await self.db.set_setting("support_auto_reply", "1" if on else "0")
            await self.db.audit(uid, "support_auto_reply", "support_auto_reply", {"on": on})
        conf = await self.db.get_settings("support_auto_reply")
        return web.json_response({"ok": True, "auto_reply": conf.get("support_auto_reply") == "1"}, headers={"Cache-Control": "no-store"})

    # ----------------------------------------------------------------- AI first-line triage of a new ticket
    TRIAGE_SYSTEM = ("Ты — первая линия поддержки сервиса GPT Studio (нейросети для текста, картинок, видео и музыки в браузере; оплата монетками 🪙). "
                     "FAQ: монетки списываются только за успешный результат; при ошибке генерации резерв возвращается автоматически; "
                     "бонусные монетки тратятся на недорогие текстовые модели, платные — на всё остальное; цена показана перед запуском; "
                     "результаты хранятся в «Библиотеке», диалоги — в «Чате»; видео и музыка могут генерироваться несколько минут. В Telegram помощь открывается через /support, FAQ — https://gptstudioai.ru/#faq. Аккаунт Telegram привязывается через профиль сайта. "
                     "Верни ТОЛЬКО JSON без пояснений: {\"category\": \"bug|billing|howto|feedback|spam\", \"needs_human\": true|false, "
                     "\"suggested_reply\": \"короткий вежливый ответ по-русски\"}. needs_human=true, если затронуты деньги, возврат, зависшая генерация "
                     "или спор по аккаунту; false — для простых вопросов «как пользоваться». Не обещай возвраты и не называй провайдеров.")
    TRIAGE_CATEGORIES = ("bug", "billing", "howto", "feedback", "spam")
    MONEY_WORDS = re.compile(r"деньг|возврат|вернит|верните|списал|списан|оплат|платеж|платёж|refund|завис|не пришл|не появил|не начисл|не зачисл|пропал.{0,20}монет|баланс.{0,20}не |chargeback", re.I)

    @classmethod
    def parse_triage(cls, raw, ticket_text="", has_job=False):
        """Strict parse of the LLM answer -> {category, needs_human, suggested_reply} or None. needs_human is forced to True for money /
        stuck-generation topics whatever the model said (the model can only make the decision SAFER)."""
        text = str(raw or "").strip()
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
        start, end = text.find("{"), text.rfind("}")
        if start < 0 or end <= start:
            return None
        try:
            data = json.loads(text[start:end + 1])
        except ValueError:
            return None
        if not isinstance(data, dict) or data.get("category") not in cls.TRIAGE_CATEGORIES or not isinstance(data.get("needs_human"), bool):
            return None
        reply = " ".join(str(data.get("suggested_reply") or "").split())[:1200]
        needs = data["needs_human"] or has_job or data["category"] in ("billing", "bug") or bool(cls.MONEY_WORDS.search(ticket_text or ""))
        if data["category"] == "spam":
            reply = ""
        return {"category": data["category"], "needs_human": needs, "suggested_reply": reply}

    async def triage_ticket(self, rid):
        """Background: classify a new ticket with the cheap text model, store the verdict and the draft; send the first reply by itself
        only when the admin switch is ON and a human is not needed. Never raises, never blocks the user's request."""
        triager = getattr(self, "triager", None)
        if triager is None:
            return None
        try:
            ticket = await self.db.get_support_request(rid)
            if ticket is None or ticket["kind"] in ("term_request",):
                return None
            facts = ""
            job = await self.db.support_job(ticket.get("job_id")) if ticket.get("job_id") else None
            if job:
                facts = f"Задача: модель {mc_title(job['model_slot'])}, статус {job['status']}, стоимость {int((job.get('reserved_paid') or 0) + (job.get('reserved_bonus') or 0))} монеток."
            elif ticket.get("model_slot"):
                facts = f"Модель: {mc_title(ticket['model_slot'])}."
            prompt = f"Тип обращения: {ticket['kind']}\n{facts}\nТекст пользователя: {ticket['text'][:600]}"
            verdict = self.parse_triage(await triager(self.TRIAGE_SYSTEM, prompt), ticket["text"], has_job=job is not None)
            if verdict is None:
                return None
            await self.db.save_ai_triage(rid, verdict["category"], verdict["needs_human"], verdict["suggested_reply"])
            auto = (await self.db.get_settings("support_auto_reply")).get("support_auto_reply") == "1"
            if auto and not verdict["needs_human"] and verdict["category"] in ("howto", "feedback") and verdict["suggested_reply"] and ticket["user_id"] is not None:
                await self.deliver_support_reply(rid, verdict["suggested_reply"], author="ai", status="auto")
            return verdict
        except Exception:
            log.warning("support triage failed", exc_info=True)
            return None

    # ----------------------------------------------------------------- admin: spend limits and provider budget
    async def admin_limits_get(self, request):
        uid, denied = await self.admin_gate(request, False)
        if denied:
            return denied
        conf = await self.db.get_settings("limit_disabled", "hourly_limit", "limit_topup_rub", "daily_provider_budget_usd")
        base = self.guard.user_cr_per_hour if self.guard is not None else 5000
        return web.json_response({"ok": True, "hourly_limit": int(conf.get("hourly_limit") or base), "limit_disabled": conf.get("limit_disabled") == "1",
                                  "topup_rub": float(conf.get("limit_topup_rub") or 499),
                                  "daily_budget_usd": float(conf.get("daily_provider_budget_usd") or os.getenv("DAILY_PROVIDER_BUDGET_USD", "0") or 0)},
                                 headers={"Cache-Control": "no-store"})

    async def admin_limits_set(self, request):
        uid, denied = await self.admin_gate(request, True)
        if denied:
            return denied
        try:
            body = await request.json()
            if not isinstance(body, dict):
                raise ValueError
            if "hourly_limit" in body:
                v = int(body["hourly_limit"])
                if not 100 <= v <= 10_000_000:
                    raise ValueError
                await self.db.set_setting("hourly_limit", v)
            if "topup_rub" in body:
                v = float(body["topup_rub"])
                if not 0 <= v <= 10_000_000:
                    raise ValueError
                await self.db.set_setting("limit_topup_rub", v)
            if "limit_disabled" in body:
                await self.db.set_setting("limit_disabled", "1" if body["limit_disabled"] is True else "0")
            if "daily_budget_usd" in body:
                v = float(body["daily_budget_usd"])
                if not 0 <= v <= 1_000_000:
                    raise ValueError
                await self.db.set_setting("daily_provider_budget_usd", v)
            if body.get("exempt_user") not in (None, ""):
                target = parse_account(body["exempt_user"])
                if target is None:
                    raise ValueError
                await self.db.exempt_user(target, uid, on=body.get("exempt_on", True) is not False)
        except (ValueError, TypeError, OverflowError):
            return web.json_response({"ok": False, "error": "Некорректное значение."}, status=400)
        await self.db.audit(uid, "limits_changed", "limits", {k: v for k, v in body.items() if k != "exempt_user"})
        return await self.admin_limits_get(request)

    # ----------------------------------------------------------------- admin: live price reconciliation (Tokenomics V2.1)
    DRIFT_PCT = 5   # a credit price that differs by this many percent (or more) from the live recalculation is highlighted

    async def pricing_table(self, snap):
        """One row per sellable model: the current DB price (API USD + credits) against the live-recalculated one, the price SOURCE badge
        (matched live row of the model's primary provider, or the catalog fallback) and the provider-discount state."""
        cbr = Decimal(str(snap.get("cbr_usd") or "0")) or await get_usd_rub()
        catalog, media = await openrouter_pricing.get_catalog(), await openrouter_pricing.get_media_catalog()
        rows = []
        for spec in mc.CATALOG:
            cur = await mc.quote(spec, catalog, cbr, media)
            live_usd, live_credits = None, None
            provider = provider_prices.primary_provider(spec)
            if spec.kind == "text":
                rates = provider_prices.live_text_rates(spec, snap)
                if rates:
                    live_usd = pricing.start_cost_usd(rates) + spec.request_usd
                    live_credits = pricing.text_price(live_usd, cbr, spec.category)
                matched = rates is not None
            else:
                match = provider_prices.live_match(spec, snap)
                matched, live_usd = match["matched"], match["usd"]
                if live_usd is None and spec.kind == "voice":   # per-1000-character tariff of fal.ai (the reference price of the slot)
                    live_usd = provider_prices.benchmark(spec, snap).get(provider + "_usd")
                    matched = live_usd is not None
                if live_usd is not None:
                    live_usd += pricing.ref_surcharge_usd(spec.ref_input_usd, 0)
                    live_credits = pricing.fixed_price(live_usd, cbr, spec.category)
            label = provider_prices.SOURCE_LABEL[provider]
            promo = provider_prices.promo_info(spec.key)
            no_fal_key = provider == "fal" and not matched and not os.getenv("FAL_KEY", "").strip()
            fallback_label = "🟡 Fallback (нет FAL_KEY)" if no_fal_key else "🟡 Fallback (slug не найден)"
            row = {"key": spec.key, "name": spec.title + (f" · {spec.duration}с · {spec.res_label}" if spec.kind == "video" else ""),
                   "providers": provider_prices.provider_options(spec), "kie_id": kie_client.media_routes().get(spec.key) or "",
                   "kie_editable": (spec.kind in ("image", "video") or spec.key == "edit_upscale") and spec.provider != "suno",
                   "tier_hidden": bool(spec.res_usd) and not mc.tier_route_ready(spec), "price_pinned": provider_prices.price_pin(spec.key),
                   "pin_active": bool(provider_prices.price_pin(spec.key)) and (live_credits is None or provider_prices.price_pin(spec.key) > live_credits),
                   "provider_id": provider, "provider_default": provider_prices.default_provider(spec),
                   "provider_pinned": provider_prices.provider_override(spec.key) == provider, "category": spec.category,
                   "chain": self.chain_of(spec), "chain_label": " → ".join(provider_registry.PROVIDERS[p].label for p in self.chain_of(spec)),
                   "provider": label, "db_usd": float(cur.api_usd), "db_credits": cur.credits,
                   "live_usd": None, "live_credits": None, "drift_pct": None, "drift": False,
                   "source": "live" if matched else "fallback", "source_label": f"🟢 API Live ({label})" if matched else fallback_label,
                   "slug": spec.model, "promo_pct": promo["pct"] if promo else 0, "promo_active": bool(promo and promo["active"]),
                   "old_credits": cur.old_credits}
            if promo:   # the price a customer pays without / with the promo
                f = provider_prices.base_factor(spec.key) if promo["active"] else Decimal(1)
                row["promo_credits"] = cur.credits if promo["active"] else await self.promo_price(spec, cur, cbr, promo)
                row["standard_credits"] = cur.old_credits if promo["active"] and cur.old_credits else cur.credits
            if live_usd is not None:
                drift = (live_credits - cur.credits) / cur.credits * 100 if cur.credits else 0
                row.update(live_usd=float(live_usd), live_credits=live_credits, drift_pct=round(drift, 1), drift=abs(drift) >= self.DRIFT_PCT)
            row.update(self.compare_fields(spec, snap, provider, live_usd if live_usd is not None else cur.api_usd))
            rows.append(row)
        return rows

    @staticmethod
    def chain_of(spec):
        """Provider links of a model, primary first: text = the usable text chain; media = the admin chain, else the active provider + the other available ones."""
        if spec.kind == "text":
            return mc.text_chain(spec)
        active = provider_prices.primary_provider(spec)
        wanted = provider_prices.provider_chain(spec.key) or []
        links = [p for p in wanted if p in provider_prices.available_providers(spec)]
        return links or [active] + [p for p in provider_prices.available_providers(spec) if p != active]

    async def admin_model_chain(self, request):
        """POST /api/admin/models/{model_key}/chain {chain: [provider, ...]}: the explicit primary -> fallback order of one model (empty = default).
        Only providers that are configured (key present) and valid for the model are accepted; `provider_overrides` keeps working without a chain."""
        uid, denied = await self.admin_gate(request, True)
        if denied:
            return denied
        key = request.match_info.get("model_key", "")
        spec = mc.ALL.get(key)
        try:
            body = await request.json()
            chain = body.get("chain", []) if isinstance(body, dict) else None
            if spec is None or spec.kind not in ("text", "image", "video") or not isinstance(chain, list) or len(chain) > 6 \
                    or any(p not in provider_registry.PROVIDERS for p in chain) or len(set(chain)) != len(chain):
                raise ValueError
            allowed = set(provider_registry.ORDER) if spec.kind == "text" else set(provider_prices.available_providers(spec))
            if any(not provider_registry.enabled(p) or p not in allowed for p in chain):
                return web.json_response({"ok": False, "error": "Провайдер не настроен (нет ключа) или не подходит для этой модели."}, status=409)
        except (ValueError, TypeError):
            return web.json_response({"ok": False, "error": "Некорректный запрос."}, status=400)
        await provider_prices.save_chain(self.db, key, chain)
        await self.db.audit(uid, "model_chain", key, {"chain": chain})
        return web.json_response(await self.pricing_payload(await provider_prices.fetch_live_provider_prices()), headers={"Cache-Control": "no-store"})

    @staticmethod
    def compare_fields(spec, snap, provider, active_fallback):
        """openrouter_usd / fal_usd / kie_usd of one base unit, the cheapest provider and the saving against the ACTIVE provider
        (the one that serves the model and drives the margin): `savings_pct` > 0 only when another provider is cheaper."""
        got = provider_prices.benchmark(spec, snap)
        usd = {k: (float(v) if v is not None else None) for k, v in got.items()}
        known = {p: usd[p + "_usd"] for p in provider_prices.COMPARE_PROVIDERS if usd[p + "_usd"] is not None}
        active = usd.get(provider + "_usd")
        if active is None and active_fallback is not None:
            active = float(active_fallback)
        if usd.get(provider + "_usd") is None and active_fallback is not None:
            usd[provider + "_usd"] = float(active_fallback)   # the provider that really serves the model always shows its price
            known[provider] = usd[provider + "_usd"]
        cheapest = min(known, key=known.get) if known else None
        savings = None
        if cheapest and active and known[cheapest] < active:
            savings = round((active - known[cheapest]) / active * 100, 1)
        return {**usd, "cheapest": cheapest, "savings_pct": savings}

    @staticmethod
    async def promo_price(spec, cur, cbr, promo):
        """Credits a published promo WOULD charge (the live-price credits of a detected but still hidden discount)."""
        ratio = promo["live"] / promo["base"]
        if spec.kind == "text":
            rates = (cur.rates[0] * ratio, cur.rates[1] * ratio) if cur.rates else None
            return pricing.text_price(pricing.start_cost_usd(rates) + cur.extra_usd * ratio, cbr, spec.category) if rates else cur.credits
        return pricing.fixed_price(cur.api_usd * ratio, cbr, spec.category)

    async def fallback_counter(self):
        """Jobs served by a fallback link in 24 h; a statistics failure never breaks the price screen."""
        try:
            return await self.db.fallback_stats(24)
        except Exception:
            log.warning("fallback counter unavailable", exc_info=True)
            return {"total": 0, "by_provider": {}}

    async def pricing_payload(self, snap):
        return {"ok": True, "cbr_usd": float(snap.get("cbr_usd") or 0), "synced_at": snap.get("synced_at"), "errors": snap.get("errors") or [],
                "credit_rub": float(pricing.NET_RUB_PER_CREDIT), "rows": await self.pricing_table(snap),
                "providers": provider_registry.status(), "fallbacks": await self.fallback_counter(),
                "auto_promo": (await self.db.get_settings("auto_promo")).get("auto_promo") == "1"}

    async def price_experiment_payload(self):
        exp = price_experiments.current()
        stats = await self.db.price_experiment_stats(exp["id"]) if exp else {}
        eligible = [{"key": s.key, "name": s.title, "kie": price_experiments.serves_kie(s, tier=True)} for s in mc.CATALOG if s.kind == "image"]
        return {"ok": True, "experiment": None if not exp else {"id": exp["id"], "active": exp["active"], "keys": exp["keys"],
                                                                 "arms": {a: str(m) for a, m in exp["arms"].items()}},
                "stats": stats, "models": eligible, "defaults": price_experiments.DEFAULT_ARMS}

    async def admin_price_experiment(self, request):
        """GET /api/admin/price-experiment: the cohort price test + per-arm exposure / conversion / revenue. POST {id, active, keys, arms?}: save it
        (arms are target margins 0.40..0.90, default A 0.68 / B 0.75 / C 0.80; only Kie-served image models take part). POST {delete: true} clears it."""
        post = request.method == "POST"
        uid, denied = await self.admin_gate(request, post)
        if denied:
            return denied
        if post:
            try:
                body = await request.json()
                if not isinstance(body, dict):
                    raise ValueError
                if body.get("delete") is True:
                    await price_experiments.save(self.db, None)
                    await self.db.audit(uid, "price_experiment", "delete", {})
                else:
                    exp = price_experiments.parse(body)
                    if any(mc.ALL.get(k) is None or mc.ALL[k].kind != "image" for k in exp["keys"]):
                        raise ValueError("only image models take part")
                    await price_experiments.save(self.db, exp)
                    await self.db.audit(uid, "price_experiment", exp["id"], {"active": exp["active"], "keys": exp["keys"], "arms": {a: str(m) for a, m in exp["arms"].items()}})
            except (ValueError, TypeError):
                return web.json_response({"ok": False, "error": "Некорректный запрос."}, status=400)
        return web.json_response(await self.price_experiment_payload(), headers={"Cache-Control": "no-store"})

    async def admin_pricing(self, request):
        """GET /api/admin/pricing: CBR rate, last sync time and the reconciliation table (cached snapshot, no provider calls when fresh)."""
        uid, denied = await self.admin_gate(request, False)
        if denied:
            return denied
        return web.json_response(await self.pricing_payload(await provider_prices.fetch_live_provider_prices()), headers={"Cache-Control": "no-store"})

    async def admin_pricing_sync(self, request):
        """POST /api/admin/pricing/sync: re-read the CBR rate and the OpenRouter / fal.ai / Kie.ai tariffs now (CSRF-checked admin write)."""
        uid, denied = await self.admin_gate(request, True)
        if denied:
            return denied
        snap = await provider_prices.fetch_live_provider_prices(force=True)
        await provider_prices.refresh_promos(self.db, snap)
        await self.db.audit(uid, "pricing_sync", "pricing", {"cbr_usd": snap.get("cbr_usd"), "errors": snap.get("errors") or []})
        return web.json_response(await self.pricing_payload(snap), headers={"Cache-Control": "no-store"})

    async def admin_competitors(self, request):
        """GET /api/admin/competitors: scrape status + manual benchmarks. POST {source, model_key, price_rub}: save a manual Syntx AI / 24AI /
        GPTunneL price (RUB per image, or per second for video; 0 is rejected)."""
        post = request.method == "POST"
        uid, denied = await self.admin_gate(request, post)
        if denied:
            return denied
        if post:
            try:
                body = await request.json()
                source, key = str(body.get("source") or ""), str(body.get("model_key") or "")
                price, spec = Decimal(str(body.get("price_rub"))), mc.ALL.get(key)
                if source not in competitor_prices.SOURCES or spec is None or spec.kind not in ("image", "video") or not price.is_finite() or not 0 < price < 100000:
                    raise ValueError
            except (ValueError, TypeError, ArithmeticError):
                return web.json_response({"ok": False, "error": "Некорректный запрос."}, status=400)
            await self.db.competitor_manual_set(source, key, "sec" if spec.kind == "video" else "image", price, "admin")
            await self.db.audit(uid, "competitor_manual", key, {"source": source, "price_rub": str(price)})
        raw = (await self.db.get_settings(competitor_prices.LAST_SCRAPE)).get(competitor_prices.LAST_SCRAPE)
        try:
            last = json.loads(raw) if raw else None
        except ValueError:
            last = None
        return web.json_response({"ok": True, "sources": competitor_prices.SOURCES, "last_scrape": last}, headers={"Cache-Control": "no-store"})

    async def admin_competitors_scrape(self, request):
        """POST /api/admin/competitors/scrape: read the GPTunneL / 24AI / ProxyAPI price pages now (at most once a minute)."""
        uid, denied = await self.admin_gate(request, True)
        if denied:
            return denied
        if time.time() - competitor_prices._last_manual_scrape[0] < competitor_prices.SCRAPE_COOLDOWN:
            return web.json_response({"ok": False, "error": "Подождите минуту между запусками."}, status=429)
        competitor_prices._last_manual_scrape[0] = time.time()
        summary = await competitor_prices.scrape(self.db, await get_usd_rub())
        await self.db.audit(uid, "competitor_scrape", "gptunnel", {"stored": summary["stored"], "errors": summary["errors"]})
        return web.json_response({"ok": True, "last_scrape": summary}, headers={"Cache-Control": "no-store"})

    async def admin_pricing_recommend(self, request):
        """GET /api/admin/pricing/recommend?cac=&undercut=&orders_per_payer=: advisory table, changes nothing."""
        uid, denied = await self.admin_gate(request, False)
        if denied:
            return denied
        try:
            q = request.query
            cac, undercut = Decimal(q.get("cac") or 0), Decimal(q.get("undercut") or 0)
            opp = Decimal(q["orders_per_payer"]) if q.get("orders_per_payer") else None
            if not (0 <= cac <= 1000000 and -50 <= undercut <= 50 and (opp is None or 0 < opp <= 100)):
                raise ValueError
        except (ValueError, ArithmeticError):
            return web.json_response({"ok": False, "error": "Некорректные параметры."}, status=400)
        data = await competitor_prices.advisor(self.db, await get_usd_rub(), cac=cac, undercut=undercut, orders_per_payer=opp)
        return web.json_response(data, headers={"Cache-Control": "no-store"})

    async def admin_pricing_apply(self, request):
        """POST /api/admin/pricing/apply {items: [{key, credits}]}: apply the admin-selected (recommended or hand-edited) coin prices after the
        margin check; a raise becomes a price pin, a cut a target margin. Never automatic."""
        uid, denied = await self.admin_gate(request, True)
        if denied:
            return denied
        try:
            items = (await request.json()).get("items")
            if not isinstance(items, list) or not items or not all(isinstance(i, dict) for i in items):
                raise ValueError
        except (ValueError, AttributeError):
            return web.json_response({"ok": False, "error": "Некорректный запрос."}, status=400)
        results = await competitor_prices.apply_prices(self.db, uid, items, await get_usd_rub())
        return web.json_response({"ok": True, "results": results}, headers={"Cache-Control": "no-store"})

    async def admin_price_history(self, request):
        """GET /api/admin/pricing/history?key=: the last price changes of ONE model from the audit journal (read-only)."""
        uid, denied = await self.admin_gate(request, False)
        if denied:
            return denied
        key = request.query.get("key", "")
        if key not in mc.ALL:
            return web.json_response({"ok": False, "error": "Некорректный запрос."}, status=400)
        rows = await self.db.price_history(key, 5)
        items = []
        for i, r in enumerate(rows):
            d = r["details"] if isinstance(r["details"], dict) else {}
            items.append({"id": int(r["id"]), "admin_id": r["admin_id"], "action": r["action"], "at": r["created_at"].isoformat(), "mode": d.get("mode"),
                          "credits": d.get("credits"), "before": d.get("before") if isinstance(d.get("before"), dict) else None,
                          "can_undo": i == 0 and isinstance(d.get("before"), dict)})
        return web.json_response({"ok": True, "key": key, "items": items}, headers={"Cache-Control": "no-store"})

    async def admin_price_revert(self, request):
        """POST /api/admin/pricing/revert {key, audit_id}: undo the latest audited price change of ONE model (floor-checked, audited)."""
        uid, denied = await self.admin_gate(request, True)
        if denied:
            return denied
        try:
            body = await request.json()
            key, audit_id = str(body["key"]), int(body["audit_id"])
            if key not in mc.ALL or audit_id <= 0:
                raise ValueError
        except (ValueError, TypeError, KeyError):
            return web.json_response({"ok": False, "error": "Некорректный запрос."}, status=400)
        result = await competitor_prices.revert_price(self.db, uid, key, audit_id, await get_usd_rub())
        return web.json_response(result, status=200 if result["ok"] else 409, headers={"Cache-Control": "no-store"})

    async def provider_switch_preview(self, spec, provider, snap):
        """What switching ONE slot to `provider` does to the coin price: the current price (a kept pin included) against the price that the
        new provider's live USD + the category margin give. `recalc` needs a matched live USD; `keep` must not leave a price below the
        recalculated one (that would sell under the target margin)."""
        cbr = Decimal(str(snap.get("cbr_usd") or "0")) or await get_usd_rub()
        cur = await mc.quote(spec, await openrouter_pricing.get_catalog(), cbr, await openrouter_pricing.get_media_catalog())
        match = provider_prices.live_match(spec, snap, provider=provider)
        new_credits = new_usd = None
        if match["matched"] and match["usd"] is not None:
            new_usd = match["usd"] + pricing.ref_surcharge_usd(spec.ref_input_usd, 0)
            new_credits = pricing.fixed_price(new_usd, cbr, spec.category)
        return {"provider": provider, "current_credits": cur.credits, "current_usd": float(cur.api_usd),
                "new_credits": new_credits, "new_usd": float(new_usd) if new_usd is not None else None,
                "recalc_allowed": new_credits is not None,
                "keep_allowed": new_credits is None or cur.credits >= new_credits,
                "pinned": provider_prices.price_pin(spec.key)}

    async def admin_model_provider(self, request):
        """POST /api/admin/models/{model_key}/provider {provider, price_mode?, preview?}: switch the provider that serves ONE model (persisted in
        app_settings, no restart). Only providers with a configured key AND a real runtime route are accepted; the default provider clears the
        override. `preview: true` only returns the price consequences. `price_mode`: `recalc` = the coin price follows the new provider's live USD +
        the target margin (the pin is cleared); `keep` = the current coin price stays as a floor (refused when it is below the recalculated one)."""
        uid, denied = await self.admin_gate(request, True)
        if denied:
            return denied
        key = request.match_info.get("model_key", "")
        spec = mc.ALL.get(key)
        try:
            body = await request.json()
            body = body if isinstance(body, dict) else {}
            provider, mode, preview = body.get("provider"), body.get("price_mode", "recalc"), body.get("preview") is True
            if spec is None or spec.kind in ("edit", "voice", "text") or provider not in provider_prices.SOURCE_LABEL or mode not in ("recalc", "keep"):
                raise ValueError
        except (ValueError, TypeError):
            return web.json_response({"ok": False, "error": "Некорректный запрос."}, status=400)
        option = next((o for o in provider_prices.provider_options(spec) if o["id"] == provider), None)
        if option is None or not option["selectable"] or provider not in provider_prices.available_providers(spec):
            why = f" ({option['note']})" if option and option["note"] else ""
            return web.json_response({"ok": False, "error": f"Провайдер недоступен для этой модели{why}."}, status=409)
        snap = await provider_prices.fetch_live_provider_prices()
        info = await self.provider_switch_preview(spec, provider, snap)
        if preview:
            return web.json_response({"ok": True, "preview": info}, headers={"Cache-Control": "no-store"})
        if mode == "recalc" and not info["recalc_allowed"]:
            return web.json_response({"ok": False, "error": "У выбранного провайдера нет живой цены: пересчёт невозможен. Оставьте текущую цену."}, status=409)
        if mode == "keep" and not info["keep_allowed"]:
            return web.json_response({"ok": False, "error": "Текущая цена ниже расчётной для этого провайдера: она не обеспечит целевую маржу. Выберите пересчёт."}, status=409)
        await provider_prices.save_override(self.db, key, None if provider == provider_prices.default_provider(spec) else provider)
        await provider_prices.save_pin(self.db, key, info["current_credits"] if mode == "keep" else None)
        await self.db.audit(uid, "model_provider", key, {"provider": provider, "price_mode": mode, "credits_before": info["current_credits"],
                                                         "credits_recalc": info["new_credits"]})
        snap = await provider_prices.fetch_live_provider_prices()
        return web.json_response(await self.pricing_payload(snap), headers={"Cache-Control": "no-store"})

    async def admin_kie_routes(self, request):
        """POST /api/admin/pricing/kie-routes: the Kie.ai runtime routes of image / video slots, stored in app_settings (no restart, no env edit).
        {key, kie_id}: set ONE slot's Kie model id (empty = remove the DB route). {enable_all: true, ids?: {key: kie_id}}: persist every route that
        is already known (env KIE_MEDIA_MODELS or the DB) plus the admin-supplied ids, so every such slot gets a working Kie option. Ids are never
        guessed: the Kie price-list names are not API ids. Prices and the active provider are NOT changed here (that is the per-model select)."""
        uid, denied = await self.admin_gate(request, True)
        if denied:
            return denied
        eligible = {s.key for s in mc.CATALOG if (s.kind in ("image", "video") or s.key == "edit_upscale") and s.provider != "suno"}
        valid = lambda v: isinstance(v, str) and kie_client.MODEL_ID.fullmatch(v) is not None
        try:
            body = await request.json()
            if not isinstance(body, dict):
                raise ValueError
            routes = kie_client.db_routes()
            if body.get("enable_all") is True:
                ids = body.get("ids", {})
                if not isinstance(ids, dict) or any(k not in eligible or not valid(v) for k, v in ids.items()):
                    raise ValueError
                known = {k: v for k, v in kie_client.configured_routes().items() if k in eligible}
                routes = {**routes, **known, **ids}
                action = {"enable_all": True, "count": len(routes)}
            else:
                key, kie_id = body.get("key"), body.get("kie_id", "")
                if key not in eligible or not isinstance(kie_id, str) or (kie_id and not valid(kie_id)):
                    raise ValueError
                if kie_id:
                    routes[key] = kie_id
                else:
                    routes.pop(key, None)
                action = {"key": key, "kie_id": kie_id}
        except (ValueError, TypeError):
            return web.json_response({"ok": False, "error": "Некорректный запрос."}, status=400)
        await provider_prices.save_kie_routes(self.db, routes)
        await self.db.audit(uid, "kie_routes", "kie_media_models", action)
        snap = await provider_prices.fetch_live_provider_prices()
        return web.json_response(await self.pricing_payload(snap), headers={"Cache-Control": "no-store"})

    async def admin_photo_edit(self, request):
        """GET /api/admin/photo-edit: the photo editor's tiers; POST {enabled: [tier, ...], default: tier} saves them in app_settings (no restart)."""
        uid, denied = await self.admin_gate(request, request.method == "POST")
        if denied:
            return denied
        if request.method == "POST":
            try:
                body = await request.json()
                enabled, default = body.get("enabled"), body.get("default")
                if (not isinstance(body, dict) or not isinstance(enabled, list) or not enabled or any(t not in mc.EDIT_TIERS for t in enabled)
                        or default not in enabled):
                    raise ValueError
            except (ValueError, TypeError, AttributeError):
                return web.json_response({"ok": False, "error": "Выберите хотя бы одну модель и модель по умолчанию среди включённых."}, status=400)
            await provider_prices.save_edit_models(self.db, {"enabled": list(dict.fromkeys(enabled)), "default": default})
            await self.db.audit(uid, "photo_edit_models", "photo_edit_models", {"enabled": enabled, "default": default})
        return web.json_response({"ok": True, **mc.edit_conf()}, headers={"Cache-Control": "no-store"})

    async def admin_promo_toggle(self, request):
        """POST /api/admin/pricing/promo {key, active} publishes / hides the provider-discount promo of ONE model;
        {auto: bool} flips the global «Авто-активация скидок провайдеров» switch."""
        uid, denied = await self.admin_gate(request, True)
        if denied:
            return denied
        try:
            body = await request.json()
            if not isinstance(body, dict):
                raise ValueError
            if "auto" in body:
                on = body["auto"] is True
                await self.db.set_setting("auto_promo", "1" if on else "0")
                await self.db.audit(uid, "promo_auto", "auto_promo", {"on": on})
            if "key" in body:
                key = str(body["key"])
                if key not in mc.ALL or not isinstance(body.get("active"), bool):
                    raise ValueError
                if not await self.db.set_promo_active(key, body["active"]):
                    return web.json_response({"ok": False, "error": "У модели нет активной скидки провайдера."}, status=404)
                await self.db.audit(uid, "promo_toggle", key, {"active": body["active"]})
                await provider_prices.refresh_promos(self.db)
        except (ValueError, TypeError):
            return web.json_response({"ok": False, "error": "Некорректный запрос."}, status=400)
        snap = await provider_prices.fetch_live_provider_prices()
        return web.json_response(await self.pricing_payload(snap), headers={"Cache-Control": "no-store"})

    async def admin_price_unpin(self, request):
        """POST /api/admin/pricing/unpin {key}: remove the kept-price pin of ONE model (the price then follows the live tariff + the target margin)."""
        uid, denied = await self.admin_gate(request, True)
        if denied:
            return denied
        try:
            body = await request.json()
            key = str(body["key"]) if isinstance(body, dict) else ""
            if key not in mc.ALL:
                raise ValueError
        except (ValueError, TypeError, KeyError):
            return web.json_response({"ok": False, "error": "Некорректный запрос."}, status=400)
        before = provider_prices.price_pin(key)
        if before is None:
            return web.json_response({"ok": False, "error": "У модели нет зафиксированной цены."}, status=404)
        await provider_prices.save_pin(self.db, key, None)
        await self.db.audit(uid, "price_unpin", key, {"pin": before, "before": {"pin": before, "margin": str(provider_prices.price_margin(key) or "")}})
        snap = await provider_prices.fetch_live_provider_prices()
        return web.json_response(await self.pricing_payload(snap), headers={"Cache-Control": "no-store"})

    # ----------------------------------------------------------------- admin: provider spend and margin
    async def admin_finance(self, request):
        uid, denied = await self.admin_gate(request, False)
        if denied:
            return denied
        summary = await self.daily_report_data(dt.datetime.now(MSK))
        total = await self.db.day_totals(dt.datetime(2020, 1, 1, tzinfo=dt.timezone.utc), dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=1))
        sums = self.provider_sums(total["models"])
        extra = {}
        try:
            extra = await self.finance_charts()
        except Exception:
            log.warning("finance charts are unavailable", exc_info=True)
        return web.json_response({"ok": True, "today": summary, "all_time": {**sums, "spent_credits": total["spent_credits"],
                                  "margin_usd": round(total["spent_credits"] * float(pricing.NET_RUB_PER_CREDIT) / float(await get_usd_rub()) - sums["total_usd"], 4)}, **extra},
                                 headers={"Cache-Control": "no-store"})

    async def admin_margin_audit(self, request):
        """Rolling nominal margin of settled requests; no balance writes."""
        uid, denied = await self.admin_gate(request, False)
        if denied:
            return denied
        window = request.query.get("window", "1h")
        only = request.query.get("only_anomalies", "1")
        headers = {"Cache-Control": "private, no-store"}
        if (window not in ("1h", "24h") or only not in ("0", "1")
                or set(request.query) - {"window", "only_anomalies"}
                or any(len(request.query.getall(k)) != 1 for k in request.query)):
            return web.json_response({"ok": False, "error": "Период: 1h или 24h; only_anomalies: 0 или 1."},
                                     status=400, headers=headers)
        guard = getattr(self, "guard", None)
        # Reuse the existing sliding-window limiter, with a separate per-admin
        # key so refreshing reports never consumes a generation's IP quota.
        if guard is not None and not guard.ip_allowed(f"admin-margin:{uid}"):
            return web.json_response({"ok": False, "error": "Слишком много запросов. Повторите позже."},
                                     status=429, headers={**headers, "Retry-After": "60"})
        end = dt.datetime.now(dt.timezone.utc)
        start = end - dt.timedelta(hours=1 if window == "1h" else 24)
        try:
            data = await self.db.margin_audit(start, end, await get_usd_rub(), only_anomalies=only == "1")
        except Exception:
            log.warning("margin audit unavailable", exc_info=True)
            return web.json_response({"ok": False, "error": "Статистика маржи временно недоступна."},
                                     status=503, headers=headers)
        return web.json_response({"ok": True, "window": window, "only_anomalies": only == "1",
                                  "from": start.isoformat(), "to": end.isoformat(), **data}, headers=headers)

    async def admin_provider_balances(self, request):
        """Live provider balances (cached; ?refresh=1 forces a re-read, rate-limited). Read-only."""
        uid, denied = await self.admin_gate(request, False)
        if denied:
            return denied
        headers = {"Cache-Control": "private, no-store"}
        guard = getattr(self, "guard", None)
        if guard is not None and not guard.ip_allowed(f"admin-balances:{uid}"):
            return web.json_response({"ok": False, "error": "Слишком много запросов. Повторите позже."},
                                     status=429, headers={**headers, "Retry-After": "60"})
        try:
            rows = await provider_balances.snapshot(force=request.query.get("refresh") == "1")
        except Exception:
            log.warning("provider balances unavailable", exc_info=True)
            return web.json_response({"ok": False, "error": "Балансы временно недоступны."}, status=503, headers=headers)
        return web.json_response({"ok": True, "providers": rows}, headers=headers)

    async def admin_finance_csv(self, request):
        """GET /api/admin/finance-report.csv?from=YYYY-MM-DD&to=YYYY-MM-DD (default: last 30 Moscow days, at most 366): per day revenue (RUB),
        coins spent, provider USD / RUB at the CBR rate, estimated margin, then a per-model summary. UTF-8 with BOM for Excel."""
        uid, denied = await self.admin_gate(request, False)
        if denied:
            return denied
        import csv
        import io
        today = dt.datetime.now(MSK).replace(hour=0, minute=0, second=0, microsecond=0)
        try:
            end = dt.datetime.strptime(request.query["to"], "%Y-%m-%d").replace(tzinfo=MSK) if request.query.get("to") else today
            start = dt.datetime.strptime(request.query["from"], "%Y-%m-%d").replace(tzinfo=MSK) if request.query.get("from") else end - dt.timedelta(days=29)
        except ValueError:
            return web.json_response({"ok": False, "error": "Некорректная дата."}, status=400)
        if start > end or (end - start).days > 365:
            return web.json_response({"ok": False, "error": "Период: от 1 до 366 дней."}, status=400)
        rate = float(await get_usd_rub())
        rows = await self.db.finance_rows(start, end + dt.timedelta(days=1))
        names = {}
        for spec in mc.CATALOG:
            names.setdefault(spec.model, spec.title)
        days, models = {}, {}
        for day, model, usd, credits in rows:
            d = days.setdefault(day, {"or": 0.0, "fal": 0.0, "kie": 0.0, "credits": 0})
            d[{"fal": "fal", "kie": "kie"}.get(self.provider_of(model), "or")] += usd
            d["credits"] += credits
            m = models.setdefault(model, {"usd": 0.0, "credits": 0})
            m["usd"] += usd
            m["credits"] += credits

        def cell(value):  # spreadsheet formula injection guard for text from the catalog / provider
            value = str(value)
            return "'" + value if value and value[0] in "=+-@\t\r" else value
        out = io.StringIO()
        w = csv.writer(out, delimiter=";", lineterminator="\r\n")
        w.writerow(["Дата", "Выручка, ₽", "Списано монеток", "OpenRouter, $", "fal.ai, $", "Kie.ai, $", "Расходы всего, $", "Расходы всего, ₽", "Маржа, ₽", "Курс ЦБ USD/RUB"])
        n = (end - start).days + 1
        for i in range(n):
            day = (start + dt.timedelta(days=i)).date()
            d = days.get(day, {"or": 0.0, "fal": 0.0, "kie": 0.0, "credits": 0})
            revenue = pricing.credits_to_rub(d["credits"])
            cost_usd = d["or"] + d["fal"] + d["kie"]
            w.writerow([day.isoformat(), f"{revenue:.2f}", d["credits"], f"{d['or']:.4f}", f"{d['fal']:.4f}", f"{d['kie']:.4f}", f"{cost_usd:.4f}", f"{cost_usd * rate:.2f}",
                        f"{revenue - cost_usd * rate:.2f}", f"{rate:.4f}"])
        w.writerow([])
        w.writerow(["Модель", "Провайдер", "Списано монеток", "Расходы, $", "Расходы, ₽"])
        for model, v in sorted(models.items(), key=lambda x: -x[1]["usd"]):
            w.writerow([cell(names.get(model) or model), {"fal": "fal.ai", "kie": "Kie.ai"}.get(self.provider_of(model), "OpenRouter"), v["credits"], f"{v['usd']:.4f}", f"{v['usd'] * rate:.2f}"])
        w.writerow([])
        w.writerow(["Выручка оценочная: 10 монеток = 1 ₽ нетто; расходы по ledger (часть — оценки, не счета провайдеров)."])
        body = "\ufeff" + out.getvalue()
        await self.db.audit(uid, "finance_report_csv", "finance", {"from": start.date().isoformat(), "to": end.date().isoformat()})
        return web.Response(body=body.encode("utf-8"), headers={"Content-Type": "text/csv; charset=utf-8", "Cache-Control": "no-store",
                            "Content-Disposition": f'attachment; filename="gptstudio_finance_{start.date()}_{end.date()}.csv"'})

    SERIES_DAYS, RANK_DAYS, RANK_TOP = 14, 30, 10

    async def finance_charts(self):
        """Chart data for the admin panel: provider USD (OpenRouter / fal.ai) and the estimated margin per day, and the top models by spend.
        Margin = coins spent x 0.10 RUB / CBR rate - provider USD (an estimate: estimated provider costs are not exact invoices)."""
        now = dt.datetime.now(MSK)
        today = now.replace(hour=0, minute=0, second=0, microsecond=0)
        rate = float(await get_usd_rub())
        rows = await self.db.finance_rows(today - dt.timedelta(days=self.RANK_DAYS - 1), today + dt.timedelta(days=1))
        days = {(today - dt.timedelta(days=i)).date(): {"openrouter_usd": 0.0, "fal_usd": 0.0, "kie_usd": 0.0, "spent_credits": 0} for i in range(self.SERIES_DAYS - 1, -1, -1)}
        by_model = {}
        names = {}
        for spec in mc.CATALOG:
            names.setdefault(spec.model, spec.title)
        for day, model, usd, credits in rows:
            if day in days:
                days[day][{"fal": "fal_usd", "kie": "kie_usd"}.get(self.provider_of(model), "openrouter_usd")] += usd
                days[day]["spent_credits"] += credits
            item = by_model.setdefault(model, {"usd": 0.0, "credits": 0})
            item["usd"] += usd
            item["credits"] += credits
        series = []
        for day, v in days.items():
            total = v["openrouter_usd"] + v["fal_usd"] + v["kie_usd"]
            series.append({"day": day.isoformat(), "openrouter_usd": round(v["openrouter_usd"], 4), "fal_usd": round(v["fal_usd"], 4), "kie_usd": round(v["kie_usd"], 4), "total_usd": round(total, 4),
                           "spent_credits": v["spent_credits"], "margin_usd": round(pricing.credits_to_rub(v["spent_credits"]) / rate - total, 4)})
        ranked = sorted(((m, v) for m, v in by_model.items() if m != "—" and (v["usd"] > 0 or v["credits"] > 0)), key=lambda x: (-x[1]["usd"], -x[1]["credits"]))[:self.RANK_TOP]
        models = [{"model": m, "name": names.get(m) or str(m).split("/")[-1], "usd": round(v["usd"], 4), "credits": v["credits"],
                   "provider": self.provider_of(m)} for m, v in ranked]
        return {"series": series, "models": models}

    # ----------------------------------------------------------------- shared helpers
    @staticmethod
    def provider_of(model):
        spec = mc.ALL.get(model)
        if spec is not None and getattr(spec, "provider", "") == "suno":
            return "kie"  # Suno is served through Kie.ai
        if spec is not None and (getattr(spec, "provider", "") == "fal" or getattr(spec, "kind", "") in ("music", "voice")):
            return "fal"
        return "fal" if re.match(r"(fal-ai|kling|blackforestlabs|bytedance)/", str(model or "")) else "openrouter"

    def provider_sums(self, models):
        out = {"openrouter_usd": 0.0, "fal_usd": 0.0, "kie_usd": 0.0, "estimated_usd": 0.0}
        for model, usd, est in models:
            out[{"fal": "fal_usd", "kie": "kie_usd"}.get(self.provider_of(model), "openrouter_usd")] += usd
            out["estimated_usd"] += est
        out["total_usd"] = out["openrouter_usd"] + out["fal_usd"] + out["kie_usd"]
        return {k: round(v, 4) for k, v in out.items()}

    async def daily_report_data(self, now_msk):
        """Totals for the Moscow calendar day of `now_msk`: top-ups, coins spent, provider USD (OpenRouter / fal.ai), estimated margin."""
        start = now_msk.replace(hour=0, minute=0, second=0, microsecond=0)
        totals = await self.db.day_totals(start, start + dt.timedelta(days=1))
        sums = self.provider_sums(totals["models"])
        usd_rub = await get_usd_rub()
        income_rub = totals["topup_stars"] * float(pricing.star_rub_rate(usd_rub))
        revenue_usd = totals["spent_credits"] * float(pricing.NET_RUB_PER_CREDIT) / float(usd_rub)  # a coin is worth 0.10 RUB (pricing.NET_RUB_PER_CREDIT)
        return {"day": start.date().isoformat(), "topup_stars": totals["topup_stars"], "topup_rub": round(income_rub, 2),
                **{k: totals[k] for k in ("yk_count", "yk_rub", "yk_refund_rub") if k in totals}, "spent_credits": totals["spent_credits"], **sums, "margin_usd": round(revenue_usd - sums["total_usd"], 4)}
