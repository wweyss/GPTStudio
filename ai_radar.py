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


def enabled():
    return os.getenv("AI_RADAR_ENABLED", "").strip().lower() in ("1", "true", "yes", "on") and bool(chat_id())


def chat_id():
    raw = os.getenv("ADMIN_CHAT_ID", "").strip()
    return int(raw) if raw.lstrip("-").isdigit() else None


def _proxy():
    return (os.getenv("HTTPS_PROXY") or os.getenv("https_proxy") or "").strip() or None


def state_path():
    return os.getenv("AI_RADAR_STATE", "data/ai_radar_state.json")


def load_state(path=None):
    try:
        with open(path or state_path(), encoding="utf-8") as f:
            data = json.load(f)
        return {"seen": list(data.get("seen", [])), "models": data.get("models") or None}
    except (OSError, ValueError, AttributeError):
        return {"seen": [], "models": None}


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
    title = it["title"]
    ad = f"{title}: попробуйте в GPT Studio — {STUDIO_URL}"
    if len(ad) > 150:
        ad = f"{title[:150 - len(STUDIO_URL) - 3 - 20].rstrip()}… {STUDIO_URL}"[:150]
    lines = [f"📡 [{it['badge']}] {title}"]
    if it.get("specs"):
        lines.append(f"Specs: {it['specs']}")
    lines += [f"Source: {it['url']}", "", "— Draft channel post —",
              f"🔥 Новинка: {title}", "Уже можно пробовать в GPT Studio — фото, видео, музыка и чат в одном месте.",
              f"👉 {STUDIO_URL}", "", f"— Ad (≤150) —\n{ad}"]
    return "\n".join(lines)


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
    sent = 0
    batch, backlog = fresh[:MAX_ALERTS], fresh[MAX_ALERTS:]
    for it in batch:
        if sent:
            await asyncio.sleep(SEND_DELAY)
        try:
            await _deliver(notify, format_alert(it))
        except Exception:
            log.warning("radar: alert not delivered", exc_info=True)
            continue  # stays unseen: retried next poll
        state["seen"].append(it["key"])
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
