"""Telegram support routing. Transport, ticket state and billing are kept separate."""
import asyncio
import logging
import os
import re
import time
from collections import deque
from dataclasses import dataclass

from aiogram import F, Router, types

from support_media import notice_text


log = logging.getLogger(__name__)
FAQ_URL = "https://gptstudioai.ru/#faq"
SUPPORT_EMAIL = "support@gptstudioai.ru"
# Financial and credential-related questions never need a model call.
FINANCIAL = re.compile(r"деньг|возврат|вернит|списал|списан|оплат|плат[её]ж|refund|не пришл|не появил|не начисл|не зачисл|пропал.{0,20}монет|баланс.{0,20}не |карта|chargeback", re.I)
JOB_ISSUE = re.compile(r"завис|генераци.{0,25}(ошиб|не |долг)|не.{0,20}генерир|сбой|failed", re.I)
SECRETS = re.compile(r"(?:\b(?:password|пароль|api[\s_-]*key|токен|token|cvv|cvc|код входа|код подтверждения|одноразовый код)\b)[^\n]*", re.I)
CARD_NUMBER = re.compile(r"(?<!\d)(?:\d[ -]?){12,18}\d(?!\d)")
CLOSED = ("done", "rejected")


def redact(text):
    """Minimize obvious credentials/card numbers before sharing in a private operator group."""
    return CARD_NUMBER.sub("[скрыт номер карты]", SECRETS.sub("[скрыты конфиденциальные данные]", str(text or "")))


@dataclass(frozen=True)
class GroupConfig:
    chat_id: int | None = None
    thread_id: int | None = None

    @classmethod
    def from_env(cls, env=None):
        env = os.environ if env is None else env
        raw = str(env.get("SUPPORT_GROUP_ID", "")).strip()
        thread = str(env.get("SUPPORT_GROUP_THREAD_ID", "")).strip()
        if not raw:
            return cls()
        if not re.fullmatch(r"-[1-9]\d{0,15}", raw) or (thread and not re.fullmatch(r"[1-9]\d{0,9}", thread)):
            log.warning("Invalid support group configuration; using personal admin alerts")
            return cls()
        return cls(int(raw), int(thread) if thread else None)


class SupportSessions:
    """Short-lived conversation state. A persisted 'help' section keeps restarts safe."""
    def __init__(self, ttl=900, limit=5000, clock=time.monotonic):
        self.ttl, self.limit, self.clock = ttl, limit, clock
        self.entries = {}

    def set(self, uid, rid=0, force=False):
        self.clear(uid)
        self.entries[uid] = (self.clock() + self.ttl, int(rid), bool(force))
        while len(self.entries) > self.limit:
            self.entries.pop(next(iter(self.entries)))

    def get(self, uid):
        entry = self.entries.get(uid)
        if entry is None:
            return None
        if entry[0] <= self.clock():
            self.clear(uid)
            return None
        return entry[1:]

    def clear(self, uid):
        self.entries.pop(uid, None)


def card_text(ctx, source, updated=False):
    rid, uid = int(ctx["id"]), ctx.get("user_id")
    lines = [f"💬 {'Дополнение' if updated else 'Обращение'} №{rid}", f"Источник: {source[:40]}"]
    if uid is None:   # a pre-login visitor of the website chat: no account, only the optional contact they typed
        contact = re.sub(r"[\x00-\x1f\x7f]", " ", str(ctx.get("contact_hint") or "")).strip()[:80]
        lines += ["Гость сайта (без входа)", f"Контакт: {contact or 'не указан'}"]
    else:
        lines += [f"ID аккаунта: {int(uid)}", f"Telegram ID: {ctx.get('telegram_id') or 'не привязан'}"]
    username = str(ctx.get("username") or "").lstrip("@")
    if re.fullmatch(r"[A-Za-z0-9_]{1,32}", username):
        lines.append("Пользователь: @" + username)
    balance = ctx.get("balance")
    if balance is not None:
        lines.append(f"Основной: {int(balance['paid_credits'])} 🪙 · Бонусный: {int(balance['bonus_credits'])} 🪙")
    payment = ctx.get("payment")
    if payment:
        lines.append(f"Последний платёж: {payment['status']} · {payment['credits']} 🪙 · {payment['created_at']:%d.%m %H:%M UTC}")
    job = ctx.get("job")
    if job:
        lines.append(f"Последняя связанная задача: {job['model_slot']} · {job['status']} · {job['created_at']:%d.%m %H:%M UTC}")
    lines += ["", "Сообщение пользователя:", redact(ctx.get("text"))[:1200]]
    if ctx.get("has_attachment"):
        lines.append("📎 Скриншот доступен в CRM.")
    lines += ["", "Ответьте на эту карточку, чтобы отправить сообщение пользователю.", "GPT Studio → Админка → Поддержка", "https://gptstudioai.ru/studio"]
    return "\n".join(lines)


class SupportRouting:
    def __init__(self, db, bot, platform, admins, notify_admins, config=None):
        self.db, self.bot, self.platform = db, bot, platform
        self.admins, self.notify_admins = admins, notify_admins
        self.config = config if config is not None else GroupConfig.from_env()
        self.locks = [asyncio.Lock() for _ in range(64)]
        self.ai_slots = asyncio.Semaphore(4)
        self.ai_times = deque()
        self.tasks = set()

    def enqueue(self, rid, *, source="Telegram", updated=False, force=False):
        task = asyncio.create_task(self.route(rid, source=source, updated=updated, force=force))
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    async def close(self):
        for task in tuple(self.tasks):
            task.cancel()
        if self.tasks:
            await asyncio.gather(*tuple(self.tasks), return_exceptions=True)

    async def route(self, rid, *, source="Сайт / Mini App", updated=False, force=False):
        """One shared first line. The CRM is durable even if AI or Telegram is unavailable."""
        async with self.locks[int(rid) % len(self.locks)]:
            try:
                ctx = await self.db.support_routing_context(rid)
                if ctx is None or ctx["status"] in CLOSED:
                    return "closed"
                if ctx["status"] == "answered":
                    return "answered"
                financial = bool(FINANCIAL.search(ctx["text"])) or ctx.get("ai_category") == "billing"
                job_issue = bool(JOB_ISSUE.search(ctx["text"])) or bool(ctx.get("job_id")) or ctx["kind"] in ("report", "job_review", "job_error")
                human = (force or updated or financial or job_issue or ctx.get("ai_needs_human") or ctx.get("has_attachment")
                         or redact(ctx["text"]) != ctx["text"])
                if not human and ctx["status"] != "auto":
                    now = time.monotonic()
                    while self.ai_times and now-self.ai_times[0] >= 60:
                        self.ai_times.popleft()
                    # Limit free first-line spend independently of paid AI requests.
                    if len(self.ai_times) < 30:
                        self.ai_times.append(now)
                        try:
                            async with asyncio.timeout(15):
                                async with self.ai_slots:
                                    await self.platform.triage_ticket(rid)
                        except Exception:
                            log.warning("Support AI unavailable; routing to operator")
                    # Re-read the authoritative state: the shared responder may have replied,
                    # or the user may have requested an operator during classification.
                    ctx = await self.db.support_routing_context(rid)
                    if ctx is None or ctx["status"] in CLOSED:
                        return "closed"
                    if ctx["status"] == "auto" and not ctx.get("ai_needs_human"):
                        return "auto"
                    if ctx["status"] == "answered":
                        return "answered"
                elif not human and ctx["status"] == "auto":
                    return "auto"
                if not await self.db.request_support_operator(rid):
                    return "closed"
                ctx = await self.db.support_routing_context(rid, financial=financial or ctx.get("ai_category") == "billing",
                                                           job_context=job_issue or ctx.get("ai_category") == "bug")
                if ctx is None or ctx["status"] in CLOSED:
                    return "closed"
                return await self.send_card(ctx, source, updated)
            except Exception:
                log.warning("Support routing failed; ticket remains in CRM")
                try:
                    await self.notify_admins(self.bot, notice_text(rid, source=source, updated=updated))
                except Exception:
                    log.warning("Support fallback notification failed")
                return "fallback"

    async def send_card(self, ctx, source, updated):
        rid, mid = ctx["id"], ctx["user_message_id"]
        chat = self.config.chat_id
        if chat is not None:
            if not await self.db.claim_support_card(rid, mid, chat):
                # If another handler has already sent this card, do not ping the group again.
                return "existing"
            try:
                markup = types.InlineKeyboardMarkup(inline_keyboard=[[types.InlineKeyboardButton(text="✅ Решено", callback_data="supportgroup:close")]])
                kwargs = {"message_thread_id": self.config.thread_id} if self.config.thread_id else {}
                destination = await self.bot.get_chat(chat)
                if destination.type not in ("group", "supergroup") or destination.username or getattr(destination, "active_usernames", None):
                    raise ValueError("Support destination is not a private group")
                sent = await self.bot.send_message(chat, card_text(ctx, source, updated), parse_mode=None,
                                                   disable_web_page_preview=True, reply_markup=markup, **kwargs)
                await self.db.finish_support_card(rid, mid, chat, sent.message_id)
                return "group"
            except Exception:
                log.warning("Support group delivery failed; using private admin alerts")
        # Even with an unconfigured or unavailable group, the CRM is the source of truth
        # and a minimal fallback notice is sent only once per user message.
        if await self.db.claim_support_card(rid, mid, 0):
            await self.notify_admins(self.bot, notice_text(rid, source=source, updated=updated, attachment=ctx.get("has_attachment")))
            await self.db.finish_support_card(rid, mid, 0, None)
        return "fallback"

    def allowed(self, event):
        message = getattr(event, "message", None) or event
        user = getattr(event, "from_user", None)
        return bool(self.config.chat_id is not None and message.chat.id == self.config.chat_id
                    and message.chat.type in ("group", "supergroup")
                    and user and not user.is_bot and user.id in self.admins()
                    and getattr(message, "sender_chat", None) is None
                    and (self.config.thread_id is None or getattr(message, "message_thread_id", None) == self.config.thread_id))

    async def operator_reply(self, message):
        if not self.allowed(message):
            return
        parent = message.reply_to_message
        if not parent or not parent.from_user or parent.from_user.id != self.bot.id:
            return
        rid = await self.db.support_card_ticket(message.chat.id, parent.message_id)
        if rid is None:
            return
        text = (message.text or "").strip()
        if not 2 <= len(text) <= 1500 or text.startswith("/"):
            return await message.reply("Ответ должен содержать от 2 до 1500 символов.")
        ok = await self.platform.deliver_support_reply(rid, text, author="admin", status="answered", admin_id=message.from_user.id,
                                                       group_reply=(message.chat.id, parent.message_id, message.message_id))
        if not ok:
            return await message.reply("Ответ уже обработан или обращение закрыто.")
        await self.db.audit(message.from_user.id, "support_group_reply", rid, {"len": len(text)})
        await message.reply(f"✅ Ответ на обращение №{rid} сохранён. Статус — «Отвечено».")

    async def operator_close(self, callback):
        if not self.allowed(callback):
            return await callback.answer("Недостаточно прав.", show_alert=True)
        msg = callback.message
        rid = await self.db.close_support_group_ticket(msg.chat.id, msg.message_id)
        if rid is None:
            return await callback.answer("Сначала ответьте на обращение или оно уже закрыто.", show_alert=True)
        await self.db.audit(callback.from_user.id, "support_group_close", rid, {})
        await callback.answer("Обращение закрыто.")
        try:
            await msg.edit_reply_markup(reply_markup=None)
        except Exception:
            log.warning("Support card markup was not updated")


def build_group_router(get_service):
    router = Router(name="support_group")

    @router.message(F.chat.type.in_({"group", "supergroup"}), F.reply_to_message)
    async def group_reply(message: types.Message):
        route = get_service()
        if route is not None:
            await route.operator_reply(message)

    @router.callback_query(F.data == "supportgroup:close")
    async def group_close(callback: types.CallbackQuery):
        route = get_service()
        if route is not None:
            await route.operator_close(callback)
        else:
            await callback.answer("Поддержка недоступна.", show_alert=True)

    return router
