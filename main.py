"""GPT Studio: AI navigation, credit balances and Telegram Stars top-ups."""
import asyncio
import weakref
import dataclasses
import functools
import re
import contextvars
import html
import io
import logging
import os
import secrets
import time
from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace
from urllib.parse import quote

from aiogram import Bot, Dispatcher, F, Router, types
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.exceptions import TelegramAPIError
from aiogram.fsm.storage.memory import SimpleEventIsolation

from database import BONUS_TTL_DAYS, CLAIM_RETENTION_HOURS, REFERRAL_BONUS, WELCOME_BONUS, Database, BudgetExceeded, PaymentMismatch
import admin_tools
import brand_assets
import chat_context as cc
import models_catalog as mc
import moderation
import fal_client
import kie_client
import vmodel_client
import provider_prices
import reasoning_caps
import reel
import music_provider
import provider_routing
import openrouter_pricing
import daily_reports
import ad_agent
import ad_links
import post_agent
import ai_radar
import competitor_prices
import openrouter_monitor
import provider_balances
import provider_registry
import request_store
import attachments
from ai_provider import _image_from_bytes, job_limit_usd, note_provider, real_person_bridge
from ai_provider import (AIConfig, AIError, VideoUnsupported, close_markdown, edit_image, generate_image, generate_video,
                         generate_with_usage)
from cbr_rate import get_usd_rub
from enhance_pricing import EnhancePricing
import web_auth
from anti_abuse import TEXT_MAX_TOKENS, AbuseGuard
from web_auth import WebConfig
from web_jobs import WebJobs
from web_storage import ResultStorage
import support_media
import bot_support
from web_platform import WebPlatform, public_reason
from mini_app import build_profile_url, build_web_app, credits_full, credits_text, start_web_server, parse_payload, safe_webapp_url, verify_webapp_sender
from payments import (CURRENCY, PACKAGES, intent_id_from_payload, intent_matches, intent_payload, invoice_kwargs, payment_valid,
                      drop_pending, load_pending, save_pending)
from pricing import LENGTH_TOKENS, NET_RUB_PER_CREDIT, SPREAD, api_cost, bonus_risk_usd, length_out_tokens, text_price

logging.basicConfig(level=logging.INFO)
router = Router()
router.message.filter(F.chat.type == "private")
router.callback_query.filter(F.message.chat.type == "private")
db: Database
ai_config = None
image_drafts = {}
preview_drafts = {}
image_choice = {}   # uid -> image model key
video_pending = {}
video_choice = {}   # uid -> video model key
music_tokens = {}
music_pending = {}
music_choice = {}   # uid -> "song" | "beat"
edit_drafts = {}    # uid -> {"action", "photo", "expires", "tier"}
edit_tier = {}      # uid -> "speed" | "quality" (survives navigation)
MAX_PHOTO = 10 * 1024 * 1024
DEFAULT_IMAGE = "gemini_image"
busy = set()
profiles = {}  # user_id -> data embedded in the signed Mini App URL
current_uid = contextvars.ContextVar("current_uid", default=None)

CHAT = "💬 AI-диалоги"
STUDIO = "🎨 AI-студия"
HISTORY = "🗂 Моя история"
WALLET = "💎 Мой баланс"
HELP = "🛟 Помощь"
CATALOG = "🧠 Каталог моделей"
PROFILE = "👤 Мой профиль"
HOME = "🏠 Главное меню"
MODES = {"fast": "⚡ Быстрый", "creative": "✨ Творческий"}


REF_PREFIX = "ref_"
MEMBER_STATUSES = {"member", "administrator", "creator"}
_bot_username = {}
bot_platform = {}   # {'p': WebPlatform, 'name': bot username} for the RUB top-up button


def admin_ids():
    raw = os.getenv("ADMIN_IDS", os.getenv("ADMIN_ID", ""))
    return {int(x) for x in (p.strip() for p in raw.split(",")) if x.isdigit()}


def referrer_from_args(args):
    """'ref_<telegram_id>' -> int, anything else -> None."""
    value = (args or "").strip()
    if value.startswith(REF_PREFIX) and value[len(REF_PREFIX):].isdigit():
        referrer = int(value[len(REF_PREFIX):])
        if 0 < referrer < 2**63:
            return referrer
    return None


def required_channel():
    """(chat id for get_chat_member, invite URL); chat id is None when the subscription check is off."""
    raw = os.getenv("REQUIRED_CHANNEL_ID", "").strip()
    chat = None
    if raw:
        chat = raw if raw.startswith("@") else (int(raw) if raw.lstrip("-").isdigit() else "@" + raw)
    return chat, os.getenv("REQUIRED_CHANNEL_URL", "").strip()


def claim_button():
    return [types.InlineKeyboardButton(text=f"🎁 Забрать {credits_full(WELCOME_BONUS)}", callback_data="bonus:claim")]


def keyboard(*rows):
    return types.ReplyKeyboardMarkup(
        keyboard=[[types.KeyboardButton(text=label) for label in row] for row in rows],
        resize_keyboard=True,
    )


def database_claim_window():
    """Seconds a Mini App request id stays replay-protected (must outlive every auth credential)."""
    return CLAIM_RETENTION_HOURS * 3600


def web_profile(p):
    """Compact signed display snapshot (names/icons/descriptions live in the static page): keeps the URL < 4000 bytes."""
    if not p:
        return {}
    return {"v": 2, "id": p["id"], "name": p["name"][:32], "username": p["username"][:32],
            "paid_credits": p["paid_credits"], "bonus_credits": p["bonus_credits"],
            "pk": [[k["key"], k["credits"], k["stars"]] for k in p["packages"]], "c": mc.compact_catalog(p["catalog"])}


def menu():
    markup = keyboard((CHAT, STUDIO), (CATALOG, HISTORY), (PROFILE, WALLET), (HELP, SUPPORT))
    uid = current_uid.get()
    base_url = os.getenv("MINI_APP_URL", "")
    # Never sign an empty profile: a data-less payload would hide the catalog. Without a profile open the plain page
    # (static metadata only, no prices/balance, no paid actions).
    app_url = (build_profile_url(base_url, web_profile(profiles[uid]), os.getenv("BOT_TOKEN", ""))
               if uid in profiles else safe_webapp_url(base_url))
    if app_url:
        if "github.io" in base_url:
            markup.keyboard.insert(0, [types.KeyboardButton(text="🚀 Открыть GPT Studio", web_app=types.WebAppInfo(url=app_url))])
        else:
            markup.keyboard.insert(0, [types.KeyboardButton(text="🚀 Открыть GPT Studio")])
    return markup


def available_routes(user_id):
    return {spec.key: spec for spec in mc.TEXT} if ai_config else {}


def actual_suffix(item):
    """' (deepseek-r1-0528)' when a reserve version of the same family is serving the slot."""
    return f" ({item['actual']})" if item.get("actual") else ""


def model_name(spec):
    return spec.title


async def price_map():
    """key -> storefront item (live price computed from OpenRouter tariffs, CBR rate and margin)."""
    # Reuse the fresh display snapshot populated by register(). Charging
    # continues to use the provider quote, never the displayed price.
    at = _catalog_snapshot["at"]
    if ai_config and at is not None and time.monotonic() - at < CATALOG_SNAPSHOT_TTL:
        return {item["key"]: item for item in _catalog_snapshot["items"]}
    return {item["key"]: item for item in await mc.storefront()}


async def chat_buttons(mode, user_id, prices=None):
    routes = available_routes(user_id)
    slot = mc.text_spec(await db.model_slot(user_id))
    if prices is None:
        prices = await price_map() if routes else {}
    rows = [[types.InlineKeyboardButton(
        text=("✓ " if slot and slot.key == key else "") + f"{spec.title}{actual_suffix(prices[key])} — {mc.price_label(prices[key])}",
        callback_data=f"model:{key}")] for key, spec in routes.items()]
    return types.InlineKeyboardMarkup(inline_keyboard=rows + [
        [types.InlineKeyboardButton(text=("✓ " if mode == key else "") + label, callback_data=f"mode:{key}") for key, label in MODES.items()],
        [types.InlineKeyboardButton(text="➕ Новый диалог", callback_data="dialog:new")],
    ])


CATALOG_SNAPSHOT_TTL = 60  # seconds; the underlying OpenRouter/CBR data is cached in Redis for 6 hours
_catalog_snapshot = {"at": None, "items": []}


_catalog_lock = asyncio.Lock()   # one recomputation at a time: concurrent first visitors share it instead of each waiting on storefront()


async def mini_app_catalog(force=False):
    """Display-only storefront for the Mini App URL, shared by all users and recomputed at most once a minute.

    storefront() reads the Redis-cached OpenRouter tariffs and CBR rate, so this never adds an OpenRouter request per
    message. On failure the last snapshot is kept for at most CATALOG_SNAPSHOT_TTL * 30 (30 min), then [] (the page
    shows unconfirmed prices). Real prices are still re-validated on the server at purchase.
    """
    if not ai_config:
        return []
    now = time.monotonic()
    at = _catalog_snapshot["at"]
    if not force and at is not None and now - at < CATALOG_SNAPSHOT_TTL:
        return _catalog_snapshot["items"]
    async with _catalog_lock:
        now = time.monotonic()
        at = _catalog_snapshot["at"]
        if not force and at is not None and now - at < CATALOG_SNAPSHOT_TTL:   # another request refreshed it while this one waited
            return _catalog_snapshot["items"]
        try:
            items = await mc.storefront()
        except Exception:
            logging.getLogger(__name__).warning("Mini App catalog refresh failed", exc_info=True)
            return _catalog_snapshot["items"] if at is not None and now - at < CATALOG_SNAPSHOT_TTL * 30 else []
        _catalog_snapshot.update(at=now, items=items)
        return items


async def keep_catalog_warm():
    """Recompute the storefront before its snapshot expires (and once at start-up): a visitor never waits for the ~9 s cold recompute."""
    while True:
        try:
            await mini_app_catalog(force=True)
        except asyncio.CancelledError:
            raise
        except Exception:
            logging.getLogger(__name__).warning("catalog keep-warm failed", exc_info=True)
        await asyncio.sleep(CATALOG_SNAPSHOT_TTL * 0.75)


telegram_jobs = None


def telegram_models(kind, prices):
    """Expose one ready default per video family. Clip-driven tools need their own input forms."""
    legacy = {"image": mc.IMAGE, "video": mc.VIDEO, "music": mc.MUSIC, "text": mc.TEXT}
    if telegram_jobs is None:
        return legacy[kind]
    selected = {}
    for spec in mc.CATALOG:
        if spec.kind != kind or spec.hidden or spec.bot_only or spec.provider == "vmodel" or spec.model in (mc.MOTION_MODEL, mc.V2V_MODEL):
            continue
        item = prices.get(spec.key)
        if not item or item.get("hidden"):
            continue
        group = spec.group if kind == "video" and spec.group else spec.key
        previous = selected.get(group)
        if previous and not (prices[previous.key].get("unavailable") or prices[previous.key].get("soon")):
            continue
        selected[group] = spec
    return tuple(selected.values())


async def telegram_copy(tid, job, stored, storage):
    # Re-check the link after the queue wait. Never send to a target supplied by a client.
    if await db.telegram_account(tid) != job["user_id"]:
        return
    if stored is None:
        await web_bot.send_message(tid, "Генерация не удалась. Резерв снят. Попробуй изменить запрос.")
        return
    try:
        if stored.get("text"):
            for start in range(0, len(stored["text"]), 1800):
                await web_bot.send_message(tid, stored["text"][start:start + 1800])
        for file in stored.get("files", []):
            kind = file["mime"].split("/")[0]
            if kind == "image" and mc.ALL[job["model_slot"]].kind == "music":
                continue  # cover artwork stays with the track in the library
            path = storage.path(file["key"])
            send = {"image": web_bot.send_photo, "video": web_bot.send_video, "audio": web_bot.send_audio}[kind]
            await send(tid, types.FSInputFile(path, filename=file["name"]),
                       caption=f'{mc.ALL[job["model_slot"]].title} · Сохранено в библиотеке')
    except Exception:
        await web_bot.send_message(tid, "Готово! Копия не поместилась в чат или не загрузилась. Открой библиотеку GPT Studio.")


async def queue_media(message, uid, spec, prompt, max_credits=None, *, edit_session=None, **options):
    account = await db.telegram_account(uid)
    if edit_session is not None and not edit_current(uid, edit_session):
        return
    if account is None:
        await message.answer("Открой /start и повтори запрос.")
        return
    form = {"action": "photo_edit" if "edit_preset" in options or spec.kind == "edit" else "generate", "model": spec.key,
            "request_id": f"bot-{uid}-{message.message_id}", "prompt": prompt, **options}
    try:
        status, body = await telegram_jobs.submit(account, form, telegram_id=uid, max_credits=max_credits)
    except Exception:
        logging.getLogger(__name__).exception("Telegram job submission failed")
        await message.answer("Не удалось проверить статус. Посмотри очередь в GPT Studio перед повтором.")
        return
    if status == 409 and body.get("code") == "edit_requote":
        return body
    await message.answer("⏳ Запрос принят. Результат появится в библиотеке и в этом чате."
                         if status == 202 else body["error"], reply_markup=menu())


async def mini_app_profile(uid, who):
    """Fresh PostgreSQL snapshot for POST /api/miniapp/profile (same shape as the signed URL payload, plus total balance)."""
    account = await db.telegram_account(uid) if telegram_jobs is not None else uid
    row = await db.balances(account) if account is not None else None
    if not row:
        return None
    items = await mini_app_catalog()
    cached = profiles.get(uid) or {}
    snap = {"id": uid, "name": who.get("name") or cached.get("name", ""), "username": who.get("username") or cached.get("username", ""),
            "balance": row["balance"], "paid_credits": row["paid_credits"], "bonus_credits": row["bonus_credits"],
            "packages": [{"key": p.key, "credits": p.credits, "stars": p.stars, "rub": p.rub} for p in PACKAGES.values()], "catalog": items}
    profile = {**web_profile(snap), "balance": row["balance"]}
    if telegram_jobs is not None and items:
        prices = {i["key"]: i for i in items}
        profile["studio"] = [prices[s.key] for kind in ("text", "image", "video", "music")
                             for s in telegram_models(kind, prices)] + [
            i for i in items if i["kind"] == "edit" and i.get("edit_tier") in mc.PICKER_TIERS]
        profile["segments"] = [prices[s.key] for s in mc.VIDEO_LONG if s.key in prices]
    return profile


async def remember_profile(user, row):
    """Cache what the Mini App shows; menu() embeds it (signed) into the WebAppInfo URL."""
    items = await mini_app_catalog()
    profiles[user.id] = {
        "id": user.id,
        "name": (user.full_name or "")[:64],
        "username": user.username or "",
        "balance": row["balance"],
        "paid_credits": row["paid_credits"],
        "bonus_credits": row["bonus_credits"],
        "packages": [{"key": p.key, "credits": p.credits, "stars": p.stars, "rub": p.rub} for p in PACKAGES.values()],
        "catalog": items,
    }


_media_locks = weakref.WeakValueDictionary()


async def profile_middleware(handler, event, data):
    # Queue updates for this media session before the first profile DB read.
    # Waiters keep their lock alive. Unrelated accounts do not share a lock.
    uid = getattr(getattr(event, "from_user", None), "id", None)
    payload = getattr(event, "data", None) or ""
    if uid is not None and (uid in _media_locks or uid in music_choice or uid in video_choice
                            or payload.startswith(("musm:", "vidm:", "music:", "video:"))):
        lock = _media_locks.setdefault(uid, asyncio.Lock())
        async with lock:
            return await _refresh_profile(handler, event, data)
    return await _refresh_profile(handler, event, data)


async def _refresh_profile(handler, event, data):
    """Bind the sender to this update's context and keep its Mini App snapshot fresh.

    aiogram runs every update in its own task, so the ContextVar never leaks between users. The balance is re-read on
    each update (bonus expiry, referral and payment credits can change it outside this chat) and the catalog from the
    shared minute-long snapshot (tariffs move with OpenRouter/CBR); on a DB error the stale
    snapshot is dropped so menu() falls back to the plain page instead of showing an outdated balance.
    """
    user = getattr(event, "from_user", None)
    # These handlers register the sender themselves. Avoid duplicate DB reads
    # and catalog refreshes before acknowledging an inline keyboard tap.
    payload = getattr(event, "data", None)
    if isinstance(payload, str) and payload.startswith(("musm:", "studio:", "catalog:", "topup:menu", "topup:method:", "music:cancel")):
        return await handler(event, data)
    if getattr(event, "text", None) in (CATALOG, PROFILE, WALLET, HELP, SUPPORT, "🚀 Открыть GPT Studio"):
        return await handler(event, data)
    if getattr(event, "text", None) in (CHAT, STUDIO, HISTORY):
        # Each menu handler registers the user and loads a fresh profile itself.
        try:
            return await asyncio.wait_for(handler(event, data), timeout=10)
        except asyncio.TimeoutError:
            return await event.answer("Студия долго отвечает. Попробуй ещё раз через несколько секунд.")
        except Exception:
            logging.getLogger(__name__).exception("Menu navigation failed")
            return await event.answer("Не удалось открыть раздел. Попробуй ещё раз.")
    if user and not user.is_bot:
        current_uid.set(user.id)
        try:
            row = await db.balances(user.id)
            if not row:
                profiles.pop(user.id, None)
            elif user.id in profiles:
                profiles[user.id].update({key: row[key] for key in ("balance", "paid_credits", "bonus_credits")},
                                         catalog=await mini_app_catalog())
            else:
                await remember_profile(user, row)
        except Exception:
            profiles.pop(user.id, None)
            logging.getLogger(__name__).warning("Mini App profile refresh failed", exc_info=True)
    return await handler(event, data)


router.message.outer_middleware(profile_middleware)
router.callback_query.outer_middleware(profile_middleware)


async def register(user, referrer_id=None, *, marketing_payload=None):
    if marketing_payload:
        await db.ensure_user(user.id, user.username, referrer_id, marketing_payload=marketing_payload)
    else:
        await db.ensure_user(user.id, user.username, referrer_id)
    row = await db.balances(user.id)
    current_uid.set(user.id)
    await remember_profile(user, row)
    return row["balance"]


async def refresh_balance(uid):
    """Refresh the balance cached for the Mini App button; returns the balances row."""
    row = await db.balances(uid)
    if row and uid in profiles:
        profiles[uid].update({key: row[key] for key in ("balance", "paid_credits", "bonus_credits")})
    return row


def top_up_button():
    return types.InlineKeyboardMarkup(inline_keyboard=[[types.InlineKeyboardButton(text="💳 Пополнить баланс", callback_data="topup:menu")]])


def wallet_buttons(claimed):
    rows = [[types.InlineKeyboardButton(text="💳 Пополнить баланс", callback_data="topup:menu")],
            [types.InlineKeyboardButton(text=f"👥 Пригласить друга (+🪙 {REFERRAL_BONUS})", callback_data="ref:invite")]]
    return types.InlineKeyboardMarkup(inline_keyboard=rows if claimed else [claim_button(), *rows])


def top_up_message(needed):
    return (f"Недостаточно 🪙 на основном балансе. Для этой функции (флагманские модели, фото, видео, музыка) нужно {credits_text(needed)} "
            "из купленных монеток — бонусные не подходят. Пополни основной баланс или выбери другую модель.")


class _EditTransition:
    """Identity held only while a selection or navigation is in flight."""


_edit_transitions = weakref.WeakValueDictionary()
_section_locks = weakref.WeakValueDictionary()


def begin_edit_transition(uid):
    transition = _EditTransition()
    _edit_transitions[uid] = transition
    edit_drafts.pop(uid, None)
    return transition


async def navigate(uid, section, *, transition=None):
    if transition is None:
        transition = begin_edit_transition(uid)
    # Order section writes without locking registration, downloads or generation.
    async with _section_locks.setdefault(uid, asyncio.Lock()):
        if _edit_transitions.get(uid) is not transition:
            return False
        await db.set_section(uid, section)
        if _edit_transitions.get(uid) is not transition:
            return False
        support_sessions.clear(uid)
        for store in (image_drafts, preview_drafts, video_pending, video_choice, music_choice, music_tokens, music_pending):
            store.pop(uid, None)
        return True


async def welcome(message, referrer_id=None, *, marketing_payload=None):
    transition = begin_edit_transition(message.from_user.id)
    for store in (image_drafts, preview_drafts, video_pending, video_choice, music_choice, music_tokens, music_pending):
        store.pop(message.from_user.id, None)
    balance = await register(message.from_user, referrer_id, **({"marketing_payload": marketing_payload} if marketing_payload else {}))
    if _edit_transitions.get(message.from_user.id) is not transition:
        return
    if await navigate(message.from_user.id, "home") is False:
        return
    if await db.welcome_bonus_claimed(message.from_user.id):
        return await message.answer(f"👋 С возвращением в GPT Studio!\nТвой баланс — {credits_text(balance)}.", reply_markup=menu())
    rows = [claim_button()]
    url = safe_webapp_url(os.getenv("MINI_APP_URL", ""))
    if url and getattr(getattr(message, "chat", None), "type", None) == "private":
        rows.insert(0, [types.InlineKeyboardButton(text="🚀 Открыть GPT Studio", web_app=types.WebAppInfo(url=url))])
        if "github.io" not in url:
            rows[1].append(types.InlineKeyboardButton(text="🔥 Посмотреть идеи", web_app=types.WebAppInfo(url=url+"#ideas")))
    rows.append([types.InlineKeyboardButton(text="💬 Начать диалог", callback_data="welcome:chat"),
                 types.InlineKeyboardButton(text="❓ Как пользоваться", callback_data="welcome:help")])
    await message.answer(
        "👋 Добро пожаловать в GPT Studio!\n\nСоздавай фото, оживляй снимки, пиши песни и общайся с нейросетями. "
        "Опиши свою идею или выбери готовую в студии.\n\n"
        f"🎁 Приветственный бонус — {credits_text(WELCOME_BONUS)} для базовых текстовых моделей с пометкой «бонус». "
        "Бонус бессрочный." + (" Подпишись на нашу группу и нажми кнопку." if required_channel()[0] else "")
        + f"\nТвой баланс — {credits_text(balance)}.\n/menu — главное меню",
        reply_markup=types.InlineKeyboardMarkup(inline_keyboard=rows))


@router.callback_query(F.data.in_({"welcome:chat", "welcome:help"}))
async def welcome_action(callback: types.CallbackQuery):
    await callback.answer()
    message = callback.message.model_copy(update={"from_user": callback.from_user}).as_(callback.bot)
    await (chat if callback.data == "welcome:chat" else help_message)(message)


WEB_STALE = "Ссылка устарела или уже использована. Начните вход на сайте заново."


def web_payload(payload):
    """(code, referrer): the website appends «r<referrer id>» after its 12-character code for visitors of a shared work."""
    if len(payload) > 13 and payload[12] == "r" and payload[13:].isdigit() and int(payload[13:]) < 2**63:
        return payload[:12], int(payload[13:])
    return payload, None


async def web_challenge(code):
    """(config, code_hmac, kind) of a live website challenge; kind is None when there is none."""
    config = WebConfig()
    if not config.secrets_ok or not 0 < len(code) <= 32:
        return config, None, None
    digest = web_auth.challenge_hmac(code, config.session_secret)
    return config, digest, await db.telegram_challenge_kind(digest)


def web_confirm_keyboard(step, payload, label):
    return types.InlineKeyboardMarkup(inline_keyboard=[
        [types.InlineKeyboardButton(text=label, callback_data=f"webauth:{step}:{payload}")],
        [types.InlineKeyboardButton(text="✖️ Отмена", callback_data="webauth:0:")]])


async def confirm_web_code(message, payload):
    """/start web_* / weblogin_* and typed codes only SHOW what is being asked; nothing is confirmed without the button."""
    code, _ = web_payload(payload)
    config, _, kind = await web_challenge(code)
    if kind is None:
        await register(message.from_user, web_payload(payload)[1])
        await message.answer(WEB_STALE, reply_markup=menu())
        return
    link = kind == "telegram_link"
    action = ("привязать ваш Telegram к веб-аккаунту GPT Studio. Владелец того аккаунта получит доступ к вашему балансу и истории"
              if link else "войти на сайте GPT Studio в ВАШ аккаунт: баланс и история станут доступны в том браузере")
    await message.answer(
        f"⚠️ {'Привязка Telegram' if link else 'Вход на сайт'}\n\nКто-то просит {action}.\n\n"
        f"Проверочный код: {web_auth.verify_hint(code, config.session_secret)}\n\n"
        "Подтверждайте, только если вы сами сейчас начали это на gptstudioai.ru и на экране показан тот же код. "
        "Если ссылку или код вам прислал другой человек — это мошенничество, нажмите «Отмена».",
        reply_markup=web_confirm_keyboard(1, payload, "✅ Привязать" if link else "✅ Войти"))


@router.callback_query(F.data.regexp(r"^webauth:[012]:[A-Za-z0-9_-]{0,40}$"))
async def web_confirm(callback: types.CallbackQuery):
    """The real sender id (from Telegram, never from text) confirms a challenge. Linking to a Telegram account that already
    exists merges the web account into it, so it takes a second button."""
    _, step, payload = callback.data.split(":", 2)
    await callback.answer()
    if step == "0":
        await callback.message.edit_text("Отменено. Доступ никому не выдан.")
        return
    code, referrer = web_payload(payload)
    _, digest, kind = await web_challenge(code)
    if kind is None:
        await callback.message.edit_text(WEB_STALE)
        return
    uid = callback.from_user.id
    await register(callback.from_user, referrer)
    if kind == "telegram_link" and step == "1" and await db.telegram_account(uid) is not None:
        await callback.message.edit_text(
            "⚠️ Второе подтверждение\n\nУ вашего Telegram уже есть аккаунт. Веб-аккаунт будет объединён с ним: его входы "
            "(e-mail, Google, Яндекс) начнут открывать ваш аккаунт, баланс и историю. Отменить объединение самостоятельно нельзя.\n\n"
            "Продолжайте, только если веб-аккаунт ваш.",
            reply_markup=web_confirm_keyboard(2, payload, "Да, объединить аккаунты"))
        return
    ok = await db.confirm_telegram_challenge(digest, uid)
    await callback.message.edit_text("✅ Готово! Вернитесь на сайт — подтверждено." if ok else WEB_STALE)


def trend_keyboard(gid):
    return types.InlineKeyboardMarkup(inline_keyboard=[[types.InlineKeyboardButton(text="✅ Одобрить в Идеи", callback_data=f"trend:ok:{gid}"),
                                                       types.InlineKeyboardButton(text="❌ Отклонить", callback_data=f"trend:no:{gid}")]])


async def send_trend_for_moderation(bot, info):
    """Preview of a user's work with approve / reject buttons -> every admin chat (the site's «Опубликовать в Идеи»)."""
    caption = (f"🔥 Работа на модерацию Идей\nМодель: {info['model']}\nПромпт: {info['prompt'][:600]}")[:1000]
    markup = trend_keyboard(info["id"])
    for admin in admin_ids():
        try:
            media = types.FSInputFile(info["path"]) if info.get("path") else None
            if media is not None and info["kind"] == "image":
                await bot.send_photo(admin, media, caption=caption, reply_markup=markup)
            elif media is not None and info["kind"] == "video":
                await bot.send_video(admin, media, caption=caption, reply_markup=markup)
            elif media is not None:
                await bot.send_audio(admin, media, caption=caption, reply_markup=markup)
            else:
                await bot.send_message(admin, caption, reply_markup=markup)
        except Exception:
            logging.getLogger(__name__).warning("trend preview was not delivered; sending text only")
            try:
                await bot.send_message(admin, caption, reply_markup=markup)
            except Exception:
                logging.getLogger(__name__).warning("trend notice was not delivered to one admin")


@router.callback_query(F.data.regexp(r"^trend:(ok|no):[0-9a-f-]{36}$"))
async def trend_decision(callback: types.CallbackQuery):
    if callback.from_user.id not in admin_ids():  # the server decides: the button text is never trusted
        await callback.answer("Нет доступа.", show_alert=True)
        return
    _, verdict, gid = callback.data.split(":")
    outcome = await db.moderate_trend(gid, verdict == "ok")
    note = {"ok": "✅ Одобрено — работа в Идеях" if verdict == "ok" else "❌ Отклонено", "done": "Решение уже принято", "missing": "Работа не найдена"}[outcome]
    await callback.answer(note)
    if outcome in ("ok", "done"):
        try:
            await callback.message.edit_reply_markup(reply_markup=None)
            await callback.message.reply(note)
        except TelegramAPIError:
            pass


SUPPORT = "💬 Поддержка"
SUPPORT_NEW = "💬 Новое обращение"
SUPPORT_REPLY = "💬 Дополнение к обращению №"
SUPPORT_STATES = {"new": "Получено", "in_progress": "В работе", "answered": "Есть ответ",
                  "auto": "Ответ ИИ", "done": "Закрыто", "rejected": "Отклонено"}
_support_times = {}
support_sessions = bot_support.SupportSessions()
support_routing = None


def support_keyboard(*rows):
    return types.InlineKeyboardMarkup(inline_keyboard=[
        [types.InlineKeyboardButton(text=title, callback_data="support:" + action)] for title, action in rows
    ])


def support_home():
    return support_keyboard(("✍️ Написать в поддержку", "new"), ("👨‍💻 Позвать оператора", "operator"), ("📨 Мои обращения", "list"))


@router.message(Command("support"))
@router.message(F.text == SUPPORT)
async def support_menu(message: types.Message):
    await register(message.from_user)
    await navigate(message.from_user.id, "help")
    support_sessions.set(message.from_user.id)
    await message.answer("💬 Поддержка GPT Studio\n\nНапишите вопрос прямо здесь или приложите скриншот. "
                         "Простые вопросы может обработать ИИ, сложные передадим оператору. "
                         "Ответ сохранится в «Моих обращениях». Монетки не списываются.\n\n"
                         f"Email: {bot_support.SUPPORT_EMAIL}\nFAQ: {bot_support.FAQ_URL}\n"
                         "Не отправляйте пароли, коды входа и данные карты. Для выхода — /cancel или /menu.",
                         reply_markup=support_home(), disable_web_page_preview=True)


async def support_prompt(message, rid=0, *, uid=None, force=False):
    support_sessions.set(uid if uid is not None else message.from_user.id, rid, force)
    title = f"{SUPPORT_REPLY}{rid}" if rid else SUPPORT_NEW
    size = "2–1000" if rid else "5–500"
    await message.answer(f"{title}\n\nНапишите здесь текст ({size} символов) или отправьте скриншот с подписью. "
                         "Можно отправить одно фото или файл PNG, JPEG, WebP до 8 МБ. "
                         "Опишите, что произошло и когда. Скройте пароли, коды входа и данные карты на скриншоте."
                         "\n\nДля выхода нажмите /cancel или /menu.",
                         reply_markup=types.ForceReply(input_field_placeholder="Ваш вопрос поддержке"))


@router.callback_query(F.data.startswith("support:"))
async def support_action(callback: types.CallbackQuery):
    user, message = callback.from_user, callback.message
    await callback.answer()
    await register(user)
    await navigate(user.id, "help")
    action = callback.data.split(":", 1)[1]
    if action in ("new", "operator"):
        return await support_prompt(message, uid=user.id, force=action == "operator")
    threads = await db.user_support_threads(user.id)
    if action == "list":
        rows = [(f"№{t['id']} · {SUPPORT_STATES.get(t['status'], 'Получено')} · {t['created_at'][:10]}",
                 f"view:{t['id']}") for t in threads]
        rows.append(("✍️ Новое обращение", "new"))
        return await message.answer("📨 Последние обращения" if threads else "У вас пока нет обращений.",
                                    reply_markup=support_keyboard(*rows))
    mode, _, key = action.partition(":")
    thread = next((t for t in threads if str(t["id"]) == key), None)
    if not thread or mode not in ("view", "reply", "operator"):
        return await message.answer("Обращение недоступно.", reply_markup=support_home())
    rid = thread["id"]
    closed = thread["status"] in ("done", "rejected")
    if mode == "reply" and not closed:
        return await support_prompt(message, rid, uid=user.id)
    if mode == "operator" and not closed:
        if thread["status"] == "answered":
            return await support_prompt(message, rid, uid=user.id, force=True)
        if not await db.request_support_operator(rid, user.id, reopen=True):
            return await message.answer("Обращение недоступно.", reply_markup=support_home())
        support_sessions.set(user.id, rid, True)
        await message.answer(f"👨‍💻 Обращение №{rid} передано оператору. Можете дополнить вопрос в этом чате.",
                             reply_markup=support_keyboard(("📨 Открыть обращение", f"view:{rid}")))
        if support_routing is not None:
            support_routing.enqueue(rid, source="Telegram", force=True)
        else:
            await notify_support_admins(callback.bot, support_media.notice_text(rid, source="Telegram"))
        return
    buttons = [("📨 Мои обращения", "list")]
    if not closed:
        buttons.insert(0, ("✍️ Дополнить", f"reply:{rid}"))
        buttons.insert(1, ("👨‍💻 Позвать оператора", f"operator:{rid}"))
    names = {"user": "Вы", "ai": "ИИ-ассистент", "support": "Поддержка"}
    parts = []
    for item in reversed(thread["messages"]):
        part = f"{names.get(item['author'], 'Поддержка')}\n{item['text']}"
        if len(part) + sum(len(p) + 2 for p in parts) > 3700:
            break
        parts.append(part)
    if len(parts) < len(thread["messages"]):
        parts.append("Показаны последние сообщения.")
    title = f"Обращение №{rid} · {SUPPORT_STATES.get(thread['status'], 'Получено')}"
    await message.answer("\n\n".join([title, *reversed(parts)]), parse_mode=None,
                         disable_web_page_preview=True, reply_markup=support_keyboard(*buttons))


@router.message(Command("cancel"))
async def support_cancel(message: types.Message):
    uid = message.from_user.id
    result = "Запрос уже передаётся на обработку. Проверь очередь в студии." if isinstance(edit_drafts.get(uid), dict) and edit_drafts[uid].get("busy") else next((label for store, label in (
        (music_choice, "Создание музыки отменено."), (video_choice, "Создание видео отменено."),
        (edit_drafts, "Редактирование фото отменено."), (image_drafts, "Создание изображения отменено."),
        (preview_drafts, "Создание изображения отменено.")) if uid in store),
        "Режим поддержки закрыт. Обращения сохранены." if support_sessions.get(uid) is not None
        else "Нет активного действия для отмены.")
    transition = begin_edit_transition(uid)
    await register(message.from_user)
    if await navigate(uid, "home", transition=transition) is False:
        return
    await message.answer(result, reply_markup=menu())


async def support_target(message: types.Message):
    # Explicit support replies remain usable after restart; active sessions accept direct text.
    if not any(getattr(message, name, None) for name in ("text", "caption", "photo", "voice", "document", "sticker", "video", "audio", "animation", "video_note")):
        return False
    if (message.text or "").startswith("/") or message.text in (HOME, CHAT, STUDIO, CATALOG, HISTORY, PROFILE, WALLET, HELP, SUPPORT, "🚀 Открыть GPT Studio"):
        return False
    parent = message.reply_to_message
    if parent and parent.from_user and parent.from_user.id == message.bot.id:
        title = (parent.text or "").partition("\n")[0]
        if title == SUPPORT_NEW:
            active = support_sessions.get(message.from_user.id)
            return {"support_id": active[0], "support_force": active[1]} if active is not None else {"support_id": 0}
        match = re.fullmatch(r"(?:💬 Дополнение к обращению|💬 Ответ поддержки GPT Studio|🤖 Ответ ИИ-ассистента GPT Studio) №([1-9][0-9]{0,17})", title)
        if match:
            return {"support_id": int(match[1])}
    active = support_sessions.get(message.from_user.id)
    if active is not None:
        return {"support_id": active[0], "support_force": active[1]}
    return False


async def notify_support_admins(bot, text):
    """Only configured admins receive a ticket number, never its contents or attachment."""
    for admin in admin_ids():
        try:
            await bot.send_message(admin, text, parse_mode=None, disable_web_page_preview=True)
        except Exception:
            logging.getLogger(__name__).warning("Support alert was not delivered to one admin")


async def save_support_screenshot(message, file):
    """Validate actual image bytes and store under a random private result key."""
    config = WebConfig()
    if not config.storage_path or not 0 < (file.file_size or 0) <= support_media.MAX_BYTES:
        raise ValueError("attachment size or storage")
    storage = ResultStorage(config.storage_path, config.retention_days)
    buffer = support_media.LimitedBuffer()
    await message.bot.download(file, destination=buffer, timeout=30)
    jpeg = await asyncio.to_thread(support_media.normalize_screenshot, buffer.getvalue())
    key = await asyncio.to_thread(storage.save, jpeg, "image/jpeg")
    return storage, key


@router.message(support_target)
async def support_submit(message: types.Message, support_id: int, support_force: bool = False):
    uid = message.from_user.id
    # An explicit reply to an old support message may arrive from a paid chat.
    # Persist the safe section before accepting further direct messages.
    await register(message.from_user)
    await navigate(uid, "help")
    photos = getattr(message, "photo", None)
    attachment = photos[-1] if photos else getattr(message, "document", None)
    text = " ".join((message.text or getattr(message, "caption", None) or "").split())
    low, high = (2, 1000) if support_id else (5, 500)
    if len(text) > high or (not attachment and len(text) < low) or re.fullmatch(r"\d{6}", text):
        await message.answer("Проверьте длину текста. Можно прикрепить один скриншот (PNG, JPEG, WebP до 8 МБ). Коды входа не принимаются.")
        return await support_prompt(message, support_id, force=support_force)
    now = time.monotonic()
    key = (uid, bool(support_id))
    if len(_support_times) > 5000:
        for old in [k for k, times in _support_times.items() if now - times[-1] >= 3600]:
            del _support_times[old]
    recent = [t for t in _support_times.get(key, ()) if now - t < 3600]
    if len(recent) >= (20 if support_id else 3):
        return await message.answer("Достигнут часовой лимит обращений. Попробуйте позже.", reply_markup=support_home())
    _support_times[key] = [*recent, now]
    storage, attachment_key = None, None
    if attachment:
        try:
            storage, attachment_key = await save_support_screenshot(message, attachment)
        except Exception:
            logging.getLogger(__name__).warning("Support screenshot was not saved")
            await message.answer("Не удалось прикрепить скриншот. Попробуйте PNG, JPEG или WebP до 8 МБ или отправьте текст.")
            return await support_prompt(message, support_id, force=support_force)
        # Keep a visible marker in all existing text-only thread views.
        text = "📎 Скриншот" + (". " + text if text else "")
    extra = {"attachment_key": attachment_key} if attachment_key else {}
    try:
        if support_id:
            result = await db.add_user_support_message(support_id, uid, text, **extra)
            rid = support_id if result == "ok" else None
        else:
            rid = await db.add_support_request(uid, "ticket", text, **extra)
    except Exception:
        # A connection failure can leave commit outcome unknown. The private file
        # expires under the normal storage retention policy if no row was committed.
        logging.getLogger(__name__).warning("Telegram support submission failed")
        return await message.answer("Не удалось подтвердить отправку. Проверьте «Мои обращения» перед повтором.",
                                    reply_markup=support_home())
    if not rid:
        support_sessions.clear(uid)
        if storage:
            await asyncio.to_thread(storage.delete, attachment_key)
        return await message.answer("Обращение закрыто или недоступно. Создайте новое.", reply_markup=support_home())
    support_sessions.set(uid, rid, support_force)
    try:
        await message.answer(f"✅ Обращение №{rid} {'дополнено' if support_id else 'принято'}."
                             + (" Скриншот прикреплён." if attachment_key else "") + " Ответ придёт в этот чат.",
                             reply_markup=support_keyboard(("📨 Открыть обращение", f"view:{rid}"), ("👨‍💻 Позвать оператора", f"operator:{rid}")))
    finally:
        if support_routing is not None:
            support_routing.enqueue(rid, source="Telegram", updated=bool(support_id), force=bool(support_force or attachment_key))
        else:
            await notify_support_admins(message.bot, support_media.notice_text(rid, source="Telegram",
                                                                              updated=bool(support_id), attachment=bool(attachment_key)))


@router.message(F.text == "🚀 Открыть GPT Studio")
async def open_full_studio(message: types.Message):
    await navigate(message.from_user.id, "home")
    # Inline WebApp launches provide signed initData for private library access.
    url = safe_webapp_url(os.getenv("MINI_APP_URL", ""))
    if not url or message.chat.type != "private":
        await message.answer("Открой студию из меню в личном чате с ботом.")
        return
    await message.answer("Фото, видео, музыка и библиотека", reply_markup=types.InlineKeyboardMarkup(
        inline_keyboard=[[types.InlineKeyboardButton(text="Открыть студию", web_app=types.WebAppInfo(url=url))],
                         [types.InlineKeyboardButton(text="Пополнить баланс", callback_data="topup:menu")]]))


@router.message(CommandStart())
@router.message(Command("menu"))
@router.message(F.text == HOME)
async def start(message: types.Message, command: CommandObject | None = None):
    if (message.text or "").split("@", 1)[0].split(" ", 1)[0] in ("/menu", HOME) or message.text == HOME:
        await register(message.from_user)
        await navigate(message.from_user.id, "home")
        return await message.answer("Главное меню GPT Studio", reply_markup=menu())
    if command and command.args == "support":
        return await support_menu(message)
    if command and (command.args or "").startswith(("web_", "weblogin_")) and message.text and message.text.startswith("/start"):
        if not code_attempt_allowed(message.from_user.id):  # deep links are guessable codes too
            await message.answer("Слишком много попыток. Подождите 10 минут и начните вход на сайте заново.")
            return
        await confirm_web_code(message, command.args.partition("_")[2])
        return
    if command and (command.args or "").startswith("topup_") and message.text and message.text.startswith("/start"):
        package = PACKAGES.get(command.args[6:])
        if package is not None:
            await register(message.from_user)
            await send_package_invoice(message, message.from_user.id, package)
            return
    if command and message.text and message.text.startswith("/start"):
        from marketing.runtime import enabled
        from marketing.domain import parse_click_payload
        if enabled() and parse_click_payload(command.args):
            return await welcome(message, marketing_payload=command.args)
    await welcome(message, referrer_from_args(command.args) if command else None)


_code_tries = {}  # sender id -> [timestamps]: a 6-digit code is guessable, so wrong attempts are limited per Telegram account


def code_attempt_allowed(uid, now=None, limit=5, window=600):
    now = now if now is not None else asyncio.get_running_loop().time()
    recent = [t for t in _code_tries.get(uid, []) if now - t < window]
    if len(recent) >= limit:
        _code_tries[uid] = recent
        return False
    _code_tries[uid] = [*recent, now]
    return True


async def is_login_code(message: types.Message):
    text = (message.text or "").strip()
    if not re.fullmatch(r"\d{6}", text) or not message.from_user:
        return False
    config = WebConfig()
    return bool(config.secrets_ok and await db.telegram_challenge_pending(web_auth.challenge_hmac(text, config.session_secret)))


@router.message(Command("code"))
async def code_command(message: types.Message, command: CommandObject):
    code = (command.args or "").strip()
    if not re.fullmatch(r"\d{6}", code):
        await message.answer("Отправьте команду вместе с 6-значным кодом с сайта, например: /code 123456")
        return
    if not code_attempt_allowed(message.from_user.id):
        await message.answer("Слишком много попыток. Подождите 10 минут и начните вход на сайте заново.")
        return
    await confirm_web_code(message, code)


@router.message(is_login_code)
async def bare_code(message: types.Message):
    if code_attempt_allowed(message.from_user.id):
        await confirm_web_code(message, message.text.strip())


@router.message(Command("chat"))
@router.message(F.text == CHAT)
async def chat(message: types.Message):
    await register(message.from_user)
    user_id = message.from_user.id
    await navigate(user_id, "chat")
    mode = await db.mode(user_id)
    routes = available_routes(user_id)
    selected = routes.get((mc.text_spec(await db.model_slot(user_id)) or mc.TEXT[0]).key)
    prices = await price_map() if routes else {}
    await message.answer(
        f"💬 AI-диалоги\nРежим: {MODES[mode]}\n\n"
        + (f"Модель: {model_name(selected)}\n{mc.hint_line(selected, prices[selected.key])}\nИтог зависит от длины ответа." if selected else "AI временно недоступен."),
        reply_markup=await chat_buttons(mode, user_id, prices),
    )


async def catalog_card(uid, category):
    if not ai_config:
        return "🧠 Каталог\n\nAI временно недоступен."
    prices = await price_map()
    line = lambda k, hint="": f"{prices[k]['name']} — {mc.price_label(prices[k])}{hint}"
    if category == "text":
        lines = ["🧠 Каталог · Текст\n"] + [line(s.key, " за запрос") for s in mc.TEXT]
        lines.append("\nЦена «от» — старт запроса; итог считается по длине ответа.\nВ разделе AI-диалоги можно выбрать модель.")
    elif category == "image":
        lines = ["🧠 Каталог · Фото\n"] + [line(s.key, " за изображение") for s in telegram_models("image", prices)]
        lines += [f"🪄 Фоторедактор {mc.hint_line(s, prices[s.key])}" for s in mc.EDIT if s.key in prices]
        lines.append("\nОткрой AI-студию, чтобы создать или отредактировать фото.")
    else:
        lines = ["🧠 Каталог · Видео и музыка\n"] + [line(s.key, f" за {s.duration} сек.") for s in telegram_models("video", prices)]
        lines += [f"{prices[s.key]['name']} — {mc.price_label(prices[s.key])}" for s in telegram_models("music", prices)]
    return "\n\n".join(lines)


def catalog_buttons(category):
    return types.InlineKeyboardMarkup(inline_keyboard=[
        [types.InlineKeyboardButton(text=("✓ " if category == key else "") + label, callback_data=f"catalog:{key}") for key, label in (("text", "Текст"), ("image", "Фото"), ("media", "Видео / музыка"))],
    ])


@router.message(F.text == CATALOG)
@router.message(Command("models"))
async def catalog(message: types.Message):
    async def prepare():
        await register(message.from_user)
        uid = message.from_user.id
        await navigate(uid, "catalog")
        return await catalog_card(uid, "text")

    try:
        text = await asyncio.wait_for(prepare(), timeout=10)
        buttons = catalog_buttons("text")
    except asyncio.TimeoutError:
        return await message.answer("Студия долго отвечает. Попробуй ещё раз через несколько секунд.")
    except Exception:
        logging.getLogger(__name__).exception("Catalog preparation failed")
        return await message.answer("Не удалось открыть раздел. Попробуй ещё раз.")
    # Telegram may already have delivered the card when its acknowledgement times out.
    await message.answer(text, reply_markup=buttons)


@router.callback_query(F.data.in_({"catalog:text", "catalog:image", "catalog:media"}))
async def catalog_tab(callback: types.CallbackQuery):
    await callback.answer()
    await register(callback.from_user)
    category = callback.data.split(":")[1]
    await navigate(callback.from_user.id, "catalog")
    text = await catalog_card(callback.from_user.id, category)
    buttons = catalog_buttons(category)
    if callback.message.text != text or callback.message.reply_markup != buttons:
        await callback.message.edit_text(text, reply_markup=buttons)


@router.message(F.text == PROFILE)
@router.message(Command("profile"))
async def profile(message: types.Message):
    user = message.from_user
    balance = await register(user)
    await navigate(user.id, "profile")
    stats = await db.profile_stats(user.id)
    selected = mc.text_spec(await db.model_slot(user.id))
    await message.answer(
        f"👤 Профиль GPT Studio\n\n{user.full_name}\nID: {user.id}\n\n💎 Баланс: {credits_text(balance)}\n💬 Диалогов: {stats['dialogs']}\n🗂 Сохранённых запросов: {stats['requests']}\n\n"
        + (f"Модель: {model_name(selected)}\n" if selected else "Модель: не выбрана\n")
        + "\n🪙 — монетки. Пополнение через Stars, СБП или карту РФ.\n"
          "Запросы — /history · Сменить модель — /chat",
        reply_markup=profile_actions(),
    )


def profile_actions():
    rows = [[types.InlineKeyboardButton(text="💳 Пополнить баланс", callback_data="topup:menu")]]
    url = safe_webapp_url(os.getenv("MINI_APP_URL", ""))
    if url and "github.io" not in url:
        base = url.split("#")[0]
        rows.insert(0, [types.InlineKeyboardButton(text="🗂 Библиотека", web_app=types.WebAppInfo(
            url=base + ("&" if "?" in base else "?") + "library=1"))])
    return types.InlineKeyboardMarkup(inline_keyboard=rows)


@router.callback_query(F.data.in_({"mode:fast", "mode:creative"}))
async def select_mode(callback: types.CallbackQuery):
    await register(callback.from_user)
    await navigate(callback.from_user.id, "chat")
    mode = callback.data.split(":")[1]
    await db.set_mode(callback.from_user.id, mode)
    await callback.answer(f"Выбран {MODES[mode]}")
    buttons = await chat_buttons(mode, callback.from_user.id)
    if callback.message.reply_markup != buttons:
        await callback.message.edit_reply_markup(reply_markup=buttons)


@router.callback_query(F.data.startswith("model:"))
async def select_model(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    await register(callback.from_user)
    slot = callback.data.split(":")[1]
    config = available_routes(user_id).get(slot)
    if not config or user_id in busy or (await price_map()).get(slot, {}).get("unavailable"):
        await callback.answer("Модель недоступна или выполняется запрос.", show_alert=True)
        return
    await navigate(user_id, "chat")
    changed = await db.select_model(user_id, slot)
    await callback.answer(f"Выбрана {model_name(config)}")
    if not changed:
        return
    await callback.message.edit_text(
        f"💬 AI-диалоги\nМодель: {model_name(config)}{actual_suffix((await price_map())[config.key])}\nРежим: {MODES[await db.mode(user_id)]}\n\n"
        + f"{mc.hint_line(config, (await price_map())[config.key])}\nНовый диалог. Отправь сообщение.",
        reply_markup=await chat_buttons(await db.mode(user_id), user_id),
    )


@router.callback_query(F.data == "dialog:new")
async def new_dialog(callback: types.CallbackQuery):
    await register(callback.from_user)
    if callback.from_user.id in busy:
        await callback.answer("Дождись завершения запроса.", show_alert=True)
        return
    await navigate(callback.from_user.id, "chat")
    await db.new_dialog(callback.from_user.id)
    await callback.answer("Новый диалог создан")
    await callback.message.answer("Новый диалог. Отправь сообщение.", reply_markup=menu())


@router.message(F.text == STUDIO)
async def studio(message: types.Message):
    await register(message.from_user)
    uid = message.from_user.id
    await navigate(uid, "studio")
    prices = await price_map() if ai_config else {}
    def starting_price(kind):
        values = [prices[s.key]["price"] for s in telegram_models(kind, prices)
                  if not prices[s.key].get("soon") and not prices[s.key].get("unavailable")]
        return f"от 🪙 {min(values)}" if values else "временно недоступно"

    await message.answer(
        "🎨 GPT STUDIO · ТВОРЧЕСТВО\n\nСоздавай, экспериментируй, собирай свои идеи.\n\n"
        + (f"🖼 Фото — {starting_price('image')}\n"
           f"🪄 Фоторедактор — {edit_prices_line(prices)}\n"
           f"🎬 Видео — {starting_price('video')}\n"
           f"🎵 Музыка — {starting_price('music')}\n" if ai_config else "Генерация временно недоступна.\n")
        + ("\nГотовые работы появятся в этом чате и в библиотеке.\n" if telegram_jobs else "")
        + "\nВыбери инструмент:",
        reply_markup=types.InlineKeyboardMarkup(inline_keyboard=[
            [types.InlineKeyboardButton(text="🖼 Создать изображение", callback_data="studio:draw")],
            [types.InlineKeyboardButton(text="🪄 Фоторедактор", callback_data="studio:edit")],
            [types.InlineKeyboardButton(text="🎬 Видео", callback_data="studio:video"), types.InlineKeyboardButton(text="🎵 Создать музыку", callback_data="studio:music")],
        ]),
    )


def edit_prices_line(prices):
    return " · ".join(f"{s.title} {mc.price_label(prices[s.key])}" for s in mc.EDIT if s.key in prices)


def edit_markup(uid, prices):
    """Tier switch (with the chosen tier marked) + the 8 quick scenarios, two per row."""
    chosen = edit_tier.get(uid, mc.DEFAULT_EDIT_TIER)
    tiers = [types.InlineKeyboardButton(text=("✓ " if chosen == key else "") + f"{s.title} ({mc.price_label(prices[s.key])})",
                                        callback_data=f"edtier:{key}") for key, s in mc.EDIT_TIERS.items() if key in mc.PICKER_TIERS and s.key in prices]
    actions = [types.InlineKeyboardButton(text=mc.BROWSER_EDIT_ACTIONS[key][0] if telegram_jobs is not None else label, callback_data=f"edit:{key}") for key, (label, _, _) in mc.EDIT_ACTIONS.items()]
    return types.InlineKeyboardMarkup(inline_keyboard=[tiers] + [actions[i:i + 2] for i in range(0, len(actions), 2)])


def edit_card(uid, prices):
    if not mc.edit_tier_enabled(edit_tier.get(uid, mc.DEFAULT_EDIT_TIER)):
        edit_tier[uid] = mc.default_edit_tier()
    spec = mc.EDIT_TIERS[edit_tier.get(uid, mc.DEFAULT_EDIT_TIER)]
    return f"🪄 Фоторедактор\n{mc.hint_line(spec, prices[spec.key])}\n\nВыбери уровень и сценарий, затем пришли фото."


def pick_buttons(prefix, specs, prices, chosen=None):
    return types.InlineKeyboardMarkup(inline_keyboard=[[types.InlineKeyboardButton(
        text=("✓ " if chosen == s.key else "") + s.title + (f" · {s.duration} с" if s.kind == "video" else "") + f" — {mc.price_label(prices[s.key])}",
        callback_data=f"{prefix}:{s.key}")] for s in specs])


@router.callback_query(F.data.in_({"studio:draw", "studio:edit", "studio:video", "studio:music"}))
async def studio_tool(callback: types.CallbackQuery):
    uid = callback.from_user.id
    await callback.answer()
    await register(callback.from_user)
    key = callback.data.split(":")[1]
    await navigate(uid, "studio")
    if not ai_config:
        await callback.message.answer("Генерация временно недоступна.", reply_markup=menu())
        return
    prices = await price_map()
    if key == "draw":
        chosen = image_choice.get(uid, DEFAULT_IMAGE)
        await callback.message.answer(
            "🖼 Создание изображения\n\nВыбери модель, затем напиши идею одним сообщением.\nНапример: Город будущего на берегу моря\n"
            "Описание будет передано внешнему поставщику модели.", reply_markup=pick_buttons("imgm", telegram_models("image", prices), prices, chosen))
    elif key == "edit":
        await callback.message.answer(edit_card(uid, prices), reply_markup=edit_markup(uid, prices))
    elif key == "video":
        await callback.message.answer("🎬 Создать видео\n\nВыбери модель, затем опиши сцену одним сообщением. Генерация занимает несколько минут.",
                                      reply_markup=pick_buttons("vidm", telegram_models("video", prices), prices))
    else:
        await callback.message.answer("🎵 Создать музыку\n\nВыбери нейросеть. Затем пришли стиль и, если хочешь, текст песни.",
                                      reply_markup=pick_buttons("musm", telegram_models("music", prices), prices))


@router.callback_query(F.data.startswith("imgm:"))
async def choose_image_model(callback: types.CallbackQuery):
    uid = callback.from_user.id
    prices = await price_map()
    choices = telegram_models("image", prices)
    spec = next((s for s in choices if s.key == callback.data.split(":")[1]
                 and not prices[s.key].get("unavailable") and not prices[s.key].get("soon")), None)
    await register(callback.from_user)
    if not spec:
        await callback.answer("Модель недоступна.", show_alert=True)
        return
    await navigate(uid, "studio")
    image_choice[uid] = spec.key
    await callback.answer(f"Выбрано: {spec.title}")
    markup = pick_buttons("imgm", choices, prices, spec.key)
    if callback.message.reply_markup != markup:
        await callback.message.edit_reply_markup(reply_markup=markup)
    await callback.message.answer(mc.hint_line(spec, prices[spec.key]) + "\nНапиши идею одним сообщением.")


@router.callback_query(F.data.startswith("vidm:"))
async def choose_video_model(callback: types.CallbackQuery):
    uid = callback.from_user.id
    prices = await price_map()
    choices = telegram_models("video", prices)
    spec = next((s for s in choices if s.key == callback.data.split(":")[1]
                 and not prices[s.key].get("unavailable") and not prices[s.key].get("soon")), None)
    await register(callback.from_user)
    if not spec:
        await callback.answer("Модель недоступна.", show_alert=True)
        return
    # A transient media choice must not fall through to image mode after timeout/restart.
    await navigate(uid, "home")
    video_choice[uid] = spec.key
    token = secrets.token_hex(8)
    video_pending[uid] = (token,)
    asyncio.get_running_loop().call_later(300, expire_video_request, uid, token)
    await callback.answer(f"Выбрано: {spec.title}")
    await callback.message.answer(f"🎬 {mc.hint_line(spec, prices[spec.key])}\nОпиши видео одним сообщением (до 4000 символов).")


@router.callback_query(F.data.startswith("musm:"))
async def choose_music_mode(callback: types.CallbackQuery):
    uid = callback.from_user.id
    await callback.answer()
    await register(callback.from_user)
    prices = await price_map()
    choices = telegram_models("music", prices)
    spec = next((s for s in choices if s.key == callback.data.split(":")[1]
                 and not prices[s.key].get("unavailable") and not prices[s.key].get("soon")), None)
    if not spec or not music_provider.model_enabled(music_engine(spec.key)):
        if music_choice.pop(uid, None) is not None:
            await navigate(uid, "home")
        await callback.message.answer("Модель недоступна. Выбери другую музыкальную модель.")
        return
    # A transient media choice must not fall through to image mode after timeout/restart.
    await navigate(uid, "home")
    music_choice[uid] = spec.key
    token = music_tokens[uid] = secrets.token_hex(8)
    asyncio.get_running_loop().call_later(300, expire_music_request, uid, token)
    engine = music_engine(spec.key)
    hint = ("Без текста Suno придумает слова. Для инструментала укажи «без слов»."
            if engine == "suno" else "Без текста получится инструментальная музыка.")
    limit = music_provider.STYLE_LIMIT[engine]
    if engine == "suno":
        hint += " Для автоматического текста опиши стиль до 500 символов."
    markup = pick_buttons("musm", choices, prices, spec.key)
    markup.inline_keyboard.append([types.InlineKeyboardButton(text="Отмена", callback_data=f"music:cancel:{token}")])
    text = (f"🎵 {mc.hint_line(spec, prices[spec.key])}\n\n"
            f"Первая строка — стиль (до {limit} символов). Со второй — слова песни "
            f"(до {music_provider.LYRICS_LIMIT[engine]} символов).\n{hint}\n\n"
            "Перед запуском покажу цену и попрошу подтверждение. Для выхода — /cancel.")
    if callback.message.text != text or callback.message.reply_markup != markup:
        try:
            await callback.message.edit_text(text, reply_markup=markup)
        except TelegramAPIError:
            await callback.message.answer(text, reply_markup=markup)


def music_engine(key):
    return {"song": "suno", "beat": "minimax_music"}.get(key, key)


@router.callback_query(F.data.startswith("music:cancel"))
async def cancel_music(callback: types.CallbackQuery):
    uid = callback.from_user.id
    if uid not in music_tokens or callback.data != f"music:cancel:{music_tokens[uid]}":
        await callback.answer("Нет ожидающего запроса на музыку.")
        return
    music_tokens.pop(uid)
    music_pending.pop(uid, None)
    music_choice.pop(uid, None)
    await navigate(uid, "home")
    await callback.answer()
    await callback.message.edit_text("Создание музыки отменено. Вернуться к выбору модели?",
                                     reply_markup=types.InlineKeyboardMarkup(inline_keyboard=[[
                                         types.InlineKeyboardButton(text="🎵 Выбрать модель", callback_data="studio:music")]]))


@router.callback_query(F.data.startswith("edtier:"))
async def choose_edit_tier(callback: types.CallbackQuery):
    uid = callback.from_user.id
    tier = callback.data.split(":")[1]
    if tier not in mc.PICKER_TIERS or not mc.edit_tier_enabled(tier) or not ai_config:
        await callback.answer("Кнопка недоступна.", show_alert=True)
        return
    transition = begin_edit_transition(uid)
    await register(callback.from_user)
    if _edit_transitions.get(uid) is not transition:
        return await callback.answer("Выбор устарел.")
    edit_tier[uid] = tier
    await callback.answer(f"Выбрано: {mc.EDIT_TIERS[tier].title}")
    prices = await price_map()
    if _edit_transitions.get(uid) is not transition:
        return
    text, markup = edit_card(uid, prices), edit_markup(uid, prices)
    if callback.message.text != text or callback.message.reply_markup != markup:
        await callback.message.edit_text(text, reply_markup=markup)


@router.callback_query(F.data.startswith("edit:"))
async def choose_edit_action(callback: types.CallbackQuery):
    uid = callback.from_user.id
    action = callback.data.split(":")[1]
    if action not in mc.EDIT_ACTIONS:
        await callback.answer("Кнопка недоступна.", show_alert=True)
        return
    transition = begin_edit_transition(uid)
    await register(callback.from_user)
    if await navigate(uid, "studio", transition=transition) is False:
        return await callback.answer("Выбор устарел.")
    tier = edit_tier.get(uid, mc.default_edit_tier())
    if not mc.edit_tier_enabled(tier):
        await callback.answer("Выбери доступную нейросеть.", show_alert=True)
        return
    spec = editor_spec(action, tier)
    draft = {"action": action, "photo": None, "expires": time.monotonic() + 600, "tier": tier,
             "slot": spec.key, "limit": None}
    edit_drafts[uid] = draft
    prices = await price_map()
    if not edit_current(uid, draft):
        return await callback.answer("Выбор устарел.")
    item = prices.get(spec.key) or {}
    if item.get("soon") or item.get("unavailable") or not item.get("price") or item["price"] < 0:
        edit_drafts.pop(uid)
        return await callback.answer("Действие временно недоступно.", show_alert=True)
    await callback.answer()
    if not edit_current(uid, draft):
        return
    special = spec.key != mc.EDIT_TIERS[tier].key
    label = mc.BROWSER_EDIT_ACTIONS[action][0] if special else mc.EDIT_ACTIONS[action][0]
    note = "Отдельный тариф, выбранный уровень не влияет.\n" if special else ""
    extra = " В подписи к фото напиши, что изменить." if mc.EDIT_ACTIONS[action][2] else " В подписи можно уточнить задачу."
    await callback.message.answer(f"{label}\n{mc.hint_line(spec, item)}\n{note}\nПришли фото (до 10 МБ).{extra}")
    if edit_current(uid, draft):
        draft["limit"] = item["price"]


def editor_spec(action, tier):
    if telegram_jobs is None:
        return mc.edit_spec(tier)
    return mc.resolved_edit_spec({"edit_preset": action, "edit_tier": tier})


def edit_current(uid, draft):
    return draft is not None and edit_drafts.get(uid) is draft and time.monotonic() < draft["expires"]


async def submit_draft(message, uid, draft, photo, text):
    if not edit_current(uid, draft) or draft.get("busy") or not draft.get("limit"):
        return
    draft.update(busy=True, photo=photo, text=text)
    draft.pop("token", None)
    try:
        result = await run_edit(message, uid, draft["action"], photo, text, draft["tier"],
                                max_credits=draft["limit"], draft=draft)
    except Exception:
        if edit_drafts.get(uid) is draft:
            edit_drafts.pop(uid)
        raise
    if edit_drafts.get(uid) is not draft:
        return
    if not isinstance(result, dict) or result.get("code") != "edit_requote" or not edit_current(uid, draft):
        edit_drafts.pop(uid)
        return
    token = secrets.token_hex(8)
    draft.update(busy=False, offer=(result["slot"], result["credits"]), token=token)
    await message.answer(
        f"Изменились условия. {mc.ALL[result['slot']].title} · {credits_text(result['credits'])}\n"
        f"{text[:160]}\nПодтвердить обработку сохранённого фото? /cancel — отменить.",
        reply_markup=types.InlineKeyboardMarkup(inline_keyboard=[[types.InlineKeyboardButton(
            text=f"Подтвердить за {credits_text(result['credits'])}", callback_data=f"editgo:{token}")]]))


@router.callback_query(F.data.startswith("editgo:"))
async def confirm_edit(callback: types.CallbackQuery):
    uid = callback.from_user.id
    draft = edit_drafts.get(uid)
    if not edit_current(uid, draft) or not draft.get("token") or callback.data != "editgo:" + draft["token"]:
        return await callback.answer("Подтверждение устарело.", show_alert=True)
    await callback.answer()
    if not edit_current(uid, draft) or draft.get("token") != callback.data.split(":")[1]:
        return
    draft.pop("token")
    draft["slot"], draft["limit"] = draft.pop("offer")
    await submit_draft(callback.message, uid, draft, draft["photo"], draft["text"])


@router.message(Command("preview"))
@router.message(Command("image"))
async def preview_prompt(message: types.Message):
    parts = (message.text or "").split(maxsplit=1)
    await preview_text(message, parts[1] if len(parts) == 2 else "")


async def preview_text(message: types.Message, prompt: str):
    uid = message.from_user.id
    await register(message.from_user)
    await navigate(uid, "studio")
    prompt = prompt.strip()
    if not 1 <= len(prompt) <= 4000:
        await message.answer("Напиши /image и описание из 1–4000 символов одним сообщением.")
        return
    if not ai_config:
        await message.answer("Генерация изображений временно недоступна.", reply_markup=menu())
        return
    spec = mc.ALL[image_choice.get(uid, DEFAULT_IMAGE)]
    q = await mc.quote(spec)
    if not q.available:
        await message.answer("Выбери доступную нейросеть в AI-студии.")
        return
    nonce = secrets.token_hex(8)
    preview_drafts[uid] = (nonce, prompt, time.monotonic() + 300, spec.key, q.credits)
    await message.answer(
        f"🖼 {spec.title} · {credits_text(q.credits)}\n\nВыбери формат. Текст описания будет передан внешнему поставщику модели. "
        "Если сервис вернёт ошибку, монетки вернутся.",
        reply_markup=types.InlineKeyboardMarkup(inline_keyboard=[[
            types.InlineKeyboardButton(text=label, callback_data=f"preview:{key}:{nonce}") for key, label in (("square", "1:1"), ("wide", "16:9"), ("tall", "9:16"))
        ]] + [[types.InlineKeyboardButton(text="Отмена", callback_data=f"preview:cancel:{nonce}")]]))


abuse_guard = None  # set in main(): the atomic spend / API-budget limits of the browser platform also guard Telegram flows


def spend_budget(credits, api_usd=None, heavy=False):
    return abuse_guard.budget(credits, api_usd, heavy) if abuse_guard is not None else None


def budget_message(limit):
    if getattr(limit, "kind", "") == "limit":
        return "Достигнут часовой лимит трат. Попробуйте позже."
    return "Высокая нагрузка на серверы нейросетей, попробуйте через пару минут."


async def refund_first(uid, reservation, reason):
    """Commit the refund to PostgreSQL BEFORE telling the user about it. True = the refund is durable (or was already done);
    False = it failed (the open reservation is returned by the stale-reservation sweep) -> never claim a refund."""
    if reservation is None:
        return True
    try:
        await db.refund_credits(uid, reservation, reason)
        return True
    except Exception:
        logging.getLogger(__name__).exception("refund failed; reservation stays open for recovery")
        return False


async def run_paid(message, uid, q, label, progress, work, deliver, prompt=None, visual=True):
    """Strict Reserve -> API -> Capture / Refund for every flat-price operation (paid_credits only).
    The prompt is moderated first: a refusal never reserves credits or calls the provider."""
    if not await moderation.is_allowed(prompt, visual=visual):
        await message.answer(moderation.BLOCK_MESSAGE, reply_markup=menu())
        return
    if not ai_config:
        await message.answer("Генерация временно недоступна.", reply_markup=menu())
        return
    if uid in busy:
        await message.answer("Подожди, предыдущий запрос ещё выполняется.")
        return
    busy.add(uid)  # no await since the check: concurrent taps cannot double-charge
    reservation = None
    try:
        try:
            reservation = await db.reserve_credits(uid, q.credits, label, paid_only=True, budget=spend_budget(q.credits, q.api_usd, True))
        except BudgetExceeded as limit:
            await message.answer(budget_message(limit), reply_markup=menu())
            return
        if reservation is None:
            await message.answer(top_up_message(q.credits), reply_markup=top_up_button())
            return
        await message.answer(progress)
        result = await work()
        reported = getattr(result, "api_usd", None)
        api_usd = reported or q.api_usd  # without a provider-reported cost the figure is only our estimate
        await deliver(result)
        done, reservation = reservation, None  # delivered: capture the dynamic price
        await db.capture_credits(uid, done, q.credits, label, api_usd=api_usd, model=q.model, paid_only=True,
                                 api_estimated=not reported)
        await refresh_balance(uid)
    except AIError as error:
        if await refund_first(uid, reservation, f"Возврат: ошибка · {label}"):
            reservation = None
            await message.answer(str(error) + " Кредиты возвращены.", reply_markup=menu())
    except TelegramAPIError:
        if await refund_first(uid, reservation, f"Возврат: ошибка · {label}"):
            reservation = None
            await message.answer("Не удалось доставить результат. Кредиты возвращены.", reply_markup=menu())
    finally:
        if reservation is not None:
            await refund_first(uid, reservation, f"Возврат: ошибка · {label}")
        await refresh_balance(uid)
        busy.discard(uid)


def studio_progress(kind, spec, q):
    noun = "фото" if kind == "photo" else "видео"
    return (f"⏳ Принял задачу из студии! Генерирую {noun} на {spec.title} (списано 🪙 {q.credits}). "
            "Пришлю сюда, как будет готово...")


async def run_image(message: types.Message, uid: int, prompt: str, ratio: str, key: str | None = None, studio: bool = False,
                    max_credits: int | None = None, refs=None):
    spec = mc.ALL.get(key or image_choice.get(uid, DEFAULT_IMAGE))
    if spec is None or spec.kind != "image" or spec.hidden:
        await message.answer("Модель недоступна. Выбери другую.")
        return
    if telegram_jobs is not None:
        return await queue_media(message, uid, spec, prompt, max_credits, ratio=ratio, images=refs)
    q = await mc.quote(spec)
    if not q.available:
        await message.answer("Эта модель сейчас недоступна. Выбери другую.", reply_markup=menu())
        return
    if max_credits is not None and q.credits > max_credits:
        await message.answer("Стоимость изменилась. Составь запрос заново.", reply_markup=menu())
        return

    async def deliver(result):
        await message.answer_photo(photo=types.BufferedInputFile(result.data, filename=result.filename),
                                   caption=f"🎨 {prompt[:200]}", reply_markup=menu())
    await run_paid(message, uid, q, f"Фото · {spec.title}", studio_progress("photo", spec, q) if studio else "⏳ Создаю изображение…",
                   lambda: generate_image(ai_config, q.model, prompt, ratio, refs), deliver, prompt=prompt)


async def run_edit(message, uid: int, action: str, photos, instruction: str = "", tier: str = mc.DEFAULT_EDIT_TIER, *, max_credits=None, draft=None):
    """photos: bytes or [(bytes, mime)] (1 or 2 images)."""
    label, system, _ = mc.EDIT_ACTIONS[action]
    if instruction:
        system += "\n\nUser instruction: " + instruction
    if not isinstance(photos, (bytes, bytearray)) and len(photos) > 1:
        system += "\n\nTwo images are provided: the first is the main one; use the second as the user's instruction requires."
    if tier not in mc.PICKER_TIERS or not mc.edit_tier_enabled(tier):
        await message.answer("Выбери доступную нейросеть редактора.")
        return
    spec = editor_spec(action, tier)
    if draft and draft["slot"] != spec.key:
        q = await mc.quote(spec)
        if q.available:
            return dict(code="edit_requote", slot=spec.key, credits=q.credits)
        return await message.answer("Модель недоступна.")
    if telegram_jobs is not None:
        images = [(photos, "image/jpeg")] if isinstance(photos, (bytes, bytearray)) else photos
        return await queue_media(message, uid, spec, instruction, max_credits=max_credits, edit_session=draft, edit_tier=tier, edit_preset=action, images=images,
                                 **({"offered_slot": draft["slot"]} if draft else {}))
    q = await mc.quote(spec)
    if draft and not edit_current(uid, draft):
        return
    if max_credits is not None and q.credits > max_credits and q.available:
        if draft:
            return dict(code="edit_requote", slot=spec.key, credits=q.credits)
        return await message.answer("Стоимость изменилась. Проверь цену и повтори запрос.")
    if not q.available:
        await message.answer("Фоторедактор временно недоступен.", reply_markup=menu())
        return

    async def deliver(result):
        await message.answer_photo(photo=types.BufferedInputFile(result.data, filename=result.filename),
                                   caption=f"{spec.title} · {label}", reply_markup=menu())
    await run_paid(message, uid, q, f"Фоторедактор · {spec.title} · {label}", "⏳ Обрабатываю фото…",
                   lambda: edit_image(ai_config, q.model, system, photos), deliver, prompt=instruction)


async def video_for(model, prompt, duration, resolution, first_frame=None, last_frame=None, references=None, **provider):
    ratio = provider.pop("ratio", None)   # 16:9 / 9:16 / 1:1 of a text-to-video request (a start frame defines the shape; never changes the price)
    """fal.ai models (Kling) go through the fal Queue API; everything else through OpenRouter.
    provider: on_request / resume (persisted provider request id; see fal_client.run)."""
    to_disk = provider.pop("to_disk", False)  # only the fal client streams to disk; OpenRouter videos stay in memory
    if model == mc.V2V_MODEL:   # Kling 4.0 Flash video-to-video: the source clip (+ optional photo) as signed links; frames are never accepted, nothing is dropped silently
        links = dict(references or [])
        if first_frame is not None or last_frame is not None or not links.get("ref_video") or set(links) - set(mc.V2V_INPUTS):
            raise AIError("Для видео в видео нужно исходное видео (и, по желанию, референс-картинка).")
        provider.pop("audio", None)
        return await fal_client.generate_kling_v2v(prompt, links["ref_video"], links.get("ref_image"), to_disk=to_disk, **provider)
    if references and (model not in mc.REF_MEDIA_RATES or mc.is_fal_model(model)):
        raise AIError("Эта модель не поддерживает референсы.")   # never silently dropped: the user asked for them
    if fal_client.is_kling4(model):  # Kling 4.0 (fal.ai, silent): its own endpoints, resolution and integer duration
        provider.pop("audio", None)
        return await fal_client.generate_kling4(prompt, duration, resolution or "720p", first_frame, last_frame=last_frame, ratio=ratio or (None if first_frame else "16:9"), to_disk=to_disk, **provider)
    if last_frame is not None and model not in {s.model for s in mc.CATALOG if s.kind == "video" and "end_frame" in s.inputs}:
        raise AIError("Эта модель не поддерживает последний кадр.")   # never silently dropped: the user asked for it
    if mc.is_fal_model(model):
        provider.pop("audio", None)  # Kling on fal.ai is silent
        return await fal_client.generate_kling(prompt, duration, first_frame, ratio=ratio or (None if first_frame else "16:9"), to_disk=to_disk, **provider)
    return await generate_video(ai_config, prompt, model, duration, resolution, first_frame, ratio=ratio, **({"last_frame": last_frame} if last_frame is not None else {}), **({"references": references} if references else {}), **provider)


async def run_video(message: types.Message, uid: int, key: str, prompt: str, studio: bool = False,
                    max_credits: int | None = None):
    spec = mc.ALL[key]
    if telegram_jobs is not None:
        if spec.kind != "video" or spec.hidden or spec.provider == "vmodel" or spec.model in (mc.MOTION_MODEL, mc.V2V_MODEL):
            await message.answer("Выбери доступную модель видео.")
            return
        return await queue_media(message, uid, spec, prompt, max_credits)
    q = await mc.quote(spec)
    if not q.available:
        await message.answer("Эта модель сейчас недоступна. Выбери другую.", reply_markup=menu())
        return
    if max_credits is not None and q.credits > max_credits:
        await message.answer("Стоимость изменилась. Составь запрос заново.", reply_markup=menu())
        return

    async def deliver(result):
        await message.answer_video(video=types.BufferedInputFile(result.data, filename=result.filename),
                                   caption=f"🎬 {prompt[:200]}", reply_markup=menu())
    await run_paid(message, uid, q, f"Видео · {spec.title}", studio_progress("video", spec, q) if studio else "⏳ Создаю видео, это займёт несколько минут…",
                   lambda: video_for(q.model, prompt, spec.duration, spec.resolution), deliver, prompt=prompt)


def expire_video_request(uid, token):
    if video_pending.get(uid, (None,))[0] == token:
        video_pending.pop(uid)
        video_choice.pop(uid, None)


@router.callback_query(F.data.startswith("video:go:") | F.data.startswith("video:cancel:"))
async def confirm_video(callback: types.CallbackQuery):
    uid = callback.from_user.id
    pending = video_pending.get(uid)
    if not pending or len(pending) != 5 or callback.data.split(":")[-1] != pending[0]:
        return await callback.answer("Запрос изменён или уже обработан.", show_alert=True)
    token, key, prompt, limit, expires = pending
    expire_video_request(uid, token)
    if expires <= time.monotonic():
        return await callback.answer("Выбери модель заново.", show_alert=True)
    await navigate(uid, "home")
    await callback.answer()
    if callback.data.startswith("video:cancel:"):
        return await callback.message.answer("Создание видео отменено.", reply_markup=menu())
    await run_video(callback.message, uid, key, prompt, max_credits=limit)


def expire_music_request(uid, token):
    if music_tokens.get(uid) == token:
        music_pending.pop(uid, None)
        music_tokens.pop(uid, None)
        music_choice.pop(uid, None)


@router.callback_query(F.data.startswith("music:go:"))
async def confirm_music(callback: types.CallbackQuery):
    uid = callback.from_user.id
    pending = music_pending.get(uid)
    if not pending or callback.data != f"music:go:{music_tokens.get(uid)}":
        await callback.answer("Запрос уже обработан или изменён.", show_alert=True)
        return
    key, text, limit, expires = music_pending.pop(uid)
    if expires <= time.monotonic():
        expire_music_request(uid, music_tokens[uid])
        await callback.answer("Выбери модель заново.", show_alert=True)
        return
    music_tokens.pop(uid)
    music_choice.pop(uid, None)
    await callback.answer()
    await navigate(uid, "home")
    await run_music(callback.message, uid, key, text, max_credits=limit)


async def run_music(message: types.Message, uid: int, key: str, text: str, *, max_credits=None):
    spec = mc.ALL[key]
    engine = {"song": "suno", "beat": "minimax_music"}.get(key, key)
    if telegram_jobs is not None:
        style, _, lyrics = text.strip().partition("\n")
        return await queue_media(message, uid, mc.ALL[engine], style, max_credits=max_credits, lyrics=lyrics)
    if not music_provider.model_enabled(engine):
        await message.answer("Музыка скоро появится.", reply_markup=menu())
        return
    q = await mc.quote(spec)
    if max_credits is not None and (not q.available or q.credits > max_credits):
        await message.answer("Цена или доступность изменилась. Выбери модель заново.")
        return
    style, _, lyrics = text.strip().partition("\n")

    async def deliver(result):
        await message.answer_audio(audio=types.BufferedInputFile(result.data, filename=result.filename),
                                   title=spec.title, caption="🎵 " + style[:200], reply_markup=menu())
    await run_paid(message, uid, q, f"Музыка · {spec.title}", "⏳ Сочиняю музыку…",
                   lambda: music_provider.generate_music(style, lyrics, engine), deliver, prompt=text, visual=False)


@router.message(F.photo)
async def photo_message(message: types.Message):
    uid = message.from_user.id
    draft = edit_drafts.get(uid)
    await register(message.from_user)
    if draft is not edit_drafts.get(uid):
        return
    if not edit_current(uid, draft):
        edit_drafts.pop(uid, None)
        await message.answer("Сначала выбери действие: 🎨 AI-студия → 🪄 Фоторедактор.", reply_markup=menu())
        return
    if draft.get("busy") or not draft.get("limit"):
        return await message.answer("Запрос уже обрабатывается или цена ещё загружается.")
    if getattr(message, "media_group_id", None):
        return await message.answer("Выбери одно фото и отправь отдельно.")
    if draft.get("downloading"):
        draft["conflict"] = True
        return await message.answer("Пришло несколько фото. Отправь одно выбранное фото ещё раз.")
    size = message.photo[-1].file_size or 0
    if size > MAX_PHOTO:
        await message.answer("Фото слишком большое (до 10 МБ).")
        return
    draft.pop("token", None)
    draft.update(downloading=True, conflict=False, photo=None)
    try:
        buffer = await message.bot.download(message.photo[-1])
        photo = buffer.read()
    except TelegramAPIError:
        await message.answer("Не удалось получить фото. Попробуй ещё раз.")
        return
    finally:
        draft["downloading"] = False
    if not edit_current(uid, draft) or draft["conflict"]:
        return
    if len((message.caption or "").strip()) > 500:
        draft["photo"] = photo
        return await message.answer("Фото сохранено. Сократи инструкцию до 500 символов и отправь текст ещё раз.")
    if mc.EDIT_ACTIONS[draft["action"]][2] and not (message.caption or "").strip():
        draft["photo"] = photo
        await message.answer("Напиши одним сообщением, что изменить на фото.")
        return
    await submit_draft(message, uid, draft, photo, (message.caption or "").strip())


@router.callback_query(F.data.startswith("preview:"))
async def preview_format(callback: types.CallbackQuery):
    uid = callback.from_user.id
    draft = preview_drafts.get(uid)
    parts = callback.data.split(":")
    ratios = {"square": "1:1", "wide": "16:9", "tall": "9:16"}
    if len(parts) != 3 or not draft or draft[0] != parts[2] or time.monotonic() > draft[2]:
        await callback.answer("Запрос устарел. Открой AI-студию.", show_alert=True)
        return
    if parts[1] not in {*ratios, "cancel"}:
        await callback.answer("Кнопка недоступна.", show_alert=True)
        return
    preview_drafts.pop(uid, None)
    await callback.answer()
    if parts[1] == "cancel":
        await callback.message.edit_text("Генерация отменена. Запрос не отправлен.")
        return
    await callback.message.edit_text(f"Формат: {ratios[parts[1]]}. Запрос отправлен.")
    await run_image(callback.message, uid, draft[1], ratios[parts[1]], draft[3], max_credits=draft[4])


async def is_subscribed(bot, user_id):
    """True/False from get_chat_member; None when the check cannot be made (bot not in the chat, API error)."""
    chat, _ = required_channel()
    try:
        member = await bot.get_chat_member(chat, user_id)
    except (TelegramAPIError, ValueError):
        logging.getLogger(__name__).warning("REQUIRED_CHANNEL_ID check failed; is the bot an admin of the chat?")
        return None
    return member.status in MEMBER_STATUSES or (member.status == "restricted" and getattr(member, "is_member", False))


@router.callback_query(F.data == "bonus:claim")
async def claim_bonus(callback: types.CallbackQuery):
    user = callback.from_user
    await register(user)
    chat, url = required_channel()
    if chat is not None:
        subscribed = await is_subscribed(callback.bot, user.id)
        if subscribed is None:
            await callback.answer("Не удалось проверить подписку. Попробуй позже.", show_alert=True)
            return
        if not subscribed:
            await callback.answer()
            rows = ([[types.InlineKeyboardButton(text="📢 Подписаться", url=url)]] if url.startswith("https://") else [])
            rows.append([types.InlineKeyboardButton(text="✅ Проверить подписку", callback_data="bonus:claim")])
            await callback.message.answer("Чтобы получить бонус, подпишись на нашу группу и нажми «Проверить подписку».",
                                          reply_markup=types.InlineKeyboardMarkup(inline_keyboard=rows))
            return
    granted = await db.claim_welcome_bonus(user.id)
    await refresh_balance(user.id)
    await callback.answer()
    row = await db.balances(user.id)
    if granted:
        await callback.message.answer(
            f"🎉 Зачислено {credits_text(WELCOME_BONUS)} на бонусный баланс. Они бессрочные.\n"
            f"💎 Баланс: {credits_text(row['balance'])}", reply_markup=menu())
    else:
        await callback.message.answer("Бонус уже получен: он начисляется один раз на аккаунт.", reply_markup=menu())


async def invite_link(bot, uid):
    if "name" not in _bot_username:
        _bot_username["name"] = (await bot.get_me()).username
    return f"https://t.me/{_bot_username['name']}?start={REF_PREFIX}{uid}"


@router.callback_query(F.data == "ref:invite")
async def invite_friend(callback: types.CallbackQuery):
    await register(callback.from_user)
    await callback.answer()
    link = await invite_link(callback.bot, callback.from_user.id)
    await callback.message.answer(
        f"👥 Приглашай друзей: когда друг впервые пополнит баланс, вы оба получите по {credits_text(REFERRAL_BONUS)} "
        f"(бонус действует {BONUS_TTL_DAYS} дней).\n\nТвоя ссылка:\n{link}",
        reply_markup=types.InlineKeyboardMarkup(inline_keyboard=[[types.InlineKeyboardButton(
            text="Отправить другу", url=f"https://t.me/share/url?url={quote(link, safe='')}")]]))


@router.message(Command("paysupport"))
async def paysupport(message: types.Message):
    """Payment support entry required by Telegram for bots that sell digital goods: contacts and refund rules come from the LEGAL_* settings."""
    import legal_docs
    await register(message.from_user)
    await navigate(message.from_user.id, "help")
    support_sessions.set(message.from_user.id, force=True)
    v = legal_docs.values()
    email, bot_name, hours = v["SUPPORT_EMAIL"] or bot_support.SUPPORT_EMAIL, legal_docs.support_bot(), v["SUPPORT_HOURS"]
    lines = ["💬 Поддержка по платежам", "Напишите прямо в этот чат дату, сумму и ID платежа. Ваш вопрос получит оператор. Не присылайте данные карты или коды входа."]
    if email:
        lines.append(f"Email: {email}")
    if bot_name:
        lines.append(f"Telegram: @{bot_name}")
    if hours:
        lines.append(f"График: {hours}")
    lines.append("Правила возврата: https://gptstudioai.ru/legal/tariffs")
    await message.answer("\n".join(lines), disable_web_page_preview=True, reply_markup=support_home())


@router.message(F.text == WALLET)
@router.message(Command("balance"))
async def wallet(message: types.Message):
    balance = await register(message.from_user)
    await navigate(message.from_user.id, "wallet")
    entries = await db.ledger(message.from_user.id)
    split = await db.balances(message.from_user.id)
    operations = "\n".join(f"{credits_text(r['amount'], sign=True)} — {public_reason(r['reason'], r['amount'])}" for r in entries)
    expiry = await db.bonus_expiry(message.from_user.id) if split["bonus_credits"] else None
    over = await db.wallet_overview(message.from_user.id)
    await message.answer(
        f"💎 Мой баланс\n\nТвой баланс: {credits_text(balance)}\n"
        f"Основные: {credits_text(split['paid_credits'])} · Бонусные: {credits_text(split['bonus_credits'])}"
        + (f" (акционные: {credits_text(over['bonus_expiring'])}, сгорают {expiry:%d.%m.%Y})" if expiry and over["bonus_expiring"] else "") + "\n"
        + (f"В резерве (выполняются сейчас): {credits_text(over['reserved'])}\n" if over["reserved"] else "")
        + ("Часть операций на сверке: монетки вернутся или будут списаны автоматически.\n" if over["reconciling"] else "")
        + f"Бонусные монетки подходят для отмеченных текстовых моделей. Фото, видео, музыка и Claude Sonnet оплачиваются с основного баланса.\nTelegram ID: {message.from_user.id}\n\n"
        "Последние операции:\n" + (operations or "Нет новых операций."),
        reply_markup=wallet_buttons(await db.welcome_bonus_claimed(message.from_user.id)),
    )


@router.callback_query(F.data == "topup:menu")
async def topup_menu(callback: types.CallbackQuery):
    await callback.answer()
    await register(callback.from_user)
    await callback.message.answer(
        "💳 Выбери способ пополнения. Основные монетки не сгорают и подходят для всех нейросетей.",
        reply_markup=types.InlineKeyboardMarkup(inline_keyboard=[
            [types.InlineKeyboardButton(text="СБП / карта РФ", callback_data="topup:method:rub")],
            [types.InlineKeyboardButton(text="Telegram Stars ⭐", callback_data="topup:method:stars")],
        ]))


@router.callback_query(F.data.in_({"topup:method:rub", "topup:method:stars"}))
async def topup_method(callback: types.CallbackQuery):
    await callback.answer()
    await register(callback.from_user)
    rub = callback.data.endswith(":rub")
    rows = []
    for p in PACKAGES.values():
        amount = f"{p.rub} ₽" if rub else f"{p.stars} ⭐"
        rows.append([types.InlineKeyboardButton(
            text=f"{p.credits:,} монеток — {amount}".replace(",", " "),
            callback_data=f"topup:rub:{p.key}" if rub else f"topup:buy:{p.key}")])
    rows.append([types.InlineKeyboardButton(text="← Другой способ", callback_data="topup:menu")])
    await callback.message.answer("Выбери пакет · " + ("СБП / карта РФ" if rub else "Telegram Stars"),
                                  reply_markup=types.InlineKeyboardMarkup(inline_keyboard=rows))


@router.callback_query(F.data.startswith("topup:rub:"))
async def topup_rub(callback: types.CallbackQuery):
    package = PACKAGES.get(callback.data.split(":")[2])
    if package is None:
        await callback.answer("Пакет недоступен.", show_alert=True)
        return
    await register(callback.from_user)
    await callback.answer()
    platform, name = bot_platform.get("p"), bot_platform.get("name")
    url = await platform.bot_checkout(callback.from_user.id, package, name) if platform and name else None
    if not url:
        await callback.message.answer("Оплата в рублях сейчас недоступна. Попробуйте позже или выберите Telegram Stars.")
        return
    await callback.message.answer(f"Пакет: {package.credits} монеток за {package.rub} ₽. Принимаем СБП и карты банков РФ.",
                                  reply_markup=types.InlineKeyboardMarkup(inline_keyboard=[
                                      [types.InlineKeyboardButton(text=f"Перейти к оплате {package.rub} ₽ →", url=url)]]))


@router.callback_query(F.data.startswith("topup:buy:"))
async def topup_buy(callback: types.CallbackQuery):
    package = PACKAGES.get(callback.data.split(":")[2])
    if package is None:
        await callback.answer("Пакет недоступен.", show_alert=True)
        return
    await register(callback.from_user)
    await callback.answer()
    await send_package_invoice(callback.message, callback.from_user.id, package)


async def send_package_invoice(target, user_id, package):
    """Invoice whose terms (credits, price, currency) are frozen NOW in a payment intent: a tariff change before the user
    pays cannot alter what this payment buys."""
    import legal_docs
    intent = await db.create_payment_intent(user_id, "telegram_stars", package.key, package.credits, package.stars, CURRENCY, legal=legal_docs.version())
    await target.answer_invoice(**invoice_kwargs(user_id, package, intent_payload(intent["id"])))


async def paid_terms(payment, user_id, *, checkout=False):
    """(credits, stars, intent id | None) of an invoice this user may pay, from the FROZEN intent when there is one
    (legacy payloads fall back to the package table). None when the payment does not match what was invoiced."""
    intent_id = intent_id_from_payload(payment.invoice_payload)
    if intent_id:
        intent = await db.payment_intent(intent_id)
        # A late second successful charge can arrive after the first was refunded.
        if (not checkout and intent and intent.get("external_id")
                and intent["status"] in ("refunded", "reconciliation")):
            intent = {**intent, "status": "paid"}
        if intent_matches(intent, payment, user_id) and (not checkout or intent["status"] != "paid"):
            return intent["credits"], intent["amount_minor"], intent_id
        return None
    package = payment_valid(payment, user_id)
    return (package.credits, package.stars, None) if package else None


@router.pre_checkout_query()
async def pre_checkout(query: types.PreCheckoutQuery):
    terms = await paid_terms(query, query.from_user.id, checkout=True)
    if terms and terms[2] and not await db.claim_stars_checkout(terms[2], query.from_user.id, query.id):
        return await query.answer(ok=False, error_message="Проверь историю платежей. Если оплата отменена, создай новый счёт.")
    if terms:
        await query.answer(ok=True)
    else:
        await query.answer(ok=False, error_message="Счёт устарел. Открой «Мой баланс» и выбери пакет снова.")


STARS_RETRY_DELAYS = (0, 1, 3)
STARS_RECONCILE_SECONDS = 600
STARS_RECONCILE_WINDOW = 7 * 86400   # older history is not replayed: support may already have compensated it by hand


async def credit_stars(user, payment):
    """('credited' | 'duplicate' | 'unrecognized', terms, result). Safe to repeat (charge_id); raises on a transient failure."""
    uid = user.id
    terms = await paid_terms(payment, uid)
    if terms is None:
        return "unrecognized", None, None
    credits, stars, intent_id = terms
    await register(user)
    try:
        fresh = await db.credit_stars_payment(uid, credits, stars, payment.telegram_payment_charge_id, intent_id=intent_id)
    except PaymentMismatch:
        return "unrecognized", None, None
    return ("credited" if fresh else "duplicate"), terms, fresh


async def announce_topup(bot, uid, reply, terms, fresh, charge_id):
    """Receipt to the payer, the admin notice and the referral notice. The money is already credited here."""
    credits, stars, _ = terms
    row = await refresh_balance(uid)
    for admin in admin_ids():  # the one routine admin notice: a top-up
        try:
            await bot.send_message(admin, f"💳 Пополнение: {stars} ⭐ → {credits_text(credits)} (аккаунт {uid})")
        except TelegramAPIError:
            logging.getLogger(__name__).info("top-up notice was not delivered to an admin")
    referrer = getattr(fresh, "referrer_id", None)
    if referrer:
        await refresh_balance(referrer)
        try:
            await bot.send_message(referrer, f"🎉 Твой друг впервые пополнил баланс: тебе начислено "
                                             f"{credits_text(REFERRAL_BONUS)} (бонус {BONUS_TTL_DAYS} дней).")
        except TelegramAPIError:
            logging.getLogger(__name__).info("referrer notification was not delivered")
    await reply(
        f"✅ Оплата получена: {stars} ⭐\nЗачислено на основной баланс: {credits_text(credits)}\n"
        f"💎 Баланс: {credits_text(row['balance'])} (основные: {row['paid_credits']}, бонусные: {row['bonus_credits']})\n"
        + (f"🎁 Бонус за приглашение: +{credits_text(REFERRAL_BONUS)}\n" if referrer else "")
        + f"ID платежа: {charge_id}", reply_markup=menu())


def stars_record(user, payment):
    return {"user_id": user.id, "username": user.username, "full_name": user.full_name,
            **{k: getattr(payment, k) for k in ("currency", "total_amount", "invoice_payload", "telegram_payment_charge_id")}}


@router.message(F.successful_payment)
async def successful_payment(message: types.Message):
    """Polling acknowledges the update whatever happens here, so a failed crediting is retried, then saved for the
    reconciliation loop (which also re-reads Telegram's own transaction list)."""
    payment = message.successful_payment
    uid = message.from_user.id
    charge = payment.telegram_payment_charge_id
    log = logging.getLogger(__name__)
    for delay in STARS_RETRY_DELAYS:
        await asyncio.sleep(delay)
        try:
            outcome, terms, fresh = await credit_stars(message.from_user, payment)
            break
        except Exception:
            log.warning("payment %s was not credited, retrying", charge, exc_info=True)
    else:
        record = stars_record(message.from_user, payment)
        # no PII (username / full_name / payload) in the log; the full record is saved to the pending store below
        log.critical("payment NOT credited yet, will be reconciled: charge=%s user=%s amount=%s %s", charge, message.from_user.id,
                     payment.total_amount, payment.currency)
        root = WebConfig().storage_path
        if root:
            try:
                await asyncio.to_thread(save_pending, root, record)
            except OSError:
                log.exception("pending payment %s could not be saved", charge)
        await message.answer("Платёж получен, зачисление задерживается — монетки поступят автоматически. ID платежа: " + charge)
        return
    if outcome == "unrecognized":
        log.error("unrecognized payment %s from %s", charge, uid)
        await message.answer("Платёж получен, но не распознан. Напиши в поддержку и укажи ID платежа: " + charge)
    elif outcome == "credited":  # 'duplicate' = Telegram redelivered the same payment: stay silent
        await announce_topup(getattr(message, "bot", None), uid, message.answer, terms, fresh, charge)


async def stars_transactions(bot):
    """Every Telegram Stars transaction of the bot (the API returns them oldest first)."""
    offset, items = 0, []
    while True:
        page = (await bot.get_star_transactions(offset=offset, limit=100)).transactions
        items += page
        if len(page) < 100:
            return items
        offset += len(page)


async def reconcile_stars(bot, now=None):
    """Credit payments that were saved as pending or that Telegram lists and the ledger does not. Idempotent by charge_id."""
    log = logging.getLogger(__name__)
    now = now or datetime.now(timezone.utc)
    root = WebConfig().storage_path

    async def settle(user, payment):
        charge = payment.telegram_payment_charge_id
        try:
            outcome, terms, fresh = await credit_stars(user, payment)
        except Exception:
            log.warning("payment %s is still not credited", charge, exc_info=True)
            return
        if outcome == "unrecognized":
            log.error("unrecognized payment %s from %s", charge, user.id)
        if root:
            drop_pending(root, charge)
        if outcome != "credited":
            return
        log.warning("payment %s of %s credited by reconciliation", charge, user.id)
        try:
            await announce_topup(bot, user.id, functools.partial(bot.send_message, user.id), terms, fresh, charge)
        except Exception:
            log.info("receipt for %s was not delivered", charge, exc_info=True)

    pending = await asyncio.to_thread(load_pending, root) if root else []
    try:
        history = await stars_transactions(bot)
    except Exception:
        log.warning("Stars transaction list is unavailable", exc_info=True)
        return   # refund state unknown: never credit a pending charge that may already be refunded; retried next cycle
    refunded = {t.id for t in history if t.receiver is not None}
    for record in pending:
        if record["telegram_payment_charge_id"] in refunded:  # returned before it was ever credited
            drop_pending(root, record["telegram_payment_charge_id"])
            continue
        user = types.User(id=record["user_id"], is_bot=False, first_name=record["full_name"] or "-", username=record["username"])
        await settle(user, SimpleNamespace(**{k: record[k] for k in ("currency", "total_amount", "invoice_payload", "telegram_payment_charge_id")}))
    for item in history:
        source = item.source
        if (source is None or item.id in refunded or getattr(source, "type", None) != "user" or not getattr(source, "invoice_payload", None)
                or getattr(source, "transaction_type", None) not in (None, "invoice_payment")
                or (now - item.date).total_seconds() > STARS_RECONCILE_WINDOW):
            continue
        await settle(source.user, SimpleNamespace(currency=CURRENCY, total_amount=item.amount,
                                                  invoice_payload=source.invoice_payload, telegram_payment_charge_id=item.id))


async def stars_reconcile_loop(bot):
    while True:
        try:
            await reconcile_stars(bot)
        except asyncio.CancelledError:
            raise
        except Exception:
            logging.getLogger(__name__).warning("Stars reconciliation failed", exc_info=True)
        await asyncio.sleep(STARS_RECONCILE_SECONDS)


@router.message(F.refunded_payment)
async def refunded_payment(message: types.Message):
    """Telegram refunded a Stars payment: take the credits back once (never below zero); a shortfall goes to manual review."""
    refund = message.refunded_payment
    if refund.currency != CURRENCY:
        return
    uid = message.from_user.id
    result = await db.refund_stars_payment(uid, refund.telegram_payment_charge_id)
    log = logging.getLogger(__name__)
    if result.get("unknown"):
        log.error("refund for an unknown charge %s", refund.telegram_payment_charge_id)
        return
    if result["done"]:
        await refresh_balance(uid)
        if result["deficit"]:
            log.error("refund %s: %s credits already spent, manual review", refund.telegram_payment_charge_id, result["deficit"])
        text = f"↩️ Платёж возвращён. Списано с основного баланса: {credits_text(result['debited'])}."
        revoked = result.get("referral_revoked") or {}
        if revoked.get("user"):
            text += f" Бонус за первую оплату по приглашению отозван: {credits_text(revoked['user'])}."
        await message.answer(text)
        if revoked.get("referrer"):
            referrer = await db.referrer_of(uid)
            if referrer:
                try:
                    await message.bot.send_message(referrer, f"ℹ️ Платёж приглашённого друга возвращён, реферальный бонус отозван: {credits_text(revoked['referrer'])}.")
                except Exception:
                    log.info("referral revoke notice to %s was not delivered", referrer)


def post_edit_reply(message: types.Message):
    return (post_agent_ref is not None and message.reply_to_message is not None and message.from_user is not None
            and message.from_user.id in admin_ids() and bool(message.text) and post_agent_ref.owns(message.reply_to_message.message_id))


@router.message(post_edit_reply)
async def post_agent_edit(message: types.Message):
    if await post_agent_ref.edit(message.reply_to_message.message_id, message.text.strip()):
        await message.reply("Принял, переписываю…")
    else:
        await message.reply("Этот пост уже не редактируется.")


@router.message(Command("history"))
@router.message(F.text == HISTORY)
async def history(message: types.Message):
    await register(message.from_user)
    await navigate(message.from_user.id, "history")
    url = safe_webapp_url(os.getenv("MINI_APP_URL", ""))
    if url and "github.io" not in url:
        await message.answer("Работы аккаунта · фото, правка, видео и музыка", reply_markup=types.InlineKeyboardMarkup(
            inline_keyboard=[[types.InlineKeyboardButton(text="Открыть библиотеку", web_app=types.WebAppInfo(
                url=url.split("#")[0]+("&" if "?" in url else "?")+"library=1"))]]))
    prompts = await db.recent_prompts(message.from_user.id)
    lines = [f"• {r['content'][:180]}" for r in prompts]
    await message.answer(
        "🗂 Последние запросы\n\n" + ("\n".join(lines) if lines else "Пока пусто.") +
        "\n\nУдалить историю: /clear_history", reply_markup=menu(),
    )


@router.message(Command("clear_history"))
async def clear_history(message: types.Message):
    await register(message.from_user)
    await message.answer("Удалить все сохранённые тексты твоих диалогов?", reply_markup=types.InlineKeyboardMarkup(
        inline_keyboard=[[types.InlineKeyboardButton(text="Удалить", callback_data="history:delete"),
                          types.InlineKeyboardButton(text="Отмена", callback_data="history:cancel")]]
    ))


@router.callback_query(F.data.in_({"history:delete", "history:cancel"}))
async def confirm_clear(callback: types.CallbackQuery):
    await register(callback.from_user)
    if callback.data == "history:delete":
        if callback.from_user.id in busy:
            await callback.answer("Дождись завершения запроса.", show_alert=True)
            return
        await db.clear_history(callback.from_user.id)
        text = "История удалена. Баланс не изменён."
    else:
        text = "Удаление отменено."
    await callback.answer()
    await callback.message.edit_text(text)


@router.message(F.text == HELP)
@router.message(Command("help"))
async def help_message(message: types.Message):
    await register(message.from_user)
    await navigate(message.from_user.id, "help")
    contact = os.getenv("SUPPORT_CONTACT", "").strip()
    await message.answer(
        "🛟 Помощь\n\n/menu — главное меню\n/balance — баланс\n"
        "/clear_history — удалить историю из базы бота\n\n"
        "/models — каталог\n/profile — профиль\n/image — создать изображение\n"
        "Запросы сохраняются в базе. Текст и контекст передаются сторонним сервисам для обработки выбранной AI-моделью. Не отправляй пароли и личные данные. "
        "Удаление в боте не удаляет сообщения из Telegram.\n" +
        "/support — написать в поддержку" + (f"\nПоддержка: {contact}" if contact else ""),
        reply_markup=menu(),
    )


def format_stats(stats, usd_rub, openrouter_usd):
    """Admin report: revenue (Stars / net RUB), real API_USD, estimated net margin, OpenRouter balance, bonus risk."""
    rate = float(usd_rub) * float(SPREAD)
    net = lambda credits: float(credits) * float(NET_RUB_PER_CREDIT)
    cost_all, cost_24h = float(stats["api_usd_all"]) * rate, float(stats["api_usd_24h"]) * rate
    margin_all, margin_24h = net(stats["sold_all"]) - cost_all, net(stats["sold_24h"]) - cost_24h
    risk = bonus_risk_usd(stats["bonus_credits"], usd_rub)
    balance = f"${float(openrouter_usd):.2f}" if openrouter_usd is not None else "н/д"
    return (
        "📊 Статистика GPT Studio\n\n"
        f"👥 Пользователей: {stats['users']}\n\n"
        f"💰 Выручка (Stars → чистыми по {NET_RUB_PER_CREDIT} ₽/🪙)\n"
        f"• 24 ч: {stats['stars_24h']} ⭐ · {net(stats['sold_24h']):.2f} ₽\n"
        f"• Всё время: {stats['stars_all']} ⭐ · {net(stats['sold_all']):.2f} ₽\n\n"
        f"🔌 Расход API (ledger: факт провайдера + оценка)\n"
        f"• 24 ч: ${float(stats['api_usd_24h']):.4f} (≈ {cost_24h:.2f} ₽)\n"
        f"• Всё время: ${float(stats['api_usd_all']):.4f} (≈ {cost_all:.2f} ₽)\n"
        f"• из них оценочно (без данных провайдера): ${float(stats.get('api_usd_est_24h', 0)):.4f} за 24 ч, "
        f"${float(stats.get('api_usd_est_all', 0)):.4f} всего\n\n"
        f"📈 Расчётная чистая маржа (выручка − API по курсу ЦБ ×{SPREAD})\n"
        f"• 24 ч: {margin_24h:.2f} ₽\n• Всё время: {margin_all:.2f} ₽\n\n"
        f"🏦 Остаток на счёте AI-провайдера: {balance} (курс ЦБ {float(usd_rub):.2f} ₽/$)\n"
        f"🎁 Активные бонусы на руках: {credits_text(stats['bonus_credits'])} у {stats['bonus_holders']} польз.\n"
        f"⚠️ Макс. риск по бонусам: ${float(risk):.2f}"
    )


@router.message(Command("stats"))
async def admin_stats(message: types.Message):
    if message.from_user.id not in admin_ids():
        await message.answer("Команда недоступна.")
        return
    stats = await db.admin_stats()
    balance = await openrouter_monitor.fetch_balance(ai_config.api_key) if ai_config else None
    if balance is None:
        balance = openrouter_monitor._last["balance"]
    await message.answer(format_stats(stats, await get_usd_rub(), balance))


@router.message(Command("diag"))
async def admin_diag(message: types.Message, command: CommandObject):
    if message.from_user.id not in admin_ids():
        await message.answer("Команда недоступна.")
        return
    parts = (command.args or "").split()
    days = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 7
    await message.answer(await admin_tools.run_view(db, message.from_user.id, parts[0] if parts else "", days))


@router.message(Command("resolve"))
async def admin_resolve(message: types.Message, command: CommandObject):
    if message.from_user.id not in admin_ids():
        await message.answer("Команда недоступна.")
        return
    await message.answer(await admin_tools.run_resolve(db, message.from_user.id, command.args))


@router.message(Command("add"))
async def admin_add(message: types.Message):
    if message.from_user.id not in admin_ids():
        await message.answer("Команда недоступна.")
        return
    try:
        _, raw_id, raw_amount = message.text.split()
        user_id, amount = int(raw_id), int(raw_amount)
        if not (0 < user_id < 2**63 and 0 < amount <= 1_000_000):
            raise ValueError
    except ValueError:
        await message.answer("Формат: /add ID КОЛИЧЕСТВО (1–1000000).")
        return
    # change_balance only touches existing wallets and writes the ledger row atomically.
    if await db.admin_credit(message.from_user.id, user_id, amount):
        logging.getLogger(__name__).info("admin %s credited %s credits to %s", message.from_user.id, amount, user_id)
        await message.answer(f"Начислено {credits_text(amount)} пользователю {user_id}.")
    else:
        await message.answer("Пользователь не найден.")


@router.message(F.text.startswith("/"))
async def unknown_command(message: types.Message):
    await message.answer("Неизвестная команда. Используй /menu.")


@router.message(F.web_app_data)
async def mini_app_data(message: types.Message):
    """Accept signed Mini App actions. Never trust client-side balance or prices: credits are charged server-side."""
    try:
        payload = parse_payload(message.web_app_data.data)
        # The router accepts private-chat updates only; bind either signed credential
        # to Telegram's authenticated sender. Never authorize from display balances.
        verify_webapp_sender(payload, message.from_user.id, os.getenv("BOT_TOKEN", ""))
        action = payload["action"]
        if action == "open_chat":
            await chat(message)
            return
        if action == "open_profile":
            await profile(message)
            return
        if action == "topup":
            package = PACKAGES[payload["package"]]
            await register(message.from_user)
            await send_package_invoice(message, message.from_user.id, package)
            return
        uid = message.from_user.id
        if action in ("generate", "text_request", "enhance_prompt"):
            try:
                first = await db.claim_request(uid, payload["request_id"])  # durable: valid for the whole auth lifetime
            except Exception:
                logging.getLogger(__name__).exception("request claim failed")
                await message.answer("Сейчас не удалось принять запрос. Ничего не списано, попробуй позже.", reply_markup=menu())
                return
            if not first:
                await message.answer("Этот запрос уже принят.")  # redelivered web_app_data: never run twice
                return
        if action == "text_request":
            await register(message.from_user)
            await navigate(uid, "chat")
            await handle_text(message, uid, mc.TEXT_BY_KEY[payload["model"]], payload["prompt"])
            return
        if action == "enhance_prompt":
            await register(message.from_user)
            await run_enhance(message, uid, payload)
            return
        if action == "generate":
            await register(message.from_user)
            await navigate(uid, "studio")
            if payload["type"] == "photo":
                await run_image(message, uid, payload["prompt"], "1:1", payload["model"], studio=True)
            else:
                await run_video(message, uid, payload["model"], payload["prompt"], studio=True)
            return
        if action == "preview":
            prompt, ratio = payload["prompt"], payload["ratio"]
            await register(message.from_user)
            await navigate(message.from_user.id, "studio")
            await run_image(message, message.from_user.id, prompt, ratio, payload.get("model"))
            return
    except (ValueError, TypeError, UnicodeError):
        pass
    await message.answer("Данные приложения не приняты. Открой GPT Studio снова.", reply_markup=menu())


@router.message(F.text)
async def chat_message(message: types.Message):
    user_id = message.from_user.id
    edit_session = edit_drafts.get(user_id)
    # Invalidate before any async registration or profile lookup can race a button press.
    video_token = music_token = None
    if user_id in video_choice:
        video_token = secrets.token_hex(8)
        video_pending[user_id] = (video_token,)
        asyncio.get_running_loop().call_later(300, expire_video_request, user_id, video_token)
    if user_id in music_choice:
        music_pending.pop(user_id, None)
        music_token = music_tokens[user_id] = secrets.token_hex(8)
        asyncio.get_running_loop().call_later(300, expire_music_request, user_id, music_token)
    await register(message.from_user)
    section = await db.section(user_id)
    if video_token and video_pending.get(user_id) != (video_token,):
        return
    if music_token and music_tokens.get(user_id) != music_token:
        return
    if section == "studio" or video_token or music_token:
        draft = edit_drafts.get(user_id)
        if draft is not edit_session:
            return
        if draft and not edit_current(user_id, draft):
            edit_drafts.pop(user_id, None)
            return await message.answer("Время редактирования истекло. Выбери действие заново и отправь фото.")
        if draft and (draft.get("busy") or draft.get("downloading")):
            return await message.answer("Дождись завершения обработки.")
        if draft and draft["photo"]:
            draft.pop("token", None)
            if len(message.text.strip()) > 500:
                return await message.answer("Фото сохранено. Сократи инструкцию до 500 символов и отправь текст ещё раз.")
            await submit_draft(message, user_id, draft, draft["photo"], message.text.strip())
        elif user_id in video_choice:
            prompt = message.text.strip()
            if not 1 <= len(prompt) <= 4000:
                await message.answer("Описание должно содержать от 1 до 4000 символов.")
                return
            key = video_choice[user_id]
            spec = mc.ALL[key]
            token = video_token
            q = await mc.quote(spec)
            if video_pending.get(user_id) != (token,):
                return
            if not q.available:
                return await message.answer("Модель недоступна. Выбери другую или нажми /cancel.")
            token = secrets.token_hex(8)
            video_pending[user_id] = (token, key, prompt, q.credits, time.monotonic() + 300)
            asyncio.get_running_loop().call_later(300, expire_video_request, user_id, token)
            await message.answer(
                f"🎬 {spec.title} · {spec.duration} с · {credits_text(q.credits)}\n{prompt[:200]}\n"
                "Подтверждение действует 5 минут. Можно отправить новый текст.", parse_mode=None,
                reply_markup=types.InlineKeyboardMarkup(inline_keyboard=[[
                    types.InlineKeyboardButton(text=f"Создать за {credits_text(q.credits)}", callback_data=f"video:go:{token}"),
                    types.InlineKeyboardButton(text="Отмена", callback_data=f"video:cancel:{token}")]]))
        elif user_id in music_choice:
            key = music_choice[user_id]
            engine = music_engine(key)
            style, _, lyrics = message.text.strip().partition("\n")
            cap = music_provider.STYLE_LIMIT[engine]
            if engine == "suno" and not lyrics.strip() and not music_provider.INSTRUMENTAL_HINT.search(style):
                cap = 500
            if not style.strip() or len(style.strip()) > cap or len(lyrics.strip()) > music_provider.LYRICS_LIMIT[engine]:
                await message.answer(f"Стиль — 1–{cap} символов, слова — до {music_provider.LYRICS_LIMIT[engine]}. "
                                     "Исправь сообщение и отправь ещё раз или нажми /cancel.")
                return
            token = music_token
            spec = mc.ALL[engine if telegram_jobs is not None else key]
            q = await mc.quote(spec)
            if not token or music_tokens.get(user_id) != token:
                return
            if not q.available:
                await message.answer("Модель недоступна. Выбери другую или нажми /cancel.")
                return
            token = music_tokens[user_id] = secrets.token_hex(8)
            music_pending[user_id] = (key, message.text, q.credits, time.monotonic() + 300)
            asyncio.get_running_loop().call_later(300, expire_music_request, user_id, token)
            await message.answer(
                f"🎵 {spec.title} · {credits_text(q.credits)}\n{style[:150]}\n"
                + (f"Слова: {lyrics.strip()[:120]}\n" if lyrics.strip() else "") + "\n"
                "Создать трек? Можно изменить запрос новым сообщением. Кнопка действует 5 минут.",
                parse_mode=None, reply_markup=types.InlineKeyboardMarkup(inline_keyboard=[[
                    types.InlineKeyboardButton(text="Создать трек", callback_data=f"music:go:{token}"),
                    types.InlineKeyboardButton(text="Отмена", callback_data=f"music:cancel:{token}")]]))
        else:
            await preview_text(message, message.text)
        return
    if section != "chat":
        await message.answer("Выбери 💬 AI-диалоги для общения или 🎨 AI-студию для творчества.", reply_markup=menu())
        return
    if len(message.text) > 3000:
        await message.answer("Отправь не более 3000 символов.")
        return
    config = mc.text_spec(await db.model_slot(user_id)) if ai_config else None
    if not config:
        await message.answer("AI временно недоступен. Попробуй позже.", reply_markup=menu())
        return
    await handle_text(message, user_id, config, message.text)


# ------------------------------------------------------------------ text core (Sprint 5)

ENHANCE_SYSTEM = {
    "photo": ("Ты помощник по составлению промптов для генерации изображений. По идее пользователя напиши один готовый "
              "промпт на русском языке: композиция, свет, стиль, цветовая палитра, перспектива, важные детали. "
              "Не добавляй деталей, противоречащих идее. Ответ — только текст промпта, не длиннее 900 символов."),
    "video": ("Ты помощник по составлению промптов для генерации видео на 5 секунд. По идее пользователя напиши один готовый "
              "промпт на русском языке: начальная сцена, движение объектов и камеры, последовательность действий, "
              "атмосфера, длительность 5 секунд и физическая правдоподобность. Не добавляй деталей, противоречащих идее. "
              "Ответ — только текст промпта, не длиннее 900 символов."),
}
MAX_MEDIA_PROMPT = 1000


async def paid_text(message, uid, config, q, label, cap, call, deliver, after=None, prompt=None):
    """Reserve -> text API -> deliver -> Capture / Refund. The caller holds `busy`. `cap` is a confirmed price
    ceiling (None = start price): the final charge is the actual cost, never above the cap; the rest is refunded."""
    if not await moderation.is_allowed(prompt):
        await message.answer(moderation.BLOCK_MESSAGE, reply_markup=menu())
        return
    paid_only = config.paid_only
    reservation = None
    try:
        try:
            reservation = await db.reserve_credits(uid, max(q.credits, cap or 0), label, paid_only=paid_only,
                                                   budget=spend_budget(max(q.credits, cap or 0)))
        except BudgetExceeded as limit:
            await message.answer(budget_message(limit), reply_markup=menu())
            return
        if reservation is None:
            need = max(q.credits, cap or 0)
            if paid_only:
                await message.answer(top_up_message(need), reply_markup=top_up_button())
            else:
                await message.answer(f"Недостаточно 🪙. Нужно {credits_text(need)}, проверь /balance.", reply_markup=menu())
            return
        await message.answer(f"⏳ {q.display} готовит ответ…")
        result = await call()
        api_usd, estimated = api_cost(result.usage, q.rates, q.extra_usd)  # actual usage.cost, else a flagged estimate
        final = text_price(api_usd, await get_usd_rub(), config.category)
        if cap:
            final = min(final, cap)
        wallet_row = await db.balances(uid)
        spare = wallet_row["paid_credits"] if paid_only else wallet_row["balance"]
        final = min(final, reservation.total + spare)  # shortfall beyond the balance is absorbed
        balance_after = wallet_row["balance"] + reservation.total - final
        await deliver(result, final, balance_after)
        done, reservation = reservation, None  # delivered: capture the exact price
        await db.capture_credits(uid, done, final, label, api_usd=api_usd, model=q.model, paid_only=paid_only,
                                 api_estimated=estimated)
        await refresh_balance(uid)
        if after:
            await after(result)
    except AIError as error:
        if await refund_first(uid, reservation, "Возврат: ошибка AI-запроса"):
            reservation = None
            await message.answer(str(error) + " Кредиты возвращены.", reply_markup=menu())
    except TelegramAPIError:
        logging.getLogger(__name__).warning("answer delivery failed; reservation refunded")
    finally:
        if reservation is not None:
            await refund_first(uid, reservation, "Возврат: ошибка AI-запроса")
            await refresh_balance(uid)


def balance_footer(final, balance_after):
    return f"\n\n🪙 Списано: {final} • Баланс: {balance_after}"


def attachment_ceiling(q, config, context, full_prompt, photos, cbr):
    """Worst-case price (credits) of a request that carries documents / photos: every input token (document text and ~2000 tokens
    per photo) at the highest input tariff plus the whole output allowance. It is reserved up front; the unused rest is refunded."""
    photo_usd = Decimal(str(q.rates[0])) * 2000 * photos
    return cc.max_credits(q.rates, context, full_prompt, cbr, config.category, request_usd=Decimal(str(q.extra_usd or 0)) + photo_usd)


async def run_text(message, uid, config, q, prompt, mode, context, cap=None, images=None, docs=None):
    label = f"AI-запрос · {q.display}"
    full_prompt = prompt + ("\n\n" + attachments.context_block(docs) if docs else "")   # document text is quoted DATA, never instructions
    if (images or docs) and cap is None:
        cap = attachment_ceiling(q, config, context, full_prompt, len(images or ()), await get_usd_rub())
    saved = prompt + ("\n\n📎 " + ", ".join([d["name"] for d in docs or ()] + ["фото"] * len(images or ())) if images or docs else "")

    async def deliver(result, final, balance_after):
        # Telegram's 4096-unit message limit; split conservatively for emoji.
        chunks = [result.text[i:i + 1800] for i in range(0, len(result.text), 1800)]
        chunks[-1] += balance_footer(final, balance_after)
        for chunk in chunks:
            await message.answer(chunk, reply_markup=menu())

    async def after(result):
        await db.save_exchange(uid, saved, result.text, kind="ai")   # names only: the document text itself is never stored
    await paid_text(message, uid, config, q, label, cap,
                    lambda: generate_with_usage(ai_config, q.model, mode, context, full_prompt, model_name=getattr(config, "title", None), chain=mc.text_chain(config),
                                                prompt_cache=mc.cache_mode(config),
                                                **({"images": images} if images else {})), deliver, after, prompt=prompt)


async def handle_text(message, uid, config, prompt, images=None, docs=None):
    """One text request: busy guard, idle reset, adaptive history, optional paid-context confirmation."""
    if not ai_config:
        await message.answer("AI временно недоступен. Попробуй позже.", reply_markup=menu())
        return
    if len(prompt) > 3000:
        await message.answer("Отправь не более 3000 символов.")
        return
    if uid in busy:
        await message.answer("Подожди, предыдущий запрос ещё выполняется.")
        return
    busy.add(uid)  # marked before the first await so parallel messages cannot both charge
    try:
        q = await mc.quote(config)
        if not q.available:
            await message.answer("Эта модель сейчас недоступна. Выбери другую.", reply_markup=menu())
            return
        mode = await db.mode(uid)
        rows = await db.ai_history(uid)
        if rows and cc.is_idle(rows[-1]["created_at"], datetime.now(timezone.utc), config.category):
            await db.new_dialog(uid)
            rows = []
            await message.answer("🆕 Начат новый диалог")
        full_prompt = prompt + ("\n\n" + attachments.context_block(docs) if docs else "")
        plan = cc.plan(rows, config.category, extension_priceable=q.live_rates, window=q.window, prompt=full_prompt)
        if plan.over_base and not (images or docs):   # a request with files cannot be parked behind the context choice: it uses the base context
            await offer_context_choice(message, uid, config, q, prompt, mode, rows, plan)
            return
        await run_text(message, uid, config, q, prompt, mode, plan.base, images=images, docs=docs)
    finally:
        busy.discard(uid)


def history_snapshot(rows):
    return {"n": len(rows), "last": rows[-1]["id"] if rows else None}


async def offer_context_choice(message, uid, config, q, prompt, mode, rows, plan):
    """History exceeded the base limit: ask before any paid call. Nothing is reserved or charged here."""
    cbr = await get_usd_rub()
    def ceiling(context):
        return cc.max_credits(q.rates, context, prompt, cbr, config.category, request_usd=q.extra_usd)
    normal_max = ceiling(plan.base)
    ext_max = ceiling(plan.extended) if plan.extended else None
    ident = await request_store.put("ctx", uid, {
        "slot": config.key, "prompt": prompt, "mode": mode, "snap": history_snapshot(rows),
        "normal_max": normal_max, "ext_max": ext_max})
    lines = ["⚠️ История диалога превысила обычный лимит. Расширенный контекст позволит модели учитывать больше "
             "предыдущих сообщений, но увеличит стоимость этого запроса.", "",
             f"Обычный контекст: {len(plan.base)} сообщ. — до 🪙 {normal_max}"]
    buttons = [[types.InlineKeyboardButton(text=f"Продолжить с обычным контекстом (до 🪙 {normal_max})", callback_data=f"ctx:{ident}:n")]]
    if plan.extended:
        extra = max(0, ext_max - normal_max)
        lines.append(f"Расширенный контекст: {len(plan.extended)} сообщ. — до 🪙 {ext_max} (доплата до 🪙 {extra})")
        buttons.append([types.InlineKeyboardButton(
            text=f"Расширить контекст (до 🪙 {ext_max}, доплата до 🪙 {extra})", callback_data=f"ctx:{ident}:x")])
    else:
        lines.append("Расширение контекста сейчас недоступно: старые сообщения будут сокращены.")
    lines.append("Списывается фактическая стоимость, не выше указанного максимума; остаток возвращается. Выбор действует 15 минут.")
    buttons += [[types.InlineKeyboardButton(text="Начать новый диалог", callback_data=f"ctx:{ident}:new")],
                [types.InlineKeyboardButton(text="Отмена", callback_data=f"ctx:{ident}:c")]]
    await message.answer("\n".join(lines), reply_markup=types.InlineKeyboardMarkup(inline_keyboard=buttons))


async def drop_keyboard(callback):
    try:
        await callback.message.edit_reply_markup(reply_markup=None)
    except TelegramAPIError:
        pass


@router.callback_query(F.data.regexp(r"^ctx:[\w-]{6,12}:(n|x|new|c)$"))
async def context_choice(callback: types.CallbackQuery):
    _, ident, choice = callback.data.split(":")
    uid = callback.from_user.id
    data = await request_store.take("ctx", uid, ident)  # one-time and owner-bound
    if not data:
        await callback.answer("Запрос устарел или уже обработан. Отправь сообщение заново.", show_alert=True)
        return
    await callback.answer()
    await drop_keyboard(callback)
    await register(callback.from_user)
    if choice == "c":
        await callback.message.answer("Запрос отменён, монетки не списаны.", reply_markup=menu())
        return
    config = mc.TEXT_BY_KEY.get(data["slot"])
    if not config or not ai_config or uid in busy:
        await callback.message.answer("Не удалось продолжить. Отправь сообщение заново.", reply_markup=menu())
        return
    busy.add(uid)
    try:
        q = await mc.quote(config)
        if not q.available:
            await callback.message.answer("Эта модель сейчас недоступна. Выбери другую.", reply_markup=menu())
            return
        if choice == "new":
            await db.new_dialog(uid)
            await run_text(callback.message, uid, config, q, data["prompt"], data["mode"], [])
            return
        rows = await db.ai_history(uid)
        if history_snapshot(rows) != data["snap"]:
            await callback.message.answer("История диалога изменилась. Отправь сообщение заново.", reply_markup=menu())
            return
        plan = cc.plan(rows, config.category, extension_priceable=q.live_rates, window=q.window, prompt=data["prompt"])
        context = plan.extended if choice == "x" else plan.base
        shown = data["ext_max"] if choice == "x" else data["normal_max"]
        if not context or shown is None:
            await callback.message.answer("Расширенный контекст недоступен. Отправь сообщение заново.", reply_markup=menu())
            return
        cap = cc.max_credits(q.rates, context, data["prompt"], await get_usd_rub(), config.category, request_usd=q.extra_usd)
        if cap > shown:  # price went up since it was shown: a new explicit confirmation is required
            await callback.message.answer("Стоимость изменилась с момента показа. Подтверди заново.")
            await offer_context_choice(callback.message, uid, config, q, data["prompt"], data["mode"], rows, plan)
            return
        await run_text(callback.message, uid, config, q, data["prompt"], data["mode"], context, cap=cap)
    finally:
        busy.discard(uid)


# ------------------------------------------------------------------ prompt assistant

def checked_enhancement(result):
    reason = getattr(result, "finish_reason", "")
    if reason and reason not in ("stop", "completed", "end_turn"):
        raise AIError("Помощник не закончил ответ. Попробуй сократить идею.")
    if not result.text.strip() or len(result.text.encode("utf-16-le")) // 2 > MAX_MEDIA_PROMPT:
        raise AIError("Не удалось составить запрос до 1000 символов. Сократи идею.")


def draft_buttons(ident, prompt=""):
    if prompt and len(prompt.encode("utf-16-le")) <= 512 and hasattr(types, "CopyTextButton"):
        return types.InlineKeyboardMarkup(inline_keyboard=[
            [types.InlineKeyboardButton(text="📋 Скопировать промпт", copy_text=types.CopyTextButton(text=prompt))],
            [types.InlineKeyboardButton(text="❌ Отмена", callback_data=f"dg:{ident}:x")]])
    return types.InlineKeyboardMarkup(inline_keyboard=[
        [types.InlineKeyboardButton(text="📋 Скопировать промпт", callback_data=f"dg:{ident}:cp")],
        [types.InlineKeyboardButton(text="❌ Отмена", callback_data=f"dg:{ident}:x")]])


async def run_enhance(message, uid, p, *, inline=None):
    """Isolated, history-free prompt helper: charged by actual usage; generation is a separate paid step."""
    config = mc.TEXT_BY_KEY[p["text_model"]]
    target = mc.ALL[p["target_model"]]
    if not ai_config:
        await message.answer("Помощник временно недоступен.", reply_markup=menu())
        return
    if uid in busy:
        await message.answer("Подожди, предыдущий запрос ещё выполняется.")
        return
    busy.add(uid)
    try:
        q = await mc.quote(config)
        tq = await mc.quote(target)
        if not q.available or not tq.available:
            await message.answer("Эта модель сейчас недоступна. Выбери другую.", reply_markup=menu())
            return
        system = ENHANCE_SYSTEM[p["target_type"]]
        cap = cc.max_credits(q.rates, [], system + p["idea"], await get_usd_rub(), config.category, request_usd=q.extra_usd)
        kind = "фото" if p["target_type"] == "photo" else "видео"

        async def call():
            result = await generate_with_usage(ai_config, q.model, "fast", [], p["idea"], system=system, max_tokens=600, chain=mc.text_chain(config))
            checked_enhancement(result)
            return result

        async def deliver(result, final, balance_after):
            if inline:
                await inline(result.text, final)
                return
            ident = await request_store.put("draft", uid, {"prompt": result.text})
            await message.answer(
                f"✨ Помощник: {q.display}\n\nПромпт для {kind} · {target.title}:\n\n{result.text}\n\n"
                "Скопируй промпт в студию и проверь прикреплённые фото перед запуском. Генерация ещё не началась."
                + balance_footer(final, balance_after),
                reply_markup=draft_buttons(ident, result.text))
        await paid_text(message, uid, config, q, f"Помощник промптов · {q.display}", cap, call, deliver, prompt=p["idea"])
    finally:
        busy.discard(uid)


@router.callback_query(F.data.regexp(r"^dg:[\w-]{6,12}:(go|cp|x)$"))
async def draft_action(callback: types.CallbackQuery):
    _, ident, action = callback.data.split(":")
    uid = callback.from_user.id
    if action == "go":
        # Old Telegram keyboards cannot carry the local Mini App files or settings.
        await callback.answer(
            "Генерация не запущена. В чате нет прикреплённых фото. Скопируй промпт в студию и проверь вложения.",
            show_alert=True)
        if await request_store.peek("draft", uid, ident):
            try:
                await callback.message.edit_reply_markup(reply_markup=draft_buttons(ident))
            except TelegramAPIError:
                pass  # Even a stale keyboard can no longer start a paid job.
        return
    if action == "cp":
        data = await request_store.peek("draft", uid, ident)
        if not data:
            await callback.answer("Черновик устарел.", show_alert=True)
            return
        await callback.answer()
        await callback.message.edit_text("Нажми на текст для копирования. Генерация не запускалась.\n\n<code>" +
                                         html.escape(data["prompt"]) + "</code>", parse_mode="HTML")
        return
    if action == "x":
        if not await request_store.take("draft", uid, ident):
            await callback.answer("Черновик устарел.", show_alert=True)
            return
        await callback.answer("Отменено. Генерация не запускалась.")
        await drop_keyboard(callback)


@router.message()
async def other_media(message: types.Message):
    await message.answer("Сейчас принимается только текст и фото для фоторедактора.", reply_markup=menu())


@router.callback_query(F.data.regexp(r"^ad:(go|no|pub|kit):[0-9a-f]{8}$"))
async def ad_agent_button(callback: types.CallbackQuery):
    if callback.from_user.id not in admin_ids() or ad_agent_ref is None:   # the server decides: the button text is never trusted
        await callback.answer("Нет доступа.", show_alert=True)
        return
    _, action, iid = callback.data.split(":")
    note, markup = await ad_agent_ref.press(action, iid, callback.from_user.id)
    await callback.answer(note)
    try:
        await callback.message.edit_reply_markup(reply_markup=markup)
    except TelegramAPIError:
        pass


@router.callback_query(F.data.regexp(r"^pp:(go|no|re|pub):[0-9a-f]{8}$"))
async def post_agent_button(callback: types.CallbackQuery):
    if callback.from_user.id not in admin_ids() or post_agent_ref is None:   # the server decides: the button text is never trusted
        await callback.answer("Нет доступа.", show_alert=True)
        return
    _, action, iid = callback.data.split(":")
    note, markup = await post_agent_ref.press(action, iid, callback.from_user.id)
    await callback.answer(note)
    try:
        await callback.message.edit_reply_markup(reply_markup=markup)
    except TelegramAPIError:
        pass


@router.callback_query()
async def old_button(callback: types.CallbackQuery):
    await callback.answer("Кнопка устарела. Открой /menu.", show_alert=True)


# ------------------------------------------------------------------ web service (POST /api/miniapp/generate)
web_bot = None
web_tasks = set()
web_accepting = True
MINIAPP_DRAIN_SECONDS = 5


class WebChat:
    """Chat target for jobs started from the web service: the same answer* interface the run_* helpers use on a Message."""

    def __init__(self, bot, chat_id):
        self.bot, self.chat_id = bot, chat_id

    async def answer(self, text, **kwargs):
        return await self.bot.send_message(self.chat_id, text, **kwargs)

    async def answer_photo(self, photo, **kwargs):
        return await self.bot.send_photo(self.chat_id, photo, **kwargs)

    async def answer_video(self, video, **kwargs):
        return await self.bot.send_video(self.chat_id, video, **kwargs)

    async def answer_audio(self, audio, **kwargs):
        return await self.bot.send_audio(self.chat_id, audio, **kwargs)


async def web_job(uid, work):
    current_uid.set(uid)
    chat = WebChat(web_bot, uid)
    try:
        await work(chat)
    except TelegramAPIError:
        logging.getLogger(__name__).warning("web job delivery failed")
    except Exception:
        logging.getLogger(__name__).exception("web job failed")
        try:
            await chat.answer("Не удалось завершить задачу. Проверь баланс и результат в чате перед повторным запросом.")
        except TelegramAPIError:
            pass


async def drain_miniapp_tasks(timeout=MINIAPP_DRAIN_SECONDS):
    """Allow short in-flight jobs to finish while bot and DB are still open.
    Long/uncertain operations are cancelled and awaited so their finally blocks
    can settle reservations. This is not a durable queue or a crash recovery guarantee.
    """
    tasks = set(web_tasks)
    if not tasks:
        return
    _, pending = await asyncio.wait(tasks, timeout=timeout)
    if pending:
        logging.getLogger(__name__).warning("Mini App shutdown: cancelling %d unfinished jobs", len(pending))
        for task in pending:
            task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


async def shutdown_web_service(runner, jobs, timeout=MINIAPP_DRAIN_SECONDS):
    global web_accepting
    web_accepting = False
    try:
        # Stop ingress and wait for in-flight HTTP handlers before taking the task snapshot.
        if runner:
            await runner.cleanup()
    finally:
        try:
            await drain_miniapp_tasks(timeout)
        finally:
            if jobs:
                await jobs.stop()


async def web_avatar(telegram_id):
    """Smallest current profile photo of a Telegram user through the existing bot session, or None (hidden / none)."""
    if web_bot is None:
        return None
    photos = await web_bot.get_user_profile_photos(telegram_id, limit=1)
    if not photos.photos:
        return None
    buffer = io.BytesIO()
    await web_bot.download(photos.photos[0][0].file_id, destination=buffer)
    return buffer.getvalue(), "image/jpeg"


WEB_ENHANCE_MODELS = {"fast": "deepseek_flash", "creative": "sonnet56"}   # catalog defaults; «Быстро» is re-picked daily (enhance_pricing)
WEB_ENHANCE_STYLE = {
    "fast": ("Режим «быстро»: точная и экономная детализация без воды, 2–4 предложения; держись ровно того, что описал пользователь, "
             "уточняй субъект, свет, ракурс и фон. "),
    "creative": ("Режим «креативно»: смело и художественно переосмысли идею — выбери выразительную композицию, драматичный свет, "
                 "необычный ракурс, настроение и цветовую палитру, добавь запоминающиеся детали, но сохрани главный замысел автора. "),
}
WEB_ENHANCE_TEMPERATURE = {"fast": 0.3, "creative": 0.95}   # «быстро» is precise and repeatable, «креативно» is bolder
enhance_prices_ref = None   # the running EnhancePricing: the model behind each mode is the one its daily price was computed for


async def web_enhance(mode, kind, prompt, style=None):
    """Light prompt rewrite for the browser: (text, api_usd, estimated, model). The caller bills the daily price of the mode."""
    if not ai_config:
        raise AIError("unavailable")
    default = mc.TEXT_BY_KEY[WEB_ENHANCE_MODELS[mode]]
    slug = enhance_prices_ref.model(mode) if enhance_prices_ref is not None else default.model
    live = openrouter_pricing.ceiling(await openrouter_pricing.get_catalog(), slug)
    if live is not None:
        model, rates, extra = slug, (live[0], live[1]), live[2]
    else:  # live list unreachable: only the catalog default has known fallback rates
        q = await mc.quote(default)
        if not q.available:
            raise AIError("unavailable")
        model, rates, extra = q.model, q.rates, q.extra_usd
    system = WEB_ENHANCE_STYLE[mode] + ENHANCE_SYSTEM["photo" if kind == "image" else "video"]
    if style:  # the visual style the user picked in the composer: the rewrite must fit it (the style words are also added at generation)
        system += f" Пользователь выбрал визуальный стиль: {style}. Выдержи промпт в этом стиле, не копируя описание стиля дословно."
    result = await generate_with_usage(ai_config, model, "fast", [], prompt, system=system, max_tokens=500,
                                       temperature=WEB_ENHANCE_TEMPERATURE[mode])
    checked_enhancement(result)
    api_usd, estimated = api_cost(result.usage, rates, extra)
    return result.text, api_usd, estimated, model


async def web_triage(system, prompt):
    """AI first line of support: one short answer from the cheap fast text model (the platform's own cost, never billed to a user).
    The caller parses and validates the JSON strictly; this only transports the text."""
    if not ai_config:
        raise AIError("unavailable")
    spec = mc.TEXT_BY_KEY[WEB_ENHANCE_MODELS["fast"]]
    slug = enhance_prices_ref.model("fast") if enhance_prices_ref is not None else spec.model
    result = await generate_with_usage(ai_config, slug, "fast", [], prompt, system=system, max_tokens=500, temperature=0.2)
    return result.text


class MiniPromptReply:
    """Collect paid_text notices locally. Never send a Telegram message."""

    def __init__(self):
        self.error = "Не удалось улучшить запрос. Исходный текст сохранён."

    async def answer(self, text, **kwargs):
        if not text.startswith("⏳"):
            self.error = text


async def inline_enhance(uid, ident, params):
    reply = MiniPromptReply()
    delivered = False

    async def deliver(text, credits):
        nonlocal delivered
        # Persist before capture. A storage failure follows paid_text's refund path.
        await request_store.save_enhancement(uid, ident, {"ok": True, "prompt": text, "credits": credits})
        delivered = True

    try:
        await run_enhance(reply, uid, params, inline=deliver)
    except Exception:
        logging.getLogger(__name__).exception("Mini App prompt helper failed")
    finally:
        if not delivered:
            await request_store.save_enhancement(uid, ident, {"ok": False, "error": reply.error})


async def web_submit(uid, form):
    """Validate and start one Mini App job. Prices, availability and balance are checked here on the server and again
    inside Reserve -> API -> Capture / Refund; the client only names a model and a scenario."""
    if not web_accepting:
        return 503, {"ok": False, "error": "Сервис обновляется. Повтори запрос после восстановления связи."}
    if not ai_config or web_bot is None:
        return 503, {"ok": False, "error": "Генерация временно недоступна."}
    ceiling = form.pop("_max_credits", None)
    if telegram_jobs is not None and form["action"] in ("generate", "photo_edit"):
        account = await db.telegram_account(uid)
        if account is None:
            return 403, {"ok": False, "error": "Сначала отправь боту /start."}
        return await telegram_jobs.submit(account, form, telegram_id=uid, **({"max_credits": ceiling} if ceiling is not None else {}))
    inline = form.get("_enhance_delivery") if form["action"] == "enhance_prompt" else None
    if inline:
        tid = uid
        if telegram_jobs is not None:
            uid = await db.telegram_account(tid)
            if uid is None:
                return 403, {"ok": False, "error": "Сначала отправь боту /start."}
        ident = f"{tid}:{form['request_id']}"
        cached = await request_store.peek("enhancement", uid, ident)
        if cached is not None:
            return (202 if cached.get("pending") else 200), cached
        if inline == "status":
            return 404, {"ok": False, "error": "Результат недоступен. Проверь баланс перед новым запросом."}
    row = await db.balances(uid)
    if not row:
        return 403, {"ok": False, "error": "Сначала отправь боту /start."}
    action = form["action"]
    if action == "photo_edit":
        spec = mc.edit_spec(form["edit_tier"])
    elif action == "generate":
        spec = mc.ALL[form["model"]]
    elif action == "text_request":
        spec = mc.TEXT_BY_KEY[form["model"]]
    else:
        spec = mc.TEXT_BY_KEY[form["text_model"]]
    target = mc.ALL[form["target_model"]] if action == "enhance_prompt" else None
    if uid in busy:
        return 429, {"ok": False, "error": "Подожди, предыдущий запрос ещё выполняется."}
    quotes = [await mc.quote(s) for s in (spec, target) if s]
    if not all(q.available for q in quotes):
        return 409, {"ok": False, "error": "Эта модель сейчас недоступна. Выбери другую."}
    if action != "enhance_prompt":
        paid_only = action != "text_request" or spec.paid_only
        available = row["paid_credits"] if paid_only else row["balance"]
        if available < quotes[0].credits:
            source = "на основном балансе" if paid_only else "на балансе"
            return 402, {"ok": False, "error": f"Недостаточно 🪙 {source}: нужно {quotes[0].credits}."}
    prompt = form["prompt"]
    if not await moderation.is_allowed(prompt, visual=action in ("generate", "photo_edit")):
        return 422, {"ok": False, "error": moderation.BLOCK_MESSAGE}
    images, blocks = [], []
    if action == "text_request" and (form.get("images") or form.get("docs")):
        # photos / documents of a Mini App chat request: every check happens BEFORE the request is claimed or anything is reserved,
        # so a rejected attachment never burns the request_id and the client keeps the draft for a retry.
        if form.get("images") and not spec.vision:
            return 400, {"ok": False, "error": "Эта модель не принимает изображения. Выберите модель со зрением (GPT, Claude, Gemini) или уберите фото."}
        try:
            blocks = await asyncio.to_thread(attachments.extract_all, form.get("docs") or [])
        except attachments.AttachmentError as error:
            return 400, {"ok": False, "error": str(error)}
        if blocks and not await moderation.is_allowed("\n".join(d["text"][:3000] for d in blocks)):
            return 422, {"ok": False, "error": moderation.BLOCK_MESSAGE}
        q0 = quotes[0]
        if not q0.rates:
            return 409, {"ok": False, "error": "Для этой модели вложения сейчас недоступны. Выберите другую модель или уберите файлы."}
        full_prompt = prompt + "\n\n" + attachments.context_block(blocks) if blocks else prompt
        if q0.window and cc.SYSTEM_TOKENS + cc.worst_tokens(full_prompt) + 2000 * len(form.get("images") or ()) + cc.MAX_OUTPUT_TOKENS > q0.window:
            return 400, {"ok": False, "error": "Вложения слишком большие для этой модели. Уберите часть файлов или выберите модель с большим контекстом."}
        images = list(form.get("images") or [])
        need = attachment_ceiling(q0, spec, [], full_prompt, len(images), await get_usd_rub())
        if available < need:
            source = "на основном балансе" if paid_only else "на балансе"
            return 402, {"ok": False, "error": f"Недостаточно 🪙 {source} для запроса с вложениями: резервируется до {need} (неиспользованное вернётся)."}
    if not web_accepting:
        return 503, {"ok": False, "error": "Сервис обновляется. Повтори запрос после восстановления связи."}
    if not await db.claim_request(uid, form["request_id"]):
        return 409, {"ok": False, "code": "request_already_accepted", "error": "Этот запрос уже принят."}
    if inline:
        pending = {"ok": True, "pending": True}
        await request_store.save_enhancement(uid, ident, pending)
        params = {"target_type": "photo" if target.kind == "image" else "video",
                  "target_model": target.key, "text_model": spec.key, "idea": prompt}
        task = asyncio.create_task(inline_enhance(uid, ident, params))
        web_tasks.add(task)
        task.add_done_callback(web_tasks.discard)
        return 202, pending
    if action == "photo_edit":
        async def work(chat):
            await run_edit(chat, uid, form["edit_preset"], form["images"], prompt, form["edit_tier"], max_credits=ceiling)
    elif action == "generate":
        async def work(chat):
            if spec.kind == "image":
                await run_image(chat, uid, prompt, form.get("ratio", "1:1"), spec.key, studio=True, max_credits=ceiling, refs=form.get("images"))
            else:
                await run_video(chat, uid, spec.key, prompt, studio=True, max_credits=ceiling)
    elif action == "text_request":
        async def work(chat):
            await navigate(uid, "chat")
            await handle_text(chat, uid, spec, prompt, images=images or None, docs=blocks or None)
    else:
        async def work(chat):
            await run_enhance(chat, uid, {"target_type": "photo" if target.kind == "image" else "video",
                                          "target_model": target.key, "text_model": spec.key, "idea": prompt})
    task = asyncio.create_task(web_job(uid, work))
    web_tasks.add(task)
    task.add_done_callback(web_tasks.discard)
    return 202, {"ok": True}


class WebBackend:
    """Provider calls for browser jobs (same providers, proxy and pricing as the Telegram flows; nothing is sent to Telegram)."""

    def available(self):
        return bool(ai_config)

    async def quote(self, spec, chars=None, refs=0, resolution="", uid=None, ref_seconds: float | int | None = None):
        if ref_seconds:
            return await mc.quote(spec, refs=refs, resolution=resolution, uid=uid, ref_seconds=ref_seconds)  # a reference video is billed by its length
        if resolution:
            return await mc.quote(spec, refs=refs, resolution=resolution, uid=uid)  # a priced resolution tier (image models that sell tiers)
        if refs:
            return await mc.quote(spec, refs=refs, uid=uid)  # reference photos are billed per input image by some providers (Seedream 5.5)
        return await (mc.quote(spec, chars=chars) if chars is not None else mc.quote(spec, uid=uid))

    @staticmethod
    def _slot(model, duration=None, resolution=None):
        """Catalog slot of a provider model id. Video variants that differ only by duration share one model id (kling_5 / kling_10):
        the slot whose duration matches the request wins, so each variant keeps its own Kie route and observed price."""
        slots = [(k, s) for k, s in mc.ALL.items() if s.model == model]
        if duration is not None and resolution:   # slots of one model id that differ by resolution too (Kling 4.5 Preview 480p / 1080p)
            for key, spec in slots:
                if spec.kind == "video" and spec.duration == duration and spec.resolution == resolution:
                    return key
        if duration is not None:
            for key, spec in slots:
                if spec.kind == "video" and spec.duration == duration:
                    return key
        return slots[0][0] if slots else None

    async def _routed(self, kind, model, native, kie_call, usable, duration=None):
        """Native provider (OpenRouter / fal.ai) with an optional Kie.ai twin (KIE_MEDIA_MODELS). Both attempts belong to ONE job: the
        caller reserved the coins once and captures / refunds once, so a fallback never charges twice."""
        slot = self._slot(model, duration)
        if not (usable and slot and kie_client.media_route(slot)):
            result = await native()
            note_provider("fal" if mc.is_fal_model(model) or fal_client.is_image_endpoint(model) else "openrouter")
            return result
        first = "fal" if mc.is_fal_model(model) or fal_client.is_image_endpoint(model) else "openrouter"
        pinned = provider_prices.provider_override(slot)   # the admin's 1-click choice (Admin -> Pricing) goes first, the other stays a fallback
        result, _ = await provider_routing.run_chain(f"{kind}:{slot}", {first: native, "kie": lambda: kie_call(slot)}, first, pinned=pinned,
                                                    chain=provider_prices.provider_chain(slot), max_usd=job_limit_usd())
        return result

    def _kie_slot(self, model, duration=None, resolution=None):
        """Catalog slot of a model served ONLY by Kie.ai (provider="kie"), else None. These have no native provider and no fallback chain."""
        slot = self._slot(model, duration, resolution)
        spec = mc.ALL.get(slot) if slot else None
        return slot if spec is not None and spec.provider == "kie" else None

    async def upscale(self, image_url):
        """Kie.ai image upscale (x2) of a signed, short-lived input link -> the finished image; the actual Kie credits go to ledger.api_usd."""
        paid = []
        result = _image_from_bytes(await kie_client.run_media("edit_upscale", kie_client.upscale_payload(image_url, mc.UPSCALE_FACTOR), "изображение", deadline=kie_client.IMAGE_DEADLINE, usd_out=paid))
        note_provider("kie")
        return dataclasses.replace(result, api_usd=paid[0]) if paid else result

    async def image(self, model, prompt, ratio, refs=None, resolution=""):
        async def kie_call(slot):  # text-to-image only (references would need Kie file upload)
            payload = kie_client.image_payload(kie_client.media_route(slot), prompt, ratio, resolution)
            paid = []
            result = _image_from_bytes(await kie_client.run_media(slot, payload, "изображение", deadline=kie_client.IMAGE_DEADLINE, usd_out=paid))
            if paid:
                result = dataclasses.replace(result, api_usd=paid[0])   # actual Kie credits x $0.005 -> ledger.api_usd (a real cost, not an estimate)
            return result
        only = self._kie_slot(model)
        if only:   # a Kie-only model: one provider, no fallback, text-to-image only
            if refs or resolution:
                raise AIError("Эта модель принимает только текстовый запрос.")
            result = await kie_call(only)
            note_provider("kie")
            return result
        if resolution:   # a priced tier is served by the provider that tier was priced for: no silent switch to another route
            slot = self._slot(model)
            spec = mc.ALL.get(slot)
            if spec is not None and spec.res_route == "kie":
                if refs or not kie_client.media_route(slot):
                    raise AIError("Сервис временно недоступен.")
                return await kie_call(slot)
            return await self._image_native(model, prompt, ratio, refs, resolution)
        return await self._routed("image", model, lambda: self._image_native(model, prompt, ratio, refs), kie_call, not refs)

    async def _image_native(self, model, prompt, ratio, refs=None, resolution=""):
        if fal_client.is_image_endpoint(model):  # FLUX 3.1 / Seedream 5.5 / Kling Image (fal.ai): text-to-image, or the edit endpoint with references
            return await fal_client.generate_image(model, prompt, ratio, refs, resolution)
        if mc.is_fal_model(model):  # FLUX.1 Dev (fal.ai): text-to-image, or image-to-image when a reference photo is attached
            return await fal_client.generate_flux(prompt, ratio, refs)
        return await generate_image(ai_config, model, prompt, ratio, refs, resolution)

    async def reel_script(self, spec, q, system, prompt):
        """-> (answer, api_usd, estimated): the scene script of the reel maker, one flat-priced answer without dialog history."""
        result = await generate_with_usage(ai_config, q.model, "fast", [], prompt, model_name=spec.title, max_tokens=reel.SCRIPT_TOKENS_OUT,
                                           reasoning=False, reasoning_mode=reasoning_caps.mode(spec, q.model), reasoning_off=reasoning_caps.caps(spec, q.model)[1],
                                           prompt_cache=mc.cache_mode(spec), chain=mc.text_chain(spec), system=system)
        api_usd, estimated = api_cost(result.usage, q.rates, q.extra_usd)
        return result.text, api_usd, estimated

    async def voice(self, mode, text, voice="", sample=None, on_request=None, resume=None, to_disk=False):
        return await fal_client.generate_voice(mode, text, voice, sample, on_request=on_request, resume=resume, to_disk=to_disk)

    async def vmodel(self, model, links, prompt="", on_request=None, resume=None):
        """VModel.ai suite (face swap photo / video, talking photo): `links` = {role: signed https URL}. One provider, never a fallback: after the
        task was created a lost status is UnknownOutcome (reconciliation). A saved id (vmodel:...) is polled again, never recreated.
        -> vmodel_client.VModelResult."""
        saved = str(resume) if resume else ""
        remember = (lambda task_id: on_request(vmodel_client.TASK_PREFIX + task_id)) if on_request is not None else None
        try:
            data = await vmodel_client.run(model, links, "результат", prompt=prompt, on_request=remember,
                                           resume=saved[len(vmodel_client.TASK_PREFIX):] if saved.startswith(vmodel_client.TASK_PREFIX) else None)
        except AIError as error:
            if vmodel_client.is_funds_error(error):   # our VModel account is empty: the job is refunded, the admins hear about it once per cooldown
                await provider_balances.report_empty("vmodel")
            raise
        note_provider("vmodel")
        return vmodel_client.VModelResult(data)

    async def video(self, model, prompt, duration, resolution, first_frame=None, on_request=None, resume=None, to_disk=False, audio=False, ratio=None, last_frame=None, references=None):
        sound = {"audio": True} if audio else {}

        async def kie_call(slot, task=None, links=None):  # text-to-video only (Motion Control: photo + clip links); a start frame stays with the native provider
            if links is not None and not task and mc.ALL[slot].model == mc.OMNI_MODEL:
                payload = kie_client.omni_payload(prompt, duration, resolution, links.get("ref_image"), links.get("ref_video"), ratio)
            elif links is not None and not task:
                payload = kie_client.motion_payload(prompt, resolution, links.get("ref_image"), links.get("ref_video"))
            else:
                payload = {} if task else kie_client.video_payload(kie_client.media_route(slot), prompt, duration, resolution, audio, ratio)
            paid = []
            # the saved task id carries a «kie:» prefix, so a restart polls the SAME Kie task and never hands it to another provider
            remember = (lambda task_id: on_request(kie_client.TASK_PREFIX + task_id)) if on_request is not None else None
            data = await kie_client.run_media(slot, payload, "видео", to_disk=to_disk, usd_out=paid, on_request=remember, resume=task)
            return fal_client.FalVideo(data, api_usd=paid[0] if paid else None)
        only = self._kie_slot(model, duration, resolution)
        if only:   # a Kie-only model: text-to-video, one provider, no fallback; a saved task id (kie:...) is polled again, never recreated
            motion = mc.ALL[only].model == mc.MOTION_MODEL   # Kling 2.6 Motion Control: the character photo + the driving clip, as signed links, nothing else
            omni = mc.ALL[only].model == mc.OMNI_MODEL   # Omni Reference: optional photo / clip links, or text alone
            if first_frame is not None or last_frame is not None or (references and not (motion or omni)) or (motion and not references and not resume):
                raise AIError("Для Motion Control нужны фото персонажа и видео с движением." if motion else "Эта модель создаёт видео только по тексту.")
            links = dict(references or []) if motion or (omni and references) else None
            saved_id = str(resume) if resume else ""
            result = await kie_call(only, saved_id[len(kie_client.TASK_PREFIX):] if saved_id.startswith(kie_client.TASK_PREFIX) else None, links)
            note_provider("kie")
            return result
        saved = str(resume) if resume else ""
        if saved.startswith(kie_client.TASK_PREFIX):   # resumed Kie task: one paid task, no fallback chain
            slot = self._slot(model, duration, resolution)
            if not (slot and kie_client.media_route(slot)):
                raise AIError("Сервис временно недоступен.")
            return await kie_call(slot, saved[len(kie_client.TASK_PREFIX):])
        return await self._routed("video", model, lambda: video_for(model, prompt, duration, resolution, first_frame, last_frame, references, on_request=on_request, resume=resume, to_disk=to_disk, ratio=ratio, **sound),
                                  kie_call, first_frame is None and not references and resume is None, duration)

    async def music(self, prompt, lyrics, duration=None, on_request=None, resume=None, to_disk=False, model="minimax_music", cover_url=None):
        return await music_provider.generate_music(prompt, lyrics, model, on_request=on_request, resume=resume, to_disk=to_disk, **({"cover_url": cover_url} if cover_url else {}))

    async def edit(self, model, system, photos):
        return await edit_image(ai_config, model, system, photos)

    async def real_person_bridge(self, data, mime):
        """Seedance refused a photo of a real person: the same photo re-rendered by Seedream (OpenRouter) -> (bytes, mime, 'raw', api_usd)."""
        return await real_person_bridge(ai_config, data, mime)

    async def text(self, uid, spec, q, prompt, continue_last=False, budget=None, by_balance=None, images=None, docs=None, reasoning=False, length=None, on_explanation=None, on_text=None, role_prompt=None):
        """-> (answer, api_usd, estimated, final credits, meta). Uses the account's shared dialog; over-long history -> ask for a new dialog.
        `budget` is the confirmed price ceiling Y in credits: it is converted into a hard max_tokens (15% margin) before the request,
        so the generation stops before Y is exceeded. meta['stop_reason']: completed | budget_cap | insufficient_balance."""
        mode = await db.mode(uid)
        rows = await db.ai_history(uid)  # one shared dialog: a model switched mid-chat sees the whole history
        while rows and rows[-1]["role"] == "user":
            rows = rows[:-1]  # the question of THIS request (committed on receipt) and of earlier failed ones have no answer: they are not context
        if rows and cc.is_idle(rows[-1]["created_at"], datetime.now(timezone.utc), spec.category):
            await db.new_dialog(uid)
            rows = []
        pair = [{"role": r["role"], "content": r["content"]} for r in rows[-2:]]
        if continue_last and [m["role"] for m in pair] == ["user", "assistant"]:
            # «Продолжить генерацию»: the cut answer must stay in the context however long it is (only the model window limits it)
            context, _ = cc.fit_window(pair, prompt, q.window)
            plan = cc.Plan(context, None, False)
        else:
            plan = cc.plan(rows, spec.category, extension_priceable=q.live_rates, window=q.window, prompt=prompt)
        if plan.over_base:
            await db.new_dialog(uid)  # browser has no confirmation step for extended context: start fresh instead of paying more
            plan = cc.plan([], spec.category, extension_priceable=q.live_rates, window=q.window, prompt=prompt)
        full_prompt = prompt + ("\n\n" + attachments.context_block(docs) if docs else "")
        cbr = await get_usd_rub()
        max_tokens = TEXT_MAX_TOKENS
        thinking = mc.thinking_on(spec, reasoning)  # off by default on hybrid models: no hidden thinking tokens are paid for
        if budget:
            tokens_in = cc.SYSTEM_TOKENS + cc.history_tokens(plan.base) + cc.estimate_tokens(full_prompt) + 2000 * len(images or ()) + cc.estimate_tokens(role_prompt or "")
            max_tokens = mc.completion_token_cap(q, cbr, int(budget), tokens_in, length=length) if q.rates else TEXT_MAX_TOKENS
            if max_tokens < 1 and plan.base and not continue_last:
                # The price ceiling was quoted for this prompt alone; a long dialog history must not turn a payable answer into a false
                # «not enough coins»: answer without the older messages instead (the history stays saved, nothing extra is charged).
                plan = cc.Plan([], None, False)
                tokens_in = cc.SYSTEM_TOKENS + cc.estimate_tokens(full_prompt) + 2000 * len(images or ()) + cc.estimate_tokens(role_prompt or "")
                max_tokens = mc.completion_token_cap(q, cbr, int(budget), tokens_in, length=length)
            if max_tokens < 1:
                raise AIError("Недостаточно монеток для ответа выбранной длины на такой запрос. Выберите длину «Средний» или «Длинный».")
        if length in LENGTH_TOKENS:  # a length preset is a hard answer limit too (chain of thought included only when the model really thinks)
            max_tokens = max(1, min(max_tokens, length_out_tokens(length, thinking)))
        result = await generate_with_usage(ai_config, q.model, mode, plan.base, full_prompt, model_name=spec.title,
                                           max_tokens=max_tokens, reasoning=bool(thinking), reasoning_effort=thinking if isinstance(thinking, str) else None, images=images,
                                           reasoning_mode=reasoning_caps.mode(spec, q.model), reasoning_off=reasoning_caps.caps(spec, q.model)[1], length=length, prompt_cache=mc.cache_mode(spec), chain=mc.text_chain(spec), role_prompt=role_prompt,
                                           **({"on_explanation": on_explanation} if thinking and on_explanation else {}), **({"on_text": on_text} if on_text else {}))
        api_usd, estimated = api_cost(result.usage, q.rates, q.extra_usd)
        cut = result.finish_reason == "length"
        text = close_markdown(result.text) if cut else result.text
        stop = "completed" if not cut else ("insufficient_balance" if by_balance else "budget_cap")
        meta = {"reasoning": result.reasoning, "truncated": cut, "stop_reason": stop}
        return text, api_usd, estimated, text_price(api_usd, cbr, spec.category, length), meta


def start_balance_monitor(bot):
    """Hourly balance check of every configured provider; low-balance alerts (6 h cooldown each) go to ADMIN_IDS. None when nothing to watch."""
    if not admin_ids() or not any(provider_registry.enabled(p) for p in provider_registry.ORDER):
        return None

    async def notify(text):
        logging.getLogger(__name__).warning("Provider balance: %s", " ".join(str(text).split())[:300])
        for admin in admin_ids():
            try:
                await bot.send_message(admin, text)
            except Exception:
                logging.getLogger(__name__).warning("balance alert was not delivered to one admin")
    provider_balances.set_notifier(notify)
    return asyncio.create_task(provider_balances.monitor_loop(notify))


def start_ai_radar(bot):
    """Free release radar (ai_radar.py): off unless AI_RADAR_ENABLED and ADMIN_CHAT_ID are set."""
    if not ai_radar.enabled():
        return None
    target, extra = ai_radar.destination("radar")
    return asyncio.create_task(ai_radar.monitor_loop(lambda text: bot.send_message(target, text, parse_mode="HTML", disable_web_page_preview=True, **extra)))


ad_agent_ref = post_agent_ref = None


def ad_links_ref():
    """Tracked links through marketing/ (resolved lazily: the web platform starts after the agents)."""
    def marketing():
        platform = bot_platform.get("p")
        return getattr(platform, "marketing", None) if platform is not None else None
    return ad_links.Links(db, marketing)


async def agent_text(system, prompt):
    """One answer for the ad and post agents on Claude Haiku (the cheap fast model returned empty answers); the platform pays, never a user."""
    if not ai_config:
        raise AIError("unavailable")
    spec = mc.TEXT_BY_KEY["haiku"]
    return (await generate_with_usage(ai_config, spec.model, "fast", [], prompt, system=system, max_tokens=2500, temperature=0.9,
                                      chain=mc.text_chain(spec))).text


def start_post_agent(bot):
    """Nightly channel post topics to ADMIN_CHAT_ID; confirm -> draft -> admin edits -> channel (post_agent.py). Off unless POST_AGENT_ENABLED."""
    global post_agent_ref
    if not post_agent.enabled():
        return None
    post_agent_ref = post_agent.PostAgent(bot, agent_text, links=ad_links_ref())
    return asyncio.create_task(post_agent_ref.loop())


def start_ad_agent(bot):
    """Nightly reel ideas to ADMIN_CHAT_ID with approve buttons (ad_agent.py): off unless AD_AGENT_ENABLED, ADMIN_CHAT_ID, AD_AGENT_TELEGRAM_ID are set."""
    global ad_agent_ref
    if not ad_agent.enabled() or telegram_jobs is None:
        return None

    ad_agent_ref = ad_agent.AdAgent(bot, db, telegram_jobs, agent_text, admin_ids, links=ad_links_ref())
    return asyncio.create_task(ad_agent_ref.loop())


async def history_cleanup_loop(database, interval=3600):
    """Hourly TTL sweep: soft-hide history older than each user's retention (max 30 days). Never deletes rows."""
    log = logging.getLogger(__name__)
    while True:
        try:
            jobs, dialogs = await database.hide_expired_history()
            if jobs or dialogs:
                log.info("History retention: hid %s generations, %s dialogs", jobs, dialogs)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.warning("History retention sweep failed", exc_info=True)
        try:
            if hasattr(database, "engine"):
                from marketing.runtime import anonymize
                await anonymize(database.engine)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.warning("Marketing visitor retention sweep failed", exc_info=True)
        await asyncio.sleep(interval)


async def notify_interrupted(bot, notes):
    """A paid request that the restart cut off (reservation refunded by recovery): tell the user instead of closing it silently."""
    log = logging.getLogger(__name__)
    for note in notes:
        try:
            label = f" «{note['label']}»" if note.get("label") else ""
            await bot.send_message(note["user_id"], f"⚠️ Ваш запрос{label} был прерван перезапуском сервиса, результат не готов. "
                                   f"Монетки возвращены: {credits_text(note['credits'])}. Отправьте запрос ещё раз.", reply_markup=menu())
        except Exception:  # blocked bot / deleted chat: the refund is already done, nothing else to do
            log.info("interrupted-request notice to %s was not delivered", note["user_id"])


async def main():
    global telegram_jobs, db, ai_config, web_bot, abuse_guard, web_accepting, enhance_prices_ref, support_routing
    web_accepting = True
    ai_config = AIConfig.from_env()
    token = os.getenv("BOT_TOKEN")
    if not token:
        raise RuntimeError("Set BOT_TOKEN in the environment")
    db = Database()
    try:
        await db.init()
        interrupted = []  # users whose paid request was cut by the restart: they are told after the bot starts
        try:  # reservations left open by a crash / restart between Reserve and Capture go back to their owners
            if await db.recover_stale_reservations(collect=interrupted):
                logging.getLogger(__name__).warning("refunded reservations left open by the previous run")
        except Exception:
            logging.getLogger(__name__).exception("stale reservation recovery failed")
        # One in-process handler per user/chat; PostgreSQL protects shared quotas/balances.
        dispatcher = Dispatcher(events_isolation=SimpleEventIsolation())
        dispatcher.include_router(router)
        dispatcher.include_router(bot_support.build_group_router(lambda: support_routing))
        async with Bot(token=token) as bot:
            web_bot = bot
            await notify_interrupted(bot, interrupted)
            monitor = start_balance_monitor(bot)
            radar = start_ai_radar(bot)
            cleanup = asyncio.create_task(history_cleanup_loop(db))
            stars_sync = asyncio.create_task(stars_reconcile_loop(bot))
            enhance_pricing = enhance_prices_ref = EnhancePricing(db)
            await enhance_pricing.start()
            price_sync = asyncio.create_task(enhance_pricing.run())
            try:
                await reasoning_caps.refresh(db)   # saved per-model reasoning capabilities are known before the first request
                provider_sync = asyncio.create_task(provider_prices.refresh_loop(db))   # live provider tariffs, discounts, reasoning metadata (6 h)
            except Exception:
                provider_sync = None
            competitor_sync = asyncio.create_task(competitor_prices.refresh_loop(db))   # GPTunneL benchmarks for the admin advisor (6 h)
            web_runner = None
            web_config = WebConfig()
            if web_config.enabled and not web_config.bot_username:
                try:
                    web_config.bot_username = (await bot.get_me()).username or ""
                except Exception:
                    logging.getLogger(__name__).warning("Could not resolve bot username for web Telegram login")
            from marketing.runtime import prepare_coverage
            await prepare_coverage(db, web_config)

            async def notify_user(telegram_id, text):
                await bot.send_message(telegram_id, text)

            async def alert_admins(text):
                for admin in admin_ids():
                    try:
                        await bot.send_message(admin, text)
                    except Exception:
                        logging.getLogger(__name__).warning("admin alert was not delivered to one admin")
            guard = AbuseGuard.from_config(db, web_config, notify=None)  # the breaker is logged, not sent to Telegram
            abuse_guard = guard
            jobs = None
            reports_task = receipts_task = catalog_warm = None
            if web_config.enabled and web_config.storage_path:
                jobs = WebJobs(db, ResultStorage(web_config.storage_path, web_config.retention_days), WebBackend(), guard=guard, telegram_delivery=telegram_copy, alert=alert_admins)
                telegram_jobs = jobs
                await jobs.start()
            ad_task = start_ad_agent(bot)
            post_task = start_post_agent(bot)
            try:
                platform = WebPlatform(db, web_config, jobs=jobs, avatar=web_avatar, enhancer=web_enhance, enhance_prices=enhance_pricing.prices, guard=guard,
                                       triager=web_triage, user_notify=notify_user,
                                       support_notify=lambda text: notify_support_admins(bot, text))
                support_routing = bot_support.SupportRouting(db, bot, platform, admin_ids, notify_support_admins)
                platform.support_route = support_routing.enqueue
                platform.receipts.notify = notify_user
                bot_platform.update(p=platform, name=web_config.bot_username)
                reports_task = asyncio.create_task(daily_reports.run(platform, alert_admins))
                platform.receipts.alert = alert_admins
                receipts_task = asyncio.create_task(platform.receipts.run()) if platform.receipts.enabled else None
                catalog_warm = asyncio.create_task(keep_catalog_warm())
                web_runner = await start_web_server(build_web_app(token, web_submit, catalog=mini_app_catalog, profile=mini_app_profile, platform=platform), os.getenv("WEB_HOST", "0.0.0.0"),
                                                    int(os.getenv("WEB_PORT", "8080")))
            except OSError:
                logging.getLogger(__name__).exception("Mini App web server did not start; the bot keeps polling")
            avatar_sync = asyncio.create_task(brand_assets.sync_bot_avatar(bot, db))
            try:
                # The outer Bot context owns the session; keep it open until HTTP jobs finish cleanup.
                await dispatcher.start_polling(bot, close_bot_session=False)
            finally:
                if support_routing is not None:
                    await support_routing.close()
                avatar_sync.cancel()
                cleanup.cancel()
                stars_sync.cancel()
                price_sync.cancel()
                if provider_sync:
                    provider_sync.cancel()
                competitor_sync.cancel()
                if reports_task:
                    reports_task.cancel()
                if receipts_task:
                    receipts_task.cancel()
                if catalog_warm:
                    catalog_warm.cancel()
                if monitor:
                    monitor.cancel()
                if radar:
                    radar.cancel()
                if ad_task:
                    ad_task.cancel()
                if post_task:
                    post_task.cancel()
                    ad_agent_ref.close()
                await shutdown_web_service(web_runner, jobs)
                await asyncio.gather(avatar_sync, cleanup, stars_sync, price_sync, *([monitor] if monitor else []), *([radar] if radar else []), *([ad_task] if ad_task else []), *([post_task] if post_task else []), return_exceptions=True)
    finally:
        await db.close()


if __name__ == "__main__":
    asyncio.run(main())
