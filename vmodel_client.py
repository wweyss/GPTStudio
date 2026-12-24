"""VModel task transport. Not wired into production routing yet."""
import asyncio
import os
import re
import time

import aiohttp
from ai_provider import AIError, UnknownOutcome, proxy_url, public_https_url

BASE = "https://api.vmodel.ai/api/tasks/v1"
TASK_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")
VERSION = re.compile(r"[a-f0-9]{64}")
MEDIA_HOSTS = ("vmodel.ai",)
MAX_BYTES = 100 * 1024 * 1024


def enabled():
    return os.getenv("VMODEL_ENABLED") == "true" and bool(os.getenv("VMODEL_API_TOKEN", "").strip())


def auth():
    if not enabled():
        raise AIError("VModel disabled")
    return {"Authorization": "Bearer " + os.environ["VMODEL_API_TOKEN"].strip()}


def session():
    return aiohttp.ClientSession(
        timeout=aiohttp.ClientTimeout(total=90, connect=10), trust_env=False
    )


async def create_task(version, inputs):
    """Submit exactly once. Ambiguous submissions must never be retried."""
    if not VERSION.fullmatch(version) or not isinstance(inputs, dict):
        raise AIError("Invalid VModel input")
    headers = auth()
    try:
        async with session() as client:
            async with client.post(
                BASE + "/create", json={"version": version, "input": inputs},
                headers=headers, proxy=proxy_url(), allow_redirects=False
            ) as response:
                if response.status in (400, 401, 402, 403, 404, 422, 429):
                    raise AIError("VModel rejected submission")
                if response.status != 200:
                    raise UnknownOutcome("VModel submission uncertain")
                data = await response.json()
                task_id = data["result"]["task_id"]
                if data.get("code") != 200 or not isinstance(task_id, str) or not TASK_ID.fullmatch(task_id):
                    raise UnknownOutcome("VModel submission uncertain")
                return task_id
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, KeyError, TypeError):
        raise UnknownOutcome("VModel submission uncertain") from None


async def wait_task(task_id, timeout=900):
    """Resume by saved task ID; never create another paid task."""
    if not TASK_ID.fullmatch(task_id):
        raise UnknownOutcome("Invalid VModel task ID")
    headers = auth()
    deadline = time.monotonic() + timeout
    async with session() as client:
        while time.monotonic() < deadline:
            try:
                async with client.get(
                    BASE + "/get/" + task_id, headers=headers,
                    proxy=proxy_url(), allow_redirects=False
                ) as response:
                    if response.status == 200:
                        data = await response.json()
                        if data.get("code") == 200:
                            result = data["result"]
                            if result.get("task_id") == task_id:
                                status = result.get("status")
                                if status == "succeeded":
                                    return result.get("output")
                                if status in ("failed", "canceled"):
                                    raise AIError("VModel task failed")
            except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, KeyError, TypeError):
                pass
            await asyncio.sleep(4)
    raise UnknownOutcome("VModel task outcome uncertain")


async def download_video(url):
    """Only provider HTTPS hosts receive the bearer token; no redirects."""
    if not public_https_url(url, MEDIA_HOSTS):
        raise AIError("Invalid VModel media URL")
    async with session() as client:
        async with client.get(url, headers=auth(), proxy=proxy_url(), allow_redirects=False) as response:
            if response.status != 200:
                raise AIError("VModel download failed")
            result = bytearray()
            async for chunk in response.content.iter_chunked(65536):
                if len(result) + len(chunk) > MAX_BYTES:
                    raise AIError("VModel video too large")
                result.extend(chunk)
            if not result:
                raise AIError("Empty VModel video")
            return bytes(result)
