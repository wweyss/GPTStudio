"""Short-lived signed links to a stored input file, for a provider that must fetch it by URL (Suno Upload & Cover on Kie.ai).

A token is `<expiry>.<base64url(storage key)>.<HMAC-SHA256>`: nothing but the holder of the unexpired link can read the one file, the file is
deleted as soon as the job ends (WebJobs.execute), and the secret never leaves the server. No secret configured -> no links (the job fails safely).
"""
import base64
import hashlib
import hmac
import os
import time

TTL_SECONDS = 15 * 60
PATH = "/api/public/job-input/"


def _secret() -> bytes:
    value = (os.getenv("WEB_SESSION_SECRET") or "").strip()
    return value.encode() if len(value) >= 32 else b""


def _mac(secret, expiry, key_b64) -> str:
    return hmac.new(secret, f"job-input:{expiry}:{key_b64}".encode(), hashlib.sha256).hexdigest()[:40]


def sign(key: str, *, ttl: int = TTL_SECONDS, now=None):
    """Token for a storage key, or None when no signing secret is configured."""
    secret = _secret()
    if not secret or not isinstance(key, str) or not key:
        return None
    expiry = int((time.time() if now is None else now) + ttl)
    key_b64 = base64.urlsafe_b64encode(key.encode()).decode().rstrip("=")
    return f"{expiry}.{key_b64}.{_mac(secret, expiry, key_b64)}"


def verify(token, *, now=None):
    """Storage key of a valid, unexpired token, else None."""
    secret = _secret()
    parts = str(token or "").split(".")
    ext = parts.pop() if len(parts) == 4 else None   # cosmetic file extension added by url(): it must match the stored file
    if not secret or len(parts) != 3 or not parts[0].isdigit() or len(token) > 400:
        return None
    expiry, key_b64, mac = parts
    if int(expiry) < (time.time() if now is None else now) or not hmac.compare_digest(mac, _mac(secret, expiry, key_b64)):
        return None
    try:
        key = base64.urlsafe_b64decode(key_b64 + "=" * (-len(key_b64) % 4)).decode()
    except (ValueError, UnicodeDecodeError):
        return None
    return key if ext is None or key.endswith("." + ext) else None


def url(key: str, *, base=None):
    """Absolute HTTPS URL of a signed link, or None. The path ends with the file's extension: Kie.ai takes the file type from it."""
    token = sign(key)
    root = (base or os.getenv("WEB_BASE_URL") or "https://gptstudioai.ru").rstrip("/")
    ext = os.path.splitext(key or "")[1]
    return f"{root}{PATH}{token}{ext}" if token else None
