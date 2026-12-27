"""Post agent: every night proposes channel post topics to the admins in Telegram; the admin confirms one, the agent writes the post,
the admin edits it (a reply to the draft: an instruction for the AI, or "=" + a replacement text), a button publishes it to the channel.
Nothing is published without a button press. Text only, billed to the platform like the other cheap helper prompts. Off unless POST_AGENT_ENABLED."""
import asyncio
import html
import json
import logging
import os
import re
import uuid
from datetime import datetime

from aiogram import types

import ad_agent
import ai_radar

log = logging.getLogger(__name__)
ACTIONS = ("go", "no", "re", "pub")
MAX_POST = 1500
IDEAS_SYSTEM = (
    "Ты редактор Telegram-канала сервиса GPT Studio: ИИ-студия (чат с нейросетями, фото, видео, музыка, голос) на русском языке. "
    "Предложи {n} разных тем постов для канала: польза, лайфхак, пример применения, закулисье. Без цен, скидок, гарантий результата, "
    "криптовалют и названий сторонних нейросетей. Не повторяй недавние темы. "
    "Верни ТОЛЬКО JSON-массив из {n} объектов с полями: title (до 60 символов), angle (о чём пост и какая мысль, до 200 символов)."
)
POST_SYSTEM = (
    "Напиши пост для Telegram-канала сервиса GPT Studio на русском языке: до 900 символов, живо и по делу, максимум один-два эмодзи, "
    "без Markdown и HTML-разметки, без ссылок, цен, скидок, гарантий результата, криптовалют и названий сторонних нейросетей. "
    "Верни только текст поста."
)


def enabled():
    return ad_agent._on("POST_AGENT_ENABLED") and ai_radar.destination("post")[0] is not None


def state_path():
    return os.getenv("POST_AGENT_STATE", "data/post_agent_state.json")


def load_state(path=None):
    try:
        with open(path or state_path(), encoding="utf-8") as f:
            data = json.load(f)
        return {"day": str(data.get("day", "")), "ideas": dict(data.get("ideas") or {}), "picks": dict(data.get("picks") or {}),
                "recent": list(data.get("recent") or []), "msgs": dict(data.get("msgs") or {})}
    except (OSError, ValueError, TypeError, AttributeError):
        return {"day": "", "ideas": {}, "picks": {}, "recent": [], "msgs": {}}


def save_state(state, path=None):
    path = path or state_path()
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    state["recent"] = state["recent"][-ad_agent.RECENT:]
    keep = sorted(state["ideas"], key=lambda k: state["ideas"][k].get("created", ""))[-60:]
    state["ideas"] = {k: state["ideas"][k] for k in keep}
    state["msgs"] = {m: i for m, i in state["msgs"].items() if i in state["ideas"]}
    state["picks"] = dict(sorted(state["picks"].items())[-7:])
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False)
    os.replace(tmp, path)


def parse_topics(text, limit=5):
    match = re.search(r"\[.*\]", text or "", re.S)
    try:
        raw = json.loads(match.group(0)) if match else []
    except ValueError:
        return []
    out = []
    for item in raw if isinstance(raw, list) else []:
        if isinstance(item, dict):
            title, angle = (" ".join(str(item.get(k) or "").split()) for k in ("title", "angle"))
            if title and angle:
                out.append({"title": title[:60], "angle": angle[:200]})
    return out[:limit]


def clean(text):
    text = (text or "").strip()
    return text if 1 <= len(text) <= MAX_POST else ""


def keyboard(iid, stage):
    rows = {"idea": [("✅ Этот пост", "go"), ("❌ Пропустить", "no")],
            "draft": [("📢 В канал", "pub"), ("🔄 Заново", "re"), ("❌", "no")]}[stage]
    return types.InlineKeyboardMarkup(inline_keyboard=[[types.InlineKeyboardButton(text=t, callback_data=f"pp:{a}:{iid}") for t, a in rows]])


def draft_text(post):
    return f"{post['text']}\n\n— — —\n✏️ Ответьте на это сообщение: текст-пожелание («короче», «добавь пример») перепишет пост, "\
           f"а текст с «=» в начале заменит его целиком."


class PostAgent:
    def __init__(self, bot, llm, *, path=None, links=None):
        self.bot, self.llm, self.path, self.lock, self.links = bot, llm, path, asyncio.Lock(), links
        self.state = load_state(path)
        for post in self.state["ideas"].values():
            if post.get("status") == "drafting":
                post["status"] = "new"   # the restart cut the writing: the topic can be picked again
        self._save()

    def _save(self):
        save_state(self.state, self.path)

    async def _send(self, text, markup=None, *, plain=False):
        try:
            target, extra = ai_radar.destination("post")
            return await self.bot.send_message(target, text, reply_markup=markup, **extra, **({} if plain else {"parse_mode": "HTML"}))
        except Exception:
            log.warning("post agent message was not delivered", exc_info=True)

    async def propose(self):
        n = ad_agent._int("POST_AGENT_IDEAS", 5, 1, 8)
        recent = "; ".join(self.state["recent"][-20:]) or "нет"
        topics = parse_topics(await self.llm(IDEAS_SYSTEM.format(n=n), f"Недавние темы (не повторять): {recent}"), n)
        if not topics:
            log.warning("post agent got no valid topics")
            return 0
        now = datetime.now(ad_agent.MSK).isoformat()
        for topic in topics:
            iid = uuid.uuid4().hex[:8]
            self.state["ideas"][iid] = {**topic, "status": "new", "created": now, "text": ""}
            self.state["recent"].append(topic["title"])
            await self._send(f"📝 <b>{html.escape(topic['title'])}</b>\n{html.escape(topic['angle'])}", keyboard(iid, "idea"))
        self._save()
        return len(topics)

    async def loop(self):
        hour = ad_agent._int("POST_AGENT_HOUR", 4, 0, 23)
        while True:
            try:
                now = datetime.now(ad_agent.MSK)
                if self.state["day"] != now.date().isoformat() and now.hour >= hour:
                    self.state["day"] = now.date().isoformat()   # before sending: a crash loses a day rather than duplicating it
                    self._save()
                    await self.propose()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.warning("post agent proposal failed", exc_info=True)
            await asyncio.sleep(ad_agent.TICK)

    async def write(self, post, instruction=None):
        """The post text (empty when the model fails or answers out of bounds)."""
        if instruction is None:
            prompt = f"Тема: {post['title']}\nО чём: {post['angle']}"
        else:
            prompt = f"Текущий текст поста:\n{post['text']}\n\nПравка от редактора: {instruction}\nПерепиши пост с учётом правки."
        return clean(await self.llm(POST_SYSTEM, prompt))

    async def show(self, iid):
        post = self.state["ideas"][iid]
        sent = await self._send(draft_text(post), keyboard(iid, "draft"), plain=True)
        if sent is not None:
            self.state["msgs"][str(sent.message_id)] = iid
        self._save()

    async def press(self, action, iid, actor=None):
        """(toast, new reply markup or None to clear). The caller has already checked that the pressing user is an admin."""
        async with self.lock:
            post = self.state["ideas"].get(iid)
            if post is None or action not in ACTIONS:
                return "Тема не найдена", None
            if action == "no":
                if post["status"] in ("published", "skipped"):
                    return "Уже обработано", None
                post["status"] = "skipped"
                self._save()
                return "Пропущено", None
            if action == "pub":
                if post["status"] != "draft" or not post["text"] or ad_agent.channel_id() is None:
                    return ("Канал не настроен" if ad_agent.channel_id() is None else "Пост не готов или уже опубликован"), None
                post["status"] = "publishing"
                self._save()
            else:
                if post["status"] not in (("new",) if action == "go" else ("draft",)):
                    return "Уже запущено или обработано", None
                today = datetime.now(ad_agent.MSK).date().isoformat()
                if action == "go" and self.state["picks"].get(today, 0) >= ad_agent._int("POST_AGENT_MAX_PER_DAY", 3, 1, 20):
                    return "Суточный лимит постов исчерпан", keyboard(iid, "idea")
                if action == "go":
                    self.state["picks"][today] = self.state["picks"].get(today, 0) + 1
                post["status"] = "drafting"
                self._save()
        if action == "pub":
            link = None
            if self.links is not None and actor is not None:
                link = await self.links.make(actor, platform_name="Telegram-канал", source="telegram", medium="social", content=f"post-{iid}", creative=post["title"])
            link = link or os.getenv("POST_AGENT_LINK", "").strip()
            try:
                await self.bot.send_message(ad_agent.channel_id(), post["text"] + (f"\n\n{link}" if link else ""))
            except Exception:
                log.warning("post agent publish failed", exc_info=True)
                post["status"] = "draft"
                self._save()
                return "Не удалось опубликовать, попробуйте ещё раз", keyboard(iid, "draft")
            post["status"] = "published"
            self._save()
            return "Опубликовано ✅", None
        asyncio.create_task(self._draft(iid))
        return "Пишу пост…", None

    async def _draft(self, iid, instruction=None, verbatim=None):
        post = self.state["ideas"][iid]
        try:
            text = clean(verbatim) if verbatim is not None else await self.write(post, instruction)
            if not text:
                raise ValueError("empty or too long")
            post["text"], post["status"] = text, "draft"
            await self.show(iid)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.warning("post agent writing failed", exc_info=True)
            post["status"] = "draft" if post.get("text") else "new"
            self._save()
            await self._send("⚠️ Не получилось написать пост, нажмите кнопку ещё раз." if not post.get("text") else
                             f"⚠️ Не получилось применить правку (текст до {MAX_POST} символов). Прежняя версия остаётся выше.", plain=True)

    def owns(self, message_id):
        return str(message_id) in self.state["msgs"]

    async def edit(self, message_id, text):
        """An admin replied to a draft: "=text" replaces it, any other text is an instruction for the AI."""
        iid = self.state["msgs"].get(str(message_id))
        post = self.state["ideas"].get(iid)
        if post is None or post["status"] != "draft":
            return False
        post["status"] = "drafting"
        verbatim = text[1:].strip() if text.startswith("=") else None
        asyncio.create_task(self._draft(iid, instruction=text, verbatim=verbatim))
        return True
