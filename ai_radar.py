"""Zero-cost AI model & news radar: free feeds + OpenRouter model lists -> template alert to ADMIN_CHAT_ID. No paid/LLM calls."""
import asyncio
import html
import json
import logging
import os
import re
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

import aiohttp

log = logging.getLogger(__name__)
INTERVAL = 20 * 60
STUDIO_URL = "https://gptstudioai.ru/studio"
OPENROUTER = "https://openrouter.ai/api/v1"
DEFAULT_FEEDS = ("https://openai.com/news/rss.xml,https://deepmind.google/blog/rss.xml,"
                 "https://huggingface.co/blog/feed.xml,https://www.anthropic.com/rss.xml")
HF_PAPERS = "https://huggingface.co/api/daily_papers"
KEYWORDS = re.compile(
    r"\b(new model|introducing|launch(?:es|ed)?|releas(?:e|es|ed)|open[- ]weights?|weights|api (?:launch|available)|"
    r"now available|text[- ]to[- ](?:video|image|speech)|video model|image model|audio model|"
    r"релиз|выш(?:ла|ел)|запуст|новая модель|веса)\b", re.I)
SEEN_LIMIT = 3000
MAX_AGE_DAYS = 7
DEDUP_WINDOW = 48 * 3600  # one announcement per model version across all sources
TIERS = ("opus", "sonnet", "haiku", "fable")
FAMILIES = ("claude", *TIERS, "gpt", "gemini", "gemma", "grok", "llama", "qwen", "deepseek", "mistral", "kimi", "glm", "kling",
            "veo", "sora", "seedance", "seedream", "wan", "hailuo", "happywan", "pixverse", "runway", "flux", "suno", "imagen")
VARIANTS = {*TIERS, "mini", "nano", "pro", "flash", "lite", "max", "turbo", "fast", "codex", "image", "video", "audio",
            "coder", "scout", "maverick", "sol", "terra", "luna"}
_TOKEN = re.compile(r"[a-z]+|\d+(?:\.\d+)*[a-z]?")


def enabled():
    return os.getenv("AI_RADAR_ENABLED", "").strip().lower() in ("1", "true", "yes", "on") and destination("radar")[0] is not None


def chat_id():
    raw = os.getenv("ADMIN_CHAT_ID", "").strip()
    return int(raw) if raw.lstrip("-").isdigit() else None


TOPIC_ENV = {"ad": "AD_AGENT_TOPIC_ID", "post": "POST_AGENT_TOPIC_ID", "radar": "RADAR_TOPIC_ID"}


def destination(kind):
    """(chat id, send kwargs) for an admin-facing agent: its forum topic in ADMIN_FORUM_CHAT_ID, else the private ADMIN_CHAT_ID."""
    raw = os.getenv("ADMIN_FORUM_CHAT_ID", "").strip()
    if not raw.lstrip("-").isdigit():
        return chat_id(), {}
    topic = os.getenv(TOPIC_ENV[kind], "").strip()
    return int(raw), ({"message_thread_id": int(topic)} if topic.isdigit() and int(topic) > 1 else {})   # General (1) takes no thread id


def _proxy():
    return (os.getenv("HTTPS_PROXY") or os.getenv("https_proxy") or "").strip() or None


def state_path():
    return os.getenv("AI_RADAR_STATE", "data/ai_radar_state.json")


def load_state(path=None):
    try:
        with open(path or state_path(), encoding="utf-8") as f:
            data = json.load(f)
        return {"seen": list(data.get("seen", [])), "models": data.get("models") or None,
                "announced": dict(data.get("announced") or {})}
    except (OSError, ValueError, TypeError, AttributeError):
        return {"seen": [], "models": None, "announced": {}}


def save_state(state, path=None):
    path = path or state_path()
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    state["seen"] = state["seen"][-SEEN_LIMIT:]
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False)
    os.replace(tmp, path)


def matches_keywords(text):
    return bool(KEYWORDS.search(text or ""))


def model_mentions(text):
    """[(key, matched text)] for every versioned model named in text; "claude-sonnet-5-6" == "Sonnet 5.6"."""
    text = text or ""
    tokens = list(_TOKEN.finditer(text.lower()))
    out, i = [], 0
    while i < len(tokens):
        family = tokens[i].group()
        if family not in FAMILIES:
            i += 1
            continue
        start, end = tokens[i].start(), tokens[i].end()
        variants = {family} if family in TIERS else set()
        family = "claude" if family in TIERS else family
        version, j = [], i + 1
        while j < len(tokens):
            tok, gap = tokens[j].group(), text[end:tokens[j].start()]
            if gap.strip(" -_.:") or len(gap) > 2:
                break
            if tok in VARIANTS:
                variants.add(tok)
            elif tok == "v":
                pass
            elif tok[0].isdigit() and len(tok.split(".")[0]) <= 2 and (
                    not version or (version[-1][1] == j - 1 and gap == "-" and tok.isdigit())):
                version.append((tok, j))
            elif tok != "claude":
                break
            end = tokens[j].end()
            j += 1
        if version:
            number = re.sub(r"(\.0)+$", "", ".".join(t for t, _ in version))
            out.append(("|".join([family, number, *sorted(variants)]), text[start:end]))
        i = j
    return out


def model_keys(it):
    mid = it["key"][len("model:"):] if it["key"].startswith("model:") else ""
    text = mid.split("/")[-1].split(":")[0] if mid else it["title"]
    return list(dict.fromkeys(k for k, _ in model_mentions(text)))


def _price(value):
    try:
        return float(value) * 1_000_000
    except (TypeError, ValueError):
        return None


def parse_models(payload, kind):
    """{model_id: item} from an OpenRouter list answer; malformed entries are skipped."""
    out = {}
    for m in (payload or {}).get("data", []) if isinstance(payload, dict) else []:
        if isinstance(m, dict) and isinstance(m.get("id"), str) and m["id"]:
            out[m["id"]] = {"kind": kind, "name": str(m.get("name") or m["id"])[:120], "context": m.get("context_length"),
                            "pricing": m.get("pricing") if isinstance(m.get("pricing"), dict) else {}}
    return out


def diff_models(old, new):
    """New model ids (sorted). An empty/unknown baseline never reports anything (first run only seeds state)."""
    if not old:
        return []
    return sorted(k for k in new if k not in old)


def model_item(mid, info):
    p = info.get("pricing") or {}
    specs = []
    if info.get("kind") == "text":
        a, b = _price(p.get("prompt")), _price(p.get("completion"))
        if a is not None and b is not None:
            specs.append(f"${a:.2f} in / ${b:.2f} out per 1M tokens")
        if info.get("context"):
            specs.append(f"context {info['context']:,}")
    else:
        specs.append("video model")
    return {"key": f"model:{mid}", "badge": "OpenRouter", "title": info.get("name") or mid,
            "specs": ", ".join(specs), "url": f"https://openrouter.ai/{mid}"}


def parse_date(value):
    """RFC 822 (pubDate) or ISO 8601 (published/updated/<time datetime>) -> epoch seconds; None if absent/unparseable."""
    value = (value or "").strip()
    if not value:
        return None
    try:
        dt = parsedate_to_datetime(value)
    except (TypeError, ValueError, IndexError):
        try:
            dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def is_old(item, now=None):
    """True only when the item has a known date older than MAX_AGE_DAYS (undated items are kept)."""
    ts = item.get("ts")
    return ts is not None and ts < (time.time() if now is None else now) - MAX_AGE_DAYS * 86400


def parse_rss(xml_text, badge):
    items = []
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return items
    for el in root.iter():
        tag = el.tag.rsplit("}", 1)[-1]
        if tag not in ("item", "entry"):
            continue
        get = lambda n: next((c for c in el if c.tag.rsplit("}", 1)[-1] == n), None)
        t, link = get("title"), get("link")
        url = (link.get("href") or (link.text or "")) if link is not None else ""
        if t is not None and (t.text or "").strip() and url.strip():
            dates = [parse_date(c.text) for n in ("pubDate", "published", "updated") for c in [get(n)] if c is not None]
            items.append({"badge": badge, "title": t.text.strip()[:200], "url": url.strip(), "key": "url:" + url.strip(), "specs": "",
                          "ts": next((d for d in dates if d is not None), None)})
    return items


def parse_hf_papers(payload):
    out = []
    for row in payload if isinstance(payload, list) else []:
        paper = row.get("paper") if isinstance(row, dict) else None
        if isinstance(paper, dict) and paper.get("id") and paper.get("title"):
            url = f"https://huggingface.co/papers/{paper['id']}"
            out.append({"badge": "HF Papers", "title": str(paper["title"])[:200], "url": url, "key": "url:" + url, "specs": ""})
    return out


def parse_tg_preview(page, channel):
    out = []
    for m in re.finditer(r'data-post="([^"]+)"(.*?)(?=data-post="|\Z)', page, re.S):
        post, body = m.group(1), m.group(2)
        t = re.search(r'tgme_widget_message_text[^>]*>(.*?)</div>', body, re.S)
        if not t:
            continue
        text = " ".join(html.unescape(re.sub(r"<[^>]+>", " ", t.group(1))).split())
        if text:
            url = f"https://t.me/{post}"
            tm = re.search(r'<time[^>]*datetime="([^"]+)"', body)
            out.append({"badge": f"TG @{channel}", "title": text[:200], "url": url, "key": "url:" + url, "specs": "",
                        "ts": parse_date(tm.group(1)) if tm else None})
    return out


def pick(items, seen, *, filter_keywords=True):
    """Unseen items (deduped by key, also inside the batch); keyword filter applies to feed items, not model ids."""
    fresh, taken = [], set(seen)
    for it in items:
        if it["key"] in taken:
            continue
        if filter_keywords and not it["key"].startswith("model:") and not matches_keywords(it["title"]):
            continue
        taken.add(it["key"])
        fresh.append(it)
    return fresh


def format_alert(it):
    """Telegram HTML: admin header plus one <code> post template (tap to copy). Nothing is published automatically."""
    title = it["title"]
    if it["key"].startswith("model:"):
        name = title.split(": ", 1)[-1]  # "Anthropic: Claude Sonnet 5.6" -> "Claude Sonnet 5.6"
        highlight = "новая видеомодель" if it["specs"] == "video model" else "свежая версия — подробности и характеристики по ссылке выше"
        context = re.search(r"context ([\d,]+)", it["specs"])
        if context:
            highlight = f"помнит большой объём текста: контекст до {context.group(1).replace(',', ' ')} токенов"
    else:
        mentions = model_mentions(title)
        name = mentions[0][1] if mentions else title
        highlight = title if name != title else "свежий релиз в мире нейросетей"
    e = lambda v: html.escape(str(v), quote=False)
    post = "\n".join([
        f"🔥 В GPT Studio добавили {name}", "",
        "Коротко — чем интересна:",
        f"• {highlight}",
        "• Работает без VPN и зарубежных карт, с оплатой по факту за запросы", "",
        "Потестировать можно уже сейчас в Студии — в одном окне с фото, видео и музыкой 👇",
        STUDIO_URL])
    return "\n".join([
        f"📡 <b>Новая модель:</b> {e(name)}",
        f"💰 <b>Спеки:</b> {e(it.get('specs') or 'не указаны')}",
        f"🔗 <b>Источник:</b> {e(it['url'])}", "",
        f"<code>{e(post)}</code>"])


MAX_ALERTS = 6      # per poll cycle
SEND_DELAY = 1.2     # seconds between Telegram sends


async def _get(session, url, as_json=False):
    async with session.get(url, proxy=_proxy(), timeout=aiohttp.ClientTimeout(total=25), headers={"User-Agent": "Mozilla/5.0 GPTStudioRadar"}) as r:
        if r.status != 200:
            raise ValueError(f"HTTP {r.status}")
        return json.loads(await r.text()) if as_json else await r.text()


async def collect(session, state):
    """-> (items, models). Each source fails independently."""
    items, models = [], {}
    for kind, path in (("text", "/models"), ("video", "/videos/models")):
        try:
            models.update(parse_models(await _get(session, OPENROUTER + path, True), kind))
        except Exception as e:
            log.warning("radar: openrouter %s failed: %s", kind, e)
    for url in filter(None, (u.strip() for u in os.getenv("AI_RADAR_FEEDS", DEFAULT_FEEDS).split(","))):
        try:
            items += parse_rss(await _get(session, url), re.sub(r"^https?://(www\.)?", "", url).split("/")[0])
        except Exception as e:
            log.warning("radar: feed %s failed: %s", url, e)
    try:
        items += parse_hf_papers(await _get(session, HF_PAPERS, True))
    except Exception as e:
        log.warning("radar: HF papers failed: %s", e)
    for ch in filter(None, (c.strip().lstrip("@") for c in os.getenv("AI_RADAR_TG_CHANNELS", "").split(","))):
        if re.fullmatch(r"\w{4,64}", ch):
            try:
                items += parse_tg_preview(await _get(session, f"https://t.me/s/{ch}"), ch)
            except Exception as e:
                log.warning("radar: telegram %s failed: %s", ch, e)
    return items, models


async def _deliver(notify, text):
    """Send once; on Telegram flood control wait the requested time and retry once."""
    try:
        await notify(text)
    except Exception as e:
        wait = getattr(e, "retry_after", None)
        if type(e).__name__ != "TelegramRetryAfter" or wait is None:
            raise
        await asyncio.sleep(min(float(wait), 60) + 0.5)
        await notify(text)


async def run_once(notify, *, session=None, path=None, fetch=collect):
    """One poll. Returns number of alerts sent. First run only seeds the baseline."""
    state = load_state(path)
    own = session is None
    session = session or aiohttp.ClientSession()
    try:
        items, models = await fetch(session, state)
    finally:
        if own:
            await session.close()
    first = state["models"] is None and not state["seen"]
    new_ids = diff_models(state["models"], models) if models else []
    cands = [model_item(m, models[m]) for m in new_ids] + items
    stale = [i for i in cands if is_old(i)]  # older than MAX_AGE_DAYS: mark seen silently, never notify
    if stale:
        cands = [i for i in cands if not is_old(i)]
        state["seen"] += [k for k in dict.fromkeys(i["key"] for i in stale) if k not in state["seen"]]
    fresh = pick(cands, state["seen"])
    if first:  # seed: everything currently published counts as seen
        state["seen"] += [i["key"] for i in items if i["key"] not in state["seen"]]
        fresh = []
    now = time.time()
    announced = {k: t for k, t in state.get("announced", {}).items() if now - t < DEDUP_WINDOW}
    claimed, unique = set(announced), []
    for it in fresh:
        keys = set(model_keys(it))
        if keys and keys <= claimed:  # same model already announced via another source
            state["seen"].append(it["key"])
            continue
        claimed |= keys
        unique.append(it)
    state["announced"] = announced
    sent = 0
    batch, backlog = unique[:MAX_ALERTS], unique[MAX_ALERTS:]
    for it in batch:
        if sent:
            await asyncio.sleep(SEND_DELAY)
        try:
            await _deliver(notify, format_alert(it))
        except Exception:
            log.warning("radar: alert not delivered", exc_info=True)
            continue  # stays unseen: retried next poll
        state["seen"].append(it["key"])
        announced.update(dict.fromkeys(model_keys(it), now))
        sent += 1
    if backlog:  # older backlog (e.g. a newly added feed/channel): mark seen, don't flood
        log.info("radar: %d items over the per-cycle cap marked seen", len(backlog))
        state["seen"] += [i["key"] for i in backlog if i["key"] not in state["seen"]]
    if models:
        state["models"] = {k: {"kind": v["kind"]} for k, v in models.items()}
    save_state(state, path)
    return sent


async def monitor_loop(notify, *, interval=INTERVAL):
    while True:
        try:
            await run_once(notify)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.warning("radar poll failed", exc_info=True)
        await asyncio.sleep(interval)
