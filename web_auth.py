"""Pure helpers for browser accounts: session tokens, CSRF, e-mail OTP, origin checks, safe result paths. No I/O."""
import base64
import hashlib
import hmac
import os
import re
import secrets
from urllib.parse import urlsplit

COOKIE = "gs_session"
OAUTH_COOKIE = "gs_oauth"
DEFAULT_TTL = 14 * 24 * 3600
EMAIL = re.compile(r"[A-Za-z0-9._%+\-]{1,64}@[A-Za-z0-9\-]{1,63}(?:\.[A-Za-z0-9\-]{1,63}){1,5}")


class WebConfig:
    """Environment-driven configuration; every feature is off unless its secrets are present."""

    def __init__(self, env=None):
        env = os.environ if env is None else env
        get = lambda key, default="": (env.get(key, default) or "").strip()
        self.enabled = get("WEB_PLATFORM_ENABLED").lower() in ("1", "true", "yes")
        self.auth_enabled = self.enabled and get("WEB_AUTH_ENABLED").lower() in ("1", "true", "yes")
        self.marketing_enabled = self.enabled and get("MARKETING_ENABLED").lower() in ("1", "true", "yes")
        self.marketing_coverage_from = get("MARKETING_COVERAGE_FROM") or None
        self.base_url = get("WEB_BASE_URL").rstrip("/")
        self.session_secret = get("WEB_SESSION_SECRET")
        self.otp_secret = get("EMAIL_OTP_SECRET")
        try:
            self.session_ttl = max(900, min(int(get("WEB_SESSION_TTL", str(DEFAULT_TTL))), 90 * 24 * 3600))
        except ValueError:
            self.session_ttl = DEFAULT_TTL
        self.smtp_host, self.email_from = get("EMAIL_SMTP_HOST"), get("EMAIL_FROM")
        try:
            self.smtp_port = int(get("EMAIL_SMTP_PORT", "587") or 587)
        except ValueError:
            self.smtp_port = 587
        # implicit TLS (port 465) when EMAIL_SMTP_SSL=1 or the port is 465; otherwise STARTTLS
        self.smtp_ssl = get("EMAIL_SMTP_SSL").lower() in ("1", "true", "yes") or self.smtp_port == 465
        self.smtp_user, self.smtp_password = get("EMAIL_SMTP_USER"), get("EMAIL_SMTP_PASSWORD")
        self.yandex_id, self.yandex_secret, self.yandex_redirect = get("YANDEX_CLIENT_ID"), get("YANDEX_CLIENT_SECRET"), get("YANDEX_REDIRECT_URI")
        self.google_id, self.google_secret = get("GOOGLE_CLIENT_ID"), get("GOOGLE_CLIENT_SECRET")
        self.google_redirect = get("GOOGLE_REDIRECT_URI") or (self.base_url + "/api/auth/google/callback" if self.base_url else "")
        self.storage_path = get("GENERATION_STORAGE_PATH")
        self.bot_username = get("BOT_USERNAME").lstrip("@")
        channel = get("TELEGRAM_CHANNEL_URL")
        self.channel_url = channel if re.fullmatch(r"https://t\.me/[A-Za-z0-9_+/-]{3,64}", channel) else ""
        support = get("SUPPORT_URL")
        self.support_url = support if re.fullmatch(r"https://t\.me/[A-Za-z0-9_+/-]{3,64}", support) else ""
        try:
            self.retention_days = max(1, int(get("GENERATION_RETENTION_DAYS", "90") or 90))
        except ValueError:
            self.retention_days = 90

        try:
            self.max_user_cr_per_hour = max(0, int(get("MAX_USER_CR_PER_HOUR", "5000") or 5000))
        except ValueError:
            self.max_user_cr_per_hour = 5000
        try:
            self.max_global_api_usd_per_hour = max(0.0, float(get("MAX_GLOBAL_API_USD_PER_HOUR", "10.0") or 10.0))
        except ValueError:
            self.max_global_api_usd_per_hour = 10.0

    @property
    def secrets_ok(self):
        return len(self.session_secret) >= 32

    def warnings(self):
        """Human-readable startup hints for half-configured auth (never contain secret values)."""
        out = []
        if self.auth_enabled and self.secrets_ok:
            if not self.methods()["email"]:
                out.append("Email login disabled: need EMAIL_OTP_SECRET (>=32), EMAIL_SMTP_HOST and EMAIL_FROM")
            if not self.methods()["yandex"]:
                out.append("Yandex ID login disabled: need YANDEX_CLIENT_ID, YANDEX_CLIENT_SECRET, YANDEX_REDIRECT_URI")
            if not self.methods()["google"]:
                out.append("Google login disabled: need GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET (and WEB_BASE_URL or GOOGLE_REDIRECT_URI)")
        return out

    def methods(self):
        on = self.auth_enabled and self.secrets_ok
        return {"email": on and len(self.otp_secret) >= 32 and bool(self.smtp_host and self.email_from),
                "yandex": on and bool(self.yandex_id and self.yandex_secret and self.yandex_redirect),
                "google": on and bool(self.google_id and self.google_secret and self.google_redirect),
                "telegram": self.enabled and self.secrets_ok and re.fullmatch(r"[A-Za-z0-9_]{4,32}", self.bot_username) is not None}


def _hmac(secret, label, value):
    return hmac.new(secret.encode(), f"{label}:{value}".encode(), hashlib.sha256).hexdigest()


def new_token():
    return secrets.token_urlsafe(32)


def token_hash(token, secret):
    """Only this hash is stored: a database leak does not hand out usable sessions."""
    return _hmac(secret, "session", token)


def csrf_token(token, secret):
    return _hmac(secret, "csrf", token)[:32]


def valid_token_shape(token):
    return isinstance(token, str) and 20 <= len(token) <= 80 and re.fullmatch(r"[A-Za-z0-9_-]+", token) is not None


def normalize_email(value):
    if not isinstance(value, str):
        return None
    value = value.strip().lower()
    return value if len(value) <= 254 and EMAIL.fullmatch(value) else None


def email_subject_hash(email, otp_secret):
    return _hmac(otp_secret, "email", email)


def short_code():
    """6-digit one-time code typed to / scanned by the bot (valid 5 minutes, confirmed with the real sender id)."""
    return f"{secrets.randbelow(10 ** 6):06d}"


def challenge_code():
    """One-time deep-link code for the bot-confirmed Telegram challenge (fits Telegram's start parameter)."""
    return secrets.token_urlsafe(9)


def challenge_hmac(code, secret):
    return _hmac(secret, "tgchallenge", code)


def verify_hint(code, secret):
    """Short check code shown both on the website and in the bot, so the user can tell their own request from a phishing link."""
    return _hmac(secret, "tgverify", code)[:4].upper()


def new_code():
    return f"{secrets.randbelow(10 ** 6):06d}"


def code_hmac(email, code, otp_secret):
    return _hmac(otp_secret, "otp", f"{email}:{code}")


def ip_hash(ip, otp_secret):
    return _hmac(otp_secret, "ip", ip or "-")


def origin_allowed(headers, base_url):
    """State-changing cookie requests must come from our own origin (Origin, else Referer). Missing both -> rejected."""
    if not base_url:
        return False
    want = urlsplit(base_url)
    for name in ("Origin", "Referer"):
        raw = headers.get(name)
        if raw:
            got = urlsplit(raw)
            return (got.scheme, got.netloc) == (want.scheme, want.netloc)
    return False


def pkce_pair():
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    return verifier, challenge


def safe_result_path(root, key):
    """Absolute path of a stored result for a server-generated key; any traversal / absolute / odd key -> None."""
    if not isinstance(key, str) or not re.fullmatch(r"[a-f0-9]{2}/[a-f0-9-]{36}\.[a-z0-9]{2,5}", key):
        return None
    base = os.path.realpath(root)
    path = os.path.realpath(os.path.join(base, key))
    return path if os.path.commonpath([base, path]) == base else None
