"""Validated, framework-independent marketing data and metric definitions."""
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import re
from urllib.parse import urlencode, urlsplit
from uuid import UUID

PLATFORMS = ("web", "bot", "miniapp")
VISITOR_TTL = timedelta(days=30)
EVENT_TYPES = frozenset({
    "landing_visit", "bot_start", "miniapp_start", "registration_started",
    "registration_completed", "generation_completed", "generation_failed",
    "topup_started", "topup_completed", "payment_refunded",
})
# first_generation, first_payment and repeat_payment are derived from successful
# business operations, never independent amounts written into a second ledger.


def required_text(value, label, limit=200):
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > limit:
        raise ValueError(f"{label}: требуется текст до {limit} символов")
    value = value.strip()
    if any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise ValueError(f"{label}: недопустимые символы")
    return value


def optional_text(value, label, limit):
    if value is None or value == "":
        return None
    return required_text(value, label, limit)


def optional_url(value, label):
    value = optional_text(value, label, 1500)
    if value is None:
        return None
    try:
        parts = urlsplit(value)
        if parts.scheme not in ("https", "http") or not parts.hostname or parts.username or parts.password:
            raise ValueError()
        _ = parts.port
    except ValueError:
        raise ValueError(f"{label}: требуется ссылка http/https") from None
    return value


def nonnegative_int(value, label):
    # All monetary amounts are integer kopecks, not floating-point rubles.
    if value is None:
        return None
    if type(value) is not int or not 0 <= value <= 10**12:
        raise ValueError(f"{label}: требуется целое число от 0 до 10^12")
    return value


def aware_datetime(value, label="Дата"):
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            raise ValueError(f"{label}: требуется ISO 8601 с часовым поясом") from None
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise ValueError(f"{label}: требуется ISO 8601 с часовым поясом")
    return value.astimezone(timezone.utc)


def uuid_value(value, label="ID"):
    try:
        return UUID(str(value))
    except (ValueError, TypeError, AttributeError):
        raise ValueError(f"{label}: некорректный UUID") from None


@dataclass(frozen=True)
class PlacementInput:
    campaign_id: UUID
    platform_name: str
    platform_url: str | None
    utm_source: str
    utm_medium: str
    utm_content: str | None
    utm_term: str | None
    spend_kopecks: int | None
    published_at: datetime | None
    planned_views: int | None
    actual_views: int | None
    creative_name: str | None
    ad_url: str | None
    comment: str | None

    @classmethod
    def parse(cls, data):
        if not isinstance(data, dict) or set(data) - set(cls.__dataclass_fields__):
            raise ValueError("Неизвестный параметр размещения")
        date = data.get("published_at")
        return cls(
            uuid_value(data.get("campaign_id"), "Кампания"),
            required_text(data.get("platform_name"), "Площадка"),
            optional_url(data.get("platform_url"), "Ссылка на площадку"),
            required_text(data.get("utm_source"), "Источник", 100),
            required_text(data.get("utm_medium"), "Тип рекламы", 100),
            optional_text(data.get("utm_content"), "UTM content", 200),
            optional_text(data.get("utm_term"), "UTM term", 200),
            nonnegative_int(data.get("spend_kopecks"), "Расходы"),
            aware_datetime(date, "Дата публикации") if date is not None else None,
            nonnegative_int(data.get("planned_views"), "План просмотров"),
            nonnegative_int(data.get("actual_views"), "Факт просмотров"),
            optional_text(data.get("creative_name"), "Креатив", 200),
            optional_url(data.get("ad_url"), "Ссылка на рекламу"),
            optional_text(data.get("comment"), "Комментарий", 2000),
        )


def site_origin(base_url):
    parts = urlsplit(base_url or "")
    if (parts.scheme != "https" or not parts.hostname or parts.username or parts.password
            or parts.query or parts.fragment or parts.path not in ("", "/")):
        raise ValueError("Нужен HTTPS origin сайта")
    return f"https://{parts.netloc}"


def advertising_links(base_url, placement_id):
    """Three shareable URLs; only a validated placement ID is embedded."""
    origin = site_origin(base_url)
    code = uuid_value(placement_id).hex
    return {platform: f"{origin}/r/{code}/{platform}" for platform in PLATFORMS}


# Web landing pages an ad click may continue to (the #fragment is kept by the browser across the 302).
WEB_DESTINATIONS = {"": "/", "studio": "/studio"}


def redirect_target(base_url, bot_username, platform, placement, click_id, destination=""):
    """Allowlisted destination. Never redirect to a link provided by an advertiser."""
    if platform not in PLATFORMS:
        raise ValueError("Неизвестная платформа")
    if destination not in WEB_DESTINATIONS:
        raise ValueError("Неизвестная страница")
    origin = site_origin(base_url)
    click = uuid_value(click_id).hex
    if platform == "web":
        params = {
            "placement_id": uuid_value(placement["id"]).hex,
            "click_id": click,
            "utm_source": placement["utm_source"],
            "utm_medium": placement["utm_medium"],
            "utm_campaign": placement["campaign_name"],
            "utm_content": placement.get("utm_content"),
            "utm_term": placement.get("utm_term"),
        }
        return origin + WEB_DESTINATIONS[destination] + "?" + urlencode({k: v for k, v in params.items() if v is not None})
    if not isinstance(bot_username, str) or not re.fullmatch(r"[A-Za-z0-9_]{5,32}", bot_username) or not bot_username.lower().endswith("bot"):
        raise ValueError("Telegram-бот не настроен")
    parameter = "start" if platform == "bot" else "startapp"
    return f"https://t.me/{bot_username}?{parameter}=ad_c_{click}"


DIRECT_PLATFORM_NAME = "Прямая ссылка (авто)"
_DIRECT_TEXT = re.compile(r"[\w .:+\-/|]+")
_CLICK_ID_SOURCE = (("yclid", "yandex"), ("gclid", "google"))


DEFAULT_DIRECT_SOURCES = ("yandex", "google", "vk", "telegram", "direct")


def direct_source_allowed(source):
    """Auto-created placements are limited to known ad sources (env MARKETING_DIRECT_SOURCES, comma separated). Other sources use manual /r/ links."""
    import os
    raw = os.environ.get("MARKETING_DIRECT_SOURCES", "")
    allowed = {x.strip().lower() for x in raw.split(",") if x.strip()} or set(DEFAULT_DIRECT_SOURCES)
    return str(source or "").strip().lower() in allowed


def commander_ad_groups(text):
    """Direct Commander export (tab separated, one row per phrase) -> {ad id: "<n> <group name>"}.
    The ad id is what Direct puts in utm_content ({ad_id}): a 17-20 digit number; phrase and group ids are shorter. Names are data, never code."""
    found = {}
    for line in str(text or "").splitlines():
        group = re.search(r"\t\d{8,12}\t(\d+ [^\t]+)\t", line)
        if group:
            for ad_id in re.findall(r"(?<!\d)\d{17,20}(?!\d)", line):
                found.setdefault(ad_id, group.group(1).strip())
    return found


def vk_click_id(query):
    value = query.get("rb_clickid")
    return value if isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9._~-]{1,256}", value) else None


def direct_ad_params(query):
    """UTM identity of a direct ad visit (landing opened with ?utm_* / yclid / gclid, no /r/ link): dict or None.
    Only plain short text survives; an invalid optional field is dropped, an invalid source ends the capture.
    A bare yclid / gclid is attributed to its platform as medium `cpc`; VK IDs stay separate from the shared placement."""
    def clean(key, limit):
        value = " ".join(str(query.get(key) or "").split())[:limit]
        return value if value and _DIRECT_TEXT.fullmatch(value) else None
    source, medium = clean("utm_source", 100), clean("utm_medium", 100)
    if source is None and "utm_source" in query:
        return None
    if source is None:
        source = next((name for key, name in _CLICK_ID_SOURCE if str(query.get(key) or "").strip()), None)
        if source is None and vk_click_id(query):
            source = "vk"
        medium = medium or ("cpc" if source else None)
    if source is None:
        return None
    source = {"ya": "yandex"}.get(source.lower(), source)   # Direct sends both spellings; one source, one row
    label, content = clean("utm_campaign", 200), clean("utm_content", 200)
    campaign = label or f"Прямая реклама: {source}"
    import os
    main = os.environ.get("MARKETING_DIRECT_CAMPAIGN", "").strip()
    if main and source == "yandex" and not campaign.isdigit() and campaign != main:
        # Direct's {campaign_id} is numeric: a name like sitelink_video / karty is a link label, not another campaign. One campaign, the label stays as content.
        campaign, content = main, content or label
    return {"utm_source": source, "utm_medium": medium or "unknown", "campaign": campaign,
            "utm_content": content, "utm_term": clean("utm_term", 200)}


def parse_click_payload(value):
    """Only our new namespace. Existing ref_/web_/topup_ flows stay independent."""
    if isinstance(value, str) and re.fullmatch(r"ad_c_[a-f0-9]{32}", value):
        return UUID(hex=value[5:])
    return None


def suspected_automation(headers):
    """Conservative heuristic, not a promise of fraud detection."""
    agent = headers.get("User-Agent", "").lower()
    purpose = " ".join(str(headers.get(k, "")) for k in ("Purpose", "Sec-Purpose", "X-Purpose")).lower()
    return (not agent or any(s in agent for s in ("bot", "crawler", "spider", "preview", "telegrambot", "facebookexternalhit"))
            or any(s in purpose for s in ("prefetch", "preview", "prerender")))


@dataclass(frozen=True)
class Touch:
    placement_id: UUID
    occurred_at: datetime
    event_id: UUID


def acquisition_touch(registration_at, touches):
    """First *verified* ad touch in the 30 days before the new account was created.
    Existing users must never be treated as newly registered by the caller.
    Recompute against the earliest actual registration when accounts are merged.
    """
    when = aware_datetime(registration_at)
    allowed = [t for t in touches if when - VISITOR_TTL <= aware_datetime(t.occurred_at) <= when]
    return min(allowed, key=lambda t: (t.occurred_at, t.event_id.int), default=None)


def last_touch(touches):
    return max(touches, key=lambda t: (aware_datetime(t.occurred_at), t.event_id.int), default=None)


def ratio(numerator, denominator, multiplier=1):
    if numerator is None or denominator is None or denominator == 0:
        return None
    return Decimal(numerator) * Decimal(multiplier) / Decimal(denominator)


def placement_metrics(*, spend_kopecks=None, views=None, clicks=None, unique_visitors=None,
                      registrations=None, activations=None, new_payers=None,
                      revenue_kopecks=None, margin_kopecks=None, payers=None):
    """No implicit zeros. Revenue and margin must be supplied by the existing billing model."""
    rubles = None if spend_kopecks is None else Decimal(spend_kopecks) / 100
    return {
        "cpm_rub": ratio(rubles, views, 1000),
        "ctr_pct": ratio(clicks, views, 100),
        "cpc_rub": ratio(rubles, clicks),
        "cpl_rub": ratio(rubles, registrations),
        "cpa_rub": ratio(rubles, activations),
        "cac_rub": ratio(rubles, new_payers),
        "cr_registration_pct": ratio(registrations, unique_visitors, 100),
        "cr_activation_pct": ratio(activations, registrations, 100),
        "cr_payment_pct": ratio(new_payers, registrations, 100),
        "arppu_rub": ratio(None if revenue_kopecks is None else Decimal(revenue_kopecks) / 100, payers),
        "roas_pct": ratio(revenue_kopecks, spend_kopecks, 100),
        "romi_pct": ratio(None if margin_kopecks is None or spend_kopecks is None else margin_kopecks - spend_kopecks, spend_kopecks, 100),
    }
