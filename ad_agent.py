"""Ad agent: every night proposes reel ideas to the admins in Telegram; a button runs the existing reel pipeline
(reel.submit: script + keyframes -> render) on the payer account, the finished video comes back to the same chat,
a second button posts it to the channel. Nothing is published or paid without a button press. Off unless AD_AGENT_ENABLED."""
import asyncio
import html
import json
import logging
import os
import re
import uuid
from datetime import datetime, timedelta, timezone

from aiogram import types

import ai_radar
import reel

log = logging.getLogger(__name__)
MSK = timezone(timedelta(hours=3))
POLL, JOB_TIMEOUT, TICK = 10, 30 * 60, 300
RECENT = 40
DEFAULT_LINK = "https://gptstudioai.ru/studio"
AI_MARK = "🎬 Ролик создан ИИ"
CAPTION_LIMIT = 1024
ACTIONS = ("go", "no", "pub")
SYSTEM = (
    "Ты креативный маркетолог сервиса GPT Studio: ИИ-студия (чат с нейросетями, фото, видео, музыка, голос) на русском языке. "
    "Придумай {n} разных идей коротких вертикальных рилсов для рекламы сервиса в Telegram-канале. Каждая идея — самостоятельный "
    "мини-сюжет с сильным хуком в первые 2 секунды, показывающий пользу или вау-эффект генерации. Без упоминаний цен, скидок, "
    "гарантий результата, криптовалют и названий сторонних нейросетей. Не повторяй недавние идеи. "
    "Верни ТОЛЬКО JSON-массив из {n} объектов с полями: title (до 60 символов), hook (до 120), idea (сюжет для генератора рилса, "
    "до 600 символов, по-русски), genre (одно из: {genres}), post (текст поста до 500 символов, без ссылок)."
)


def _on(name):
    return os.getenv(name, "").strip().lower() in ("1", "true", "yes", "on")


def _int(name, default, low=1, high=100):
    raw = os.getenv(name, "").strip()
    return min(high, max(low, int(raw))) if raw.isdigit() else default


def payer_telegram_id():
    raw = os.getenv("AD_AGENT_TELEGRAM_ID", "").strip()
    return int(raw) if raw.isdigit() else None


def channel_id():
    raw = os.getenv("AD_CHANNEL_ID", "").strip()
    return int(raw) if raw.lstrip("-").isdigit() else None


def enabled():
    return _on("AD_AGENT_ENABLED") and ai_radar.chat_id() is not None and payer_telegram_id() is not None


def video_model():
    value = os.getenv("AD_AGENT_VIDEO", "").strip()
    return value if value in reel.VIDEO_CHOICES else reel.VIDEO_SLOT


def state_path():
    return os.getenv("AD_AGENT_STATE", "data/ad_agent_state.json")


def load_state(path=None):
    try:
        with open(path or state_path(), encoding="utf-8") as f:
            data = json.load(f)
        return {"day": str(data.get("day", "")), "ideas": dict(data.get("ideas") or {}), "runs": dict(data.get("runs") or {}),
                "recent": list(data.get("recent") or [])}
    except (OSError, ValueError, TypeError, AttributeError):
        return {"day": "", "ideas": {}, "runs": {}, "recent": []}


def save_state(state, path=None):
    path = path or state_path()
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    state["recent"] = state["recent"][-RECENT:]
    keep = sorted(state["ideas"], key=lambda k: state["ideas"][k].get("created", ""))[-60:]
    state["ideas"] = {k: state["ideas"][k] for k in keep}
    state["runs"] = dict(sorted(state["runs"].items())[-7:])
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False)
    os.replace(tmp, path)


def parse_ideas(text, limit=5):
    """Strictly validated ideas from the model's JSON; anything malformed is dropped."""
    match = re.search(r"\[.*\]", text or "", re.S)
    try:
        raw = json.loads(match.group(0)) if match else []
    except ValueError:
        return []
    out = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        fields = {k: " ".join(str(item.get(k) or "").split()) for k in ("title", "hook", "idea", "genre", "post")}
        if not (fields["title"] and fields["idea"] and fields["post"]):
            continue
        out.append({"title": fields["title"][:60], "hook": fields["hook"][:120], "idea": fields["idea"][:600],
                    "genre": fields["genre"] if fields["genre"] in reel.GENRES else "cinema", "post": fields["post"][:500]})
    return out[:limit]


def card(idea):
    return (f"💡 <b>{html.escape(idea['title'])}</b>\n🎣 {html.escape(idea['hook'])}\n\n{html.escape(idea['idea'])}\n\n"
            f"📝 <i>{html.escape(idea['post'])}</i>\n\n🎞 {html.escape(reel.GENRES[idea['genre']]['title'])} · 9:16")


def keyboard(iid, *, publish=False):
    if publish:
        rows = [[("📢 Опубликовать в канал", "pub")]]
    else:
        rows = [[("✅ Сделать", "go"), ("❌ Пропустить", "no")]]
    return types.InlineKeyboardMarkup(inline_keyboard=[[types.InlineKeyboardButton(text=t, callback_data=f"ad:{a}:{iid}") for t, a in row] for row in rows])


def caption(idea, link=None, *, with_link=False):
    text = f"{idea['post']}\n\n{AI_MARK}"
    if with_link:
        text += f"\n👉 {link or os.getenv('AD_AGENT_LINK', '').strip() or DEFAULT_LINK}"
    return text[:CAPTION_LIMIT]


class AdAgent:
    def __init__(self, bot, db, jobs, llm, admins, *, path=None):
        self.bot, self.db, self.jobs, self.llm, self.admins = bot, db, jobs, llm, admins
        self.path, self.lock, self.tasks = path, asyncio.Lock(), set()
        self.state = load_state(path)
        for idea in self.state["ideas"].values():
            if idea.get("status") == "running":
                idea["status"] = "interrupted"   # the restart cut our waiting; the provider jobs themselves are settled by WebJobs
        self._save()

    def _save(self):
        save_state(self.state, self.path)

    async def _tell(self, text, **kwargs):
        target = ai_radar.chat_id()
        try:
            return await self.bot.send_message(target, text, parse_mode="HTML", **kwargs)
        except Exception:
            log.warning("ad agent message was not delivered", exc_info=True)

    # ---- nightly proposals
    async def propose(self):
        recent = "; ".join(self.state["recent"][-20:]) or "нет"
        system = SYSTEM.format(n=_int("AD_AGENT_IDEAS", 5, 1, 8), genres=", ".join(reel.GENRES))
        ideas = parse_ideas(await self.llm(system, f"Недавние идеи (не повторять): {recent}"), _int("AD_AGENT_IDEAS", 5, 1, 8))
        if not ideas:
            log.warning("ad agent got no valid ideas")
            return 0
        now = datetime.now(MSK).isoformat()
        for idea in ideas:
            iid = uuid.uuid4().hex[:8]
            self.state["ideas"][iid] = {**idea, "status": "new", "created": now}
            self.state["recent"].append(idea["title"])
            await self._tell(card(idea), reply_markup=keyboard(iid))
        self._save()
        return len(ideas)

    async def loop(self):
        hour = _int("AD_AGENT_HOUR", 3, 0, 23)
        while True:
            try:
                now = datetime.now(MSK)
                if self.state["day"] != now.date().isoformat() and now.hour >= hour:
                    self.state["day"] = now.date().isoformat()   # before sending: a crash loses a day rather than duplicating it
                    self._save()
                    await self.propose()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.warning("ad agent proposal failed", exc_info=True)
            await asyncio.sleep(TICK)

    # ---- buttons (the caller has already checked that the pressing user is an admin)
    async def press(self, action, iid):
        """(toast, new reply markup or None to clear)."""
        async with self.lock:
            idea = self.state["ideas"].get(iid)
            if idea is None or action not in ACTIONS:
                return "Идея не найдена", None
            if action == "no":
                if idea["status"] != "new":
                    return "Уже обработано", None
                idea["status"] = "skipped"
                self._save()
                return "Пропущено", None
            if action == "go":
                if idea["status"] != "new":
                    return "Уже запущено или обработано", None
                today = datetime.now(MSK).date().isoformat()
                if self.state["runs"].get(today, 0) >= _int("AD_AGENT_MAX_RUNS_PER_DAY", 3, 1, 20):
                    return "Суточный лимит запусков исчерпан", keyboard(iid)
                self.state["runs"][today] = self.state["runs"].get(today, 0) + 1
                idea["status"] = "running"
                self._save()
                task = asyncio.create_task(self.make(iid))
                self.tasks.add(task)
                task.add_done_callback(self.tasks.discard)
                return "Запускаю генерацию…", None
            if idea["status"] != "ready" or not idea.get("file") or channel_id() is None:
                return ("Канал не настроен" if channel_id() is None else "Ролик не готов или уже опубликован"), None
            idea["status"] = "publishing"
            self._save()
        try:
            await self.bot.send_video(channel_id(), types.FSInputFile(self.jobs.storage.path(idea["file"])),
                                      caption=caption(idea, with_link=True))
        except Exception:
            log.warning("ad agent publish failed", exc_info=True)
            async with self.lock:
                idea["status"] = "ready"
                self._save()
            return "Не удалось опубликовать, попробуйте ещё раз", keyboard(iid, publish=True)
        async with self.lock:
            idea["status"] = "published"
            self._save()
        return "Опубликовано ✅", None

    # ---- generation through the regular reel pipeline
    async def wait(self, gid):
        for _ in range(JOB_TIMEOUT // POLL):
            job = await self.db.job_by_id(gid)
            if job and job["status"] == "succeeded":
                return job
            if job and job["status"] in ("failed", "cancelled", "refunded"):
                return None
            await asyncio.sleep(POLL)
        return None

    async def make(self, iid):
        idea = self.state["ideas"][iid]
        title = html.escape(idea["title"])
        try:
            uid = await self.db.telegram_account(payer_telegram_id())
            if uid is None:
                raise RuntimeError("payer account not found")
            spent = 0
            vmodel = video_model()
            status, body = await reel.submit(self.jobs, uid, {
                "action": reel.DRAFT, "request_id": str(uuid.uuid4()), "prompt": idea["idea"], "ratio": "9:16",
                "count": reel.DEFAULT_SCENES, "model": reel.IMAGE_SLOT, "genre": idea["genre"], "hero": False, "variants": 1, "vmodel": vmodel})
            if status != 202:
                raise RuntimeError(body.get("error", "draft was refused"))
            draft = await self.wait(body["generation_id"])
            if draft is None:
                raise RuntimeError("draft failed")
            spent += draft.get("charged_credits") or 0
            status, body = await reel.submit(self.jobs, uid, {
                "action": reel.RENDER, "request_id": str(uuid.uuid4()), "prompt": "", "draft": body["generation_id"],
                "voice": reel.mc.DEFAULT_VOICE, "model": vmodel, "subs": True})
            if status != 202:
                raise RuntimeError(body.get("error", "render was refused"))
            video = await self.wait(body["generation_id"])
            if video is None:
                raise RuntimeError("render failed")
            spent += video.get("charged_credits") or 0
            result = video.get("result")
            result = json.loads(result) if isinstance(result, str) else (result or {})
            files = ((result.get("stored") or {}).get("files")) or []
            file = next((f for f in files if str(f.get("mime", "")).startswith("video/")), None)
            if file is None:
                raise RuntimeError("no video in the result")
            idea["file"], idea["spent"], idea["status"] = file["key"], spent, "ready"
            self._save()
            await self.bot.send_video(ai_radar.chat_id(), types.FSInputFile(self.jobs.storage.path(file["key"])),
                                      caption=caption(idea) + f"\n\nСписано: {spent} 🪙", reply_markup=keyboard(iid, publish=True))
        except asyncio.CancelledError:
            raise
        except Exception as error:
            log.warning("ad agent generation failed", exc_info=True)
            idea["status"] = "failed"
            self._save()
            await self._tell(f"⚠️ Не удалось сделать «{title}»: {html.escape(str(error)[:200])}\nРезерв по неудавшимся заданиям возвращается автоматически.")

    def close(self):
        for task in list(self.tasks):
            task.cancel()
