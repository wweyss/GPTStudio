"""Short-lived server-side state: one-time drafts / pending confirmations and request-id replay guards.

Redis (REDIS_URL) with a 15 minute TTL; an in-process dict with the same semantics when Redis is not
configured. Keys embed the owner id, so a foreign callback can never even look an entry up. take() is atomic
(GETDEL) and therefore one-time: a double tap or a redelivered update gets None the second time.
"""
import json
import os
import secrets
import time

TTL = 900
_redis = None
_memory = {}


def _client():
    global _redis
    url = os.getenv("REDIS_URL", "").strip()
    if _redis is None and url:
        import redis.asyncio as aioredis
        _redis = aioredis.from_url(url, decode_responses=True, socket_timeout=3, socket_connect_timeout=3)
    return _redis


def _purge():
    now = time.monotonic()
    for key in [k for k, (_, exp) in _memory.items() if exp <= now]:
        _memory.pop(key, None)


async def _set(key, value, *, nx=False):
    redis = _client()
    if redis is not None:
        return bool(await redis.set(key, value, ex=TTL, nx=nx))
    _purge()
    if nx and key in _memory:
        return False
    _memory[key] = (value, time.monotonic() + TTL)
    return True


def new_id():
    return secrets.token_urlsafe(6)  # 8 chars: callback_data stays far below 64 bytes


async def put(kind, owner, data) -> str:
    """Store data for `owner`; returns a new short id."""
    ident = new_id()
    await _set(f"gs:{kind}:{int(owner)}:{ident}", json.dumps(data, ensure_ascii=False))
    return ident


async def save_enhancement(owner, ident, data):
    """Owner-bound Mini App result, retained for the same TTL as bot drafts."""
    await _set(f"gs:enhancement:{int(owner)}:{ident}", json.dumps(data, ensure_ascii=False))


async def peek(kind, owner, ident):
    redis = _client()
    key = f"gs:{kind}:{int(owner)}:{ident}"
    if redis is not None:
        raw = await redis.get(key)
    else:
        _purge()
        raw = (_memory.get(key) or (None,))[0]
    return json.loads(raw) if raw else None


async def take(kind, owner, ident):
    """Atomically fetch and delete; None for foreign, expired, used or unknown ids."""
    redis = _client()
    key = f"gs:{kind}:{int(owner)}:{ident}"
    if redis is not None:
        raw = await redis.getdel(key)
    else:
        _purge()
        raw = (_memory.pop(key, None) or (None,))[0]
    return json.loads(raw) if raw else None


async def claim_request(owner, request_id) -> bool:
    """True the first time a request id is seen for this user (replayed web_app_data returns False)."""
    return await _set(f"gs:req:{int(owner)}:{request_id}", "1", nx=True)


async def put_latest(kind, owner, data):
    """One bounded short-lived draft per owner; a new draft supersedes the old."""
    ident = secrets.token_urlsafe(16)
    await _set(f"gs:latest:{kind}:{int(owner)}", json.dumps({"id": ident, "data": data}, ensure_ascii=False))
    return ident


async def peek_latest(kind, owner, ident):
    """Retryable read, without extending TTL. The ID is not a credential."""
    key = f"gs:latest:{kind}:{int(owner)}"
    redis = _client()
    if redis is not None:
        raw = await redis.get(key)
    else:
        _purge()
        raw = (_memory.get(key) or (None,))[0]
    entry = json.loads(raw) if raw else None
    if not entry or not secrets.compare_digest(entry["id"], ident):
        return None
    return entry["data"]
