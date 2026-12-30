"""Self-employed («Мой налог», 422-FZ) receipts for YooKassa top-ups through the FNS lknpd.nalog.ru API.

The API is unofficial (the one the «Мой налог» app uses): the contract is isolated here. FNS is a Russian endpoint, so it is called
directly (trust_env=False, no AI proxy). The password and tokens are never logged or stored in the database."""
import asyncio
import datetime as dt
import json
import logging
import os
import uuid

import aiohttp

log = logging.getLogger(__name__)
BASE = "https://lknpd.nalog.ru/api/v1"
URL_PREFIX = "https://lknpd.nalog.ru/"
TIMEOUT = aiohttp.ClientTimeout(total=20, connect=8)
MSK = dt.timezone(dt.timedelta(hours=3))
MAX_ATTEMPTS = 8
BACKOFF = (60, 300, 900, 1800, 3600, 7200, 14400)   # seconds before attempt 2, 3, ...
LEASE_SECONDS = 600   # a claimed receipt is not picked up again for this long (crash between FNS and the database must not issue twice)
CANCEL_COMMENT = "Возврат средств"


class NalogError(Exception):
    """Permanent: FNS rejected the request (or the credentials); retrying the same request will not help."""


class NalogTransient(NalogError):
    """Network / 5xx / 429: retry later."""


def receipt_url_ok(url) -> bool:
    return isinstance(url, str) and url.startswith(URL_PREFIX)


def service_name(credits) -> str:
    return f"Предоставление доступа к онлайн-сервису GPT Studio ({int(credits)} монет)"


def _stamp(when) -> str:
    when = when or dt.datetime.now(dt.timezone.utc)
    if when.tzinfo is None:
        when = when.replace(tzinfo=dt.timezone.utc)
    return when.astimezone(MSK).replace(microsecond=0).isoformat()


class NalogClient:
    def __init__(self, inn, password):
        self.inn, self._password = (inn or "").strip(), (password or "").strip()
        self._token = self._refresh = None
        self._device = uuid.uuid4().hex[:21]
        self._lock = asyncio.Lock()

    @classmethod
    def from_env(cls):
        return cls(os.getenv("NALOG_INN", ""), os.getenv("NALOG_PASSWORD", ""))

    @property
    def configured(self):
        return bool(self.inn and self._password)

    def _device_info(self):
        return {"sourceDeviceId": self._device, "sourceType": "WEB", "appVersion": "1.0.0", "metaDetails": {"userAgent": "Mozilla/5.0"}}

    async def _post(self, path, body, *, auth=True):
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if auth:
            headers["Authorization"] = f"Bearer {self._token}"
        try:
            async with aiohttp.ClientSession(timeout=TIMEOUT, trust_env=False) as session:
                async with session.post(BASE + path, json=body, headers=headers, allow_redirects=False) as resp:
                    raw = await resp.text()
                    status = resp.status
        except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
            raise NalogTransient(f"{path}: {type(exc).__name__}") from None
        try:
            data = json.loads(raw)
        except ValueError:
            data = {}
        if status == 401 and auth:
            return status, data
        if status >= 500 or status == 429:
            raise NalogTransient(f"{path}: HTTP {status}")
        if status >= 400 or not isinstance(data, dict):
            raise NalogError(f"{path}: HTTP {status} {str((data or {}).get('code') or (data or {}).get('message') or '')[:80]}")
        return status, data

    async def _login(self):
        if self._refresh:   # the long-lived token first; the password only when it is gone or rejected
            try:
                _, data = await self._post("/auth/token", {"deviceInfo": self._device_info(), "refreshToken": self._refresh}, auth=False)
                if data.get("token"):
                    self._token, self._refresh = data["token"], data.get("refreshToken") or self._refresh
                    return
            except NalogError:
                self._token = self._refresh = None
        if not self.configured:
            raise NalogError("NALOG_INN / NALOG_PASSWORD are not set")
        _, data = await self._post("/auth/lkfl", {"username": self.inn, "password": self._password, "deviceInfo": self._device_info()}, auth=False)
        if not data.get("token"):
            raise NalogError("auth: no token in the answer")
        self._token, self._refresh = data["token"], data.get("refreshToken")

    async def _call(self, path, body):
        async with self._lock:
            if not self._token:
                await self._login()
            status, data = await self._post(path, body)
            if status == 401:   # expired token: refresh once and repeat
                self._token = None
                await self._login()
                status, data = await self._post(path, body)
                if status == 401:
                    raise NalogError(f"{path}: unauthorized")
            return data

    async def create_receipt(self, amount_rub, name, operation_time=None):
        """-> (receipt_uuid, print_url). One service, quantity 1, paid by bank transfer, an individual client."""
        amount = f"{float(amount_rub):.2f}"
        now = _stamp(None)
        data = await self._call("/income", {
            "operationTime": _stamp(operation_time), "requestTime": now,
            "services": [{"name": name, "amount": amount, "quantity": 1}], "totalAmount": amount,
            "client": {"contactPhone": None, "displayName": None, "inn": None, "incomeType": "FROM_INDIVIDUAL"},
            "paymentType": "WIRE", "ignoreMaxTotalIncomeRestriction": False})
        rid = str(data.get("approvedReceiptUuid") or "")
        if not rid or "/" in rid:
            raise NalogError("income: no receipt id in the answer")
        return rid, f"{BASE}/receipt/{self.inn}/{rid}/print"

    async def cancel_receipt(self, receipt_uuid, reason=CANCEL_COMMENT, operation_time=None):
        now = _stamp(None)
        await self._call("/cancel", {"operationTime": _stamp(operation_time), "requestTime": now, "comment": reason,
                                     "receiptUuid": receipt_uuid, "partnerCode": None})


class Receipts:
    """Issue, mail and cancel receipts for YooKassa intents; every step is idempotent and safe to run from the webhook and the loop at once."""

    def __init__(self, db, client=None, mail=None, alert=None, notify=None):
        self.db, self.client, self.mail, self.alert = db, client or NalogClient.from_env(), mail, alert
        self.notify = notify   # async (telegram_id, text) -> None: the receipt link for payments made in the bot (set in main.py)

    @property
    def enabled(self):
        return self.client.configured

    async def enqueue(self, intent_id):
        """payment.succeeded: mark the intent pending (once) and issue in the background without delaying the webhook."""
        if not self.enabled:
            return False
        if not await self.db.receipt_enqueue(intent_id):
            return False
        asyncio.get_running_loop().create_task(self._safe(intent_id))
        return True

    async def _safe(self, intent_id):
        try:
            await self.process(intent_id)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.warning("receipt processing failed", exc_info=True)

    async def process(self, intent_id):
        row = await self.db.receipt_claim(intent_id, LEASE_SECONDS)
        if row is None:
            return None
        if row["receipt_status"] == "issued":
            return await self._email(row)
        try:
            rid, url = await self.client.create_receipt(int(row["amount_minor"]) / 100, service_name(row["credits"]), row["paid_at"])
        except NalogTransient as exc:
            return await self._backoff(row, f"transient: {exc}")
        except NalogError as exc:
            return await self._fail(row, str(exc))
        await self.db.receipt_issued(row["id"], rid, url)   # saved before anything else: the next step cannot lose it
        row = dict(row, receipt_uuid=rid, receipt_url=url)
        try:   # a full refund may have arrived while FNS was issuing: cancel at once
            await self.cancel_for_payment(row.get("external_id"))
        except Exception as exc:
            log.warning("receipt cancel after issue postponed: %s", type(exc).__name__)
        if row.get("note") == "bot" and self.notify and receipt_url_ok(url):   # once: right after the link was saved
            try:
                await self.notify(row["user_id"], f"🧾 Чек самозанятого: {url}")
            except Exception:
                log.warning("receipt link was not delivered to Telegram", exc_info=True)
        return await self._email(row)

    async def _email(self, row):
        to = row.get("receipt_email") or await self.db.user_email(row["user_id"])
        if not to or not self.mail:
            await self.db.receipt_mail_done(row["id"], sent=False)   # no address: the link stays in the operation history
            return "issued"
        try:
            await self.mail(to, row["receipt_url"], int(row["amount_minor"]) / 100)
        except Exception as exc:
            log.warning("receipt e-mail failed: %s", type(exc).__name__)
            await self.db.receipt_mail_retry(row["id"], BACKOFF[min(int(row["receipt_attempts"]), len(BACKOFF) - 1)], MAX_ATTEMPTS)
            return "issued"
        await self.db.receipt_mail_done(row["id"], sent=True)
        return "emailed"

    async def _backoff(self, row, why):
        failed = await self.db.receipt_retry(row["id"], BACKOFF[min(int(row["receipt_attempts"]) - 1, len(BACKOFF) - 1)], MAX_ATTEMPTS)
        log.warning("receipt for intent %s: %s (attempt %s)", row["id"], why, row["receipt_attempts"])
        if failed:
            await self._alert(row, why)
        return "failed" if failed else "retry"

    async def _fail(self, row, why):
        await self.db.receipt_fail(row["id"])
        log.error("receipt for intent %s rejected: %s", row["id"], why)
        await self._alert(row, why)
        return "failed"

    async def _alert(self, row, why):
        if self.alert:
            try:
                await self.alert(f"⚠️ Чек НПД не выписан: платёж ЮKassa на {int(row['amount_minor']) / 100:.2f} ₽ (intent {row['id']}). {why[:120]}")
            except Exception:
                log.warning("receipt alert was not delivered")

    async def run_due(self, limit=20):
        done = 0
        for intent_id in await self.db.receipt_due(limit):
            await self._safe(intent_id)
            done += 1
        return done

    async def cancel_for_payment(self, payment_id):
        """YooKassa fully refunded a payment: cancel its FNS receipt (once). Raises NalogTransient so the webhook is retried."""
        if not self.enabled or not payment_id:
            return None
        target = await self.db.receipt_cancel_target(payment_id)
        if target is None:
            return None
        await self.client.cancel_receipt(target["receipt_uuid"], CANCEL_COMMENT, target.get("paid_at"))
        await self.db.receipt_cancelled(target["id"])
        return "cancelled"

    async def run(self, interval=120):
        while True:
            try:
                await self.run_due()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.warning("receipt loop failed", exc_info=True)
            await asyncio.sleep(interval)
