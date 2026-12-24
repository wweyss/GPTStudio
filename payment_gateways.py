"""RUB (YooKassa, self-employed / НПД) and crypto (Crypto Pay) checkout clients.

Only creation of a payment and authoritative status lookup live here; the price, the credits and the crediting are decided by the
server (payment intent + Database.credit_stars_payment). Secrets come from the environment and are never logged.
"""
import hashlib
import hmac
import ipaddress
import json
import logging
import os
import re
import uuid
from decimal import Decimal

import aiohttp

log = logging.getLogger(__name__)
TIMEOUT = aiohttp.ClientTimeout(total=20)
YOOKASSA_API = "https://api.yookassa.ru/v3"
# Published YooKassa notification sources (https://yookassa.ru/developers/using-api/webhooks).
YOOKASSA_NETWORKS = tuple(ipaddress.ip_network(n) for n in (
    "185.71.76.0/27", "185.71.77.0/27", "77.75.153.0/25", "77.75.156.11/32", "77.75.156.35/32", "77.75.154.128/25", "2a02:5180::/32"))


class GatewayError(Exception):
    """A gateway call failed; the message is safe to log, never shown to the user."""


def yookassa_ip_ok(ip):
    try:
        addr = ipaddress.ip_address(str(ip).strip())
    except ValueError:
        return False
    return any(addr in net for net in YOOKASSA_NETWORKS)


def money(minor):
    """'100.00' from kopecks."""
    return str((Decimal(int(minor)) / 100).quantize(Decimal("0.01")))


def minor_from(value):
    try:
        return int((Decimal(str(value)) * 100).to_integral_value())
    except Exception:
        return None


async def _request(method, url, **kwargs):
    # explicit empty environment: payment calls never ride the AI proxy or inherit surprising proxy variables
    async with aiohttp.ClientSession(timeout=TIMEOUT, trust_env=False) as session:
        async with session.request(method, url, **kwargs) as resp:
            raw = await resp.text()
            try:
                data = json.loads(raw)
            except ValueError:
                data = {}
            if resp.status >= 400 or not isinstance(data, dict):
                raise GatewayError(f"{method} {url.split('?')[0]} -> HTTP {resp.status} {str(data.get('code') or data.get('error') or '')[:80]}")
            return data


class YooKassa:
    def __init__(self, shop_id, secret_key):
        self.shop_id, self.secret_key = shop_id, secret_key

    @classmethod
    def from_env(cls):
        return cls(os.getenv("YOOKASSA_SHOP_ID", "").strip(), os.getenv("YOOKASSA_SECRET_KEY", "").strip())

    @property
    def shop_visible(self):
        """The shop id alone makes the method visible in the top-up window; creating a payment also needs the secret key."""
        return bool(self.shop_id)

    @property
    def configured(self):
        return bool(self.shop_id and self.secret_key)

    def _auth(self):
        return aiohttp.BasicAuth(self.shop_id, self.secret_key)

    @staticmethod
    def receipt(intent, title, email):
        """Receipt data for the auto-receipt of a self-employed seller: one service, full prepayment, no VAT."""
        if not email:
            return None
        value = money(intent["amount_minor"])
        return {"customer": {"email": email},
                "items": [{"description": title[:128], "quantity": "1.00", "amount": {"value": value, "currency": "RUB"},
                           "vat_code": 1, "payment_subject": "service", "payment_mode": "full_payment"}]}

    async def create_payment(self, intent, title, return_url, email=None, embedded=False):
        """Redirect payment (cards RF and SBP are chosen on the YooKassa page), or embedded=True for the in-page checkout widget
        (returns confirmation_token). Idempotence key = the intent id."""
        if not self.configured:
            raise GatewayError("YooKassa is not configured")
        body = {"amount": {"value": money(intent["amount_minor"]), "currency": "RUB"}, "capture": True,
                "confirmation": {"type": "embedded"} if embedded else {"type": "redirect", "return_url": return_url},
                "description": title[:128], "metadata": {"intent_id": str(intent["id"]), "user_id": str(intent["user_id"])}}
        receipt = self.receipt(intent, title, email)
        if receipt:
            body["receipt"] = receipt
        data = await _request("POST", f"{YOOKASSA_API}/payments", json=body, auth=self._auth(), headers={"Idempotence-Key": str(intent["id"])})
        conf = data.get("confirmation") or {}
        if embedded:
            token = conf.get("confirmation_token")
            if not data.get("id") or not isinstance(token, str) or not token:
                raise GatewayError("YooKassa returned no confirmation token")
            return {"id": data["id"], "token": token, "url": None}
        url = conf.get("confirmation_url")
        if not data.get("id") or not url or not str(url).startswith("https://"):
            raise GatewayError("YooKassa returned no confirmation url")
        return {"id": data["id"], "url": url}

    async def get_payment(self, payment_id):
        if not re.fullmatch(r"[0-9a-zA-Z_.-]{8,64}", str(payment_id or "")):
            raise GatewayError("bad payment id")
        return await _request("GET", f"{YOOKASSA_API}/payments/{payment_id}", auth=self._auth())


    async def get_refund(self, refund_id):
        if not re.fullmatch(r"[0-9a-zA-Z_.-]{8,64}", str(refund_id or "")):
            raise GatewayError("bad refund id")
        return await _request("GET", f"{YOOKASSA_API}/refunds/{refund_id}", auth=self._auth())


class CryptoPay:
    """Crypto Pay (CryptoBot) invoices priced in RUB; the customer pays in any enabled asset."""

    def __init__(self, token, base=None):
        self.token = token
        self.base = (base or "https://pay.crypt.bot/api").rstrip("/")

    @classmethod
    def from_env(cls):
        return cls(os.getenv("CRYPTOBOT_TOKEN", "").strip(), os.getenv("CRYPTOBOT_API_URL", "").strip() or None)

    @property
    def configured(self):
        return bool(self.token)

    def _headers(self):
        return {"Crypto-Pay-API-Token": self.token}

    async def create_invoice(self, intent, title, return_url):
        if not self.configured:
            raise GatewayError("Crypto Pay is not configured")
        body = {"currency_type": "fiat", "fiat": "RUB", "amount": money(intent["amount_minor"]), "description": title[:1024],
                "payload": str(intent["id"]), "expires_in": 3600, "allow_comments": False, "allow_anonymous": False,
                "paid_btn_name": "callback", "paid_btn_url": return_url}
        data = await _request("POST", f"{self.base}/createInvoice", json=body, headers=self._headers())
        res = data.get("result") or {}
        url = res.get("bot_invoice_url") or res.get("pay_url")
        if not data.get("ok") or not res.get("invoice_id") or not url or not str(url).startswith("https://"):
            raise GatewayError("Crypto Pay returned no invoice")
        return {"id": str(res["invoice_id"]), "url": url}

    async def get_invoice(self, invoice_id):
        if not re.fullmatch(r"[0-9]{1,20}", str(invoice_id or "")):
            raise GatewayError("bad invoice id")
        data = await _request("GET", f"{self.base}/getInvoices", params={"invoice_ids": str(invoice_id)}, headers=self._headers())
        items = ((data.get("result") or {}).get("items")) or []
        if not data.get("ok") or not items:
            raise GatewayError("invoice not found")
        return items[0]

    def signature_ok(self, raw_body, signature):
        """crypto-pay-api-signature = HMAC-SHA256(body, key = SHA256(token)), hex."""
        if not self.token or not signature:
            return False
        key = hashlib.sha256(self.token.encode()).digest()
        return hmac.compare_digest(hmac.new(key, raw_body, hashlib.sha256).hexdigest(), str(signature).strip().lower())


def new_key():
    return str(uuid.uuid4())
