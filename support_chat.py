"""Live support chat helpers: operator availability (Vladivostok), instant FAQ answers, visitor cookie hashing. Pure, no I/O."""
import hashlib
import hmac
import re
import secrets
from datetime import datetime, timedelta, timezone

try:
    from zoneinfo import ZoneInfo
    TZ = ZoneInfo("Asia/Vladivostok")
except Exception:   # no tz database (e.g. Windows without tzdata): Vladivostok has been a fixed UTC+10 since 2014
    TZ = timezone(timedelta(hours=10))

OPEN_HOUR, CLOSE_HOUR = 10, 22
HOURS = "10:00–22:00 ВЛД / 03:00–15:00 МСК"
COOKIE = "gs_sv"
COOKIE_TTL = 30 * 86400
TOKEN_RE = re.compile(r"[A-Za-z0-9_-]{32,64}")
MAX_TEXT, MIN_TEXT, MAX_CONTACT = 1000, 2, 80
_CTRL = re.compile(r"[\x00-\x1f\x7f]")

FAQ = (
    ("coins", "Монетки и оплата",
     "Монетки покупаются в разделе «Пополнить». Сначала списываются бонусы, затем основной баланс. Оплата — картой (ЮKassa) или Telegram Stars. Если оплата прошла, а монеток нет, напишите нам: мы проверим платёж."),
    ("failed", "Генерация не удалась",
     "Монетки резервируются на время работы и возвращаются автоматически, если результат не получен. Если задание зависло дольше 30 минут, откройте его в «Библиотеке» и нажмите «Проверить через поддержку»."),
    ("price", "Сколько это стоит",
     "Цена считается на сервере и показана на кнопке запуска до оплаты; для текста указан диапазон и максимальный резерв — неиспользованное вернётся. Живые цены — в разделе «Нейросети»."),
    ("contact", "Связаться с оператором",
     "Просто напишите сообщение здесь — его увидит оператор. Почта: support@gptstudioai.ru (оплата, возвраты), info@gptstudioai.ru (общие вопросы)."),
)


def availability(now=None):
    """{'online', 'label', 'hours'}: operators answer 10:00–22:00 Asia/Vladivostok (03:00–15:00 Moscow). Messages are accepted any time."""
    now = (now or datetime.now(timezone.utc))
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    local = now.astimezone(TZ)
    online = OPEN_HOUR <= local.hour < CLOSE_HOUR
    label = ("В сети · отвечаем обычно в течение часа" if online
             else "Сейчас не в сети · ответим с 10:00 по Владивостоку (03:00 МСК)")
    return {"online": online, "label": label, "hours": HOURS}


def faq_public():
    return [{"id": k, "q": q, "a": a} for k, q, a in FAQ]


def new_visitor_token():
    return secrets.token_urlsafe(32)


def visitor_hash(token, secret):
    """HMAC of the cookie value; None for a malformed value. Only the hash is ever stored."""
    if not isinstance(token, str) or not TOKEN_RE.fullmatch(token) or not secret:
        return None
    return hmac.new(secret.encode(), b"sv:" + token.encode(), hashlib.sha256).hexdigest()


def clean_text(value):
    text = " ".join(_CTRL.sub(" ", value).split()) if isinstance(value, str) else ""
    return text if MIN_TEXT <= len(text) <= MAX_TEXT else None


def clean_contact(value):
    return " ".join(_CTRL.sub(" ", value).split())[:MAX_CONTACT] if isinstance(value, str) else ""
