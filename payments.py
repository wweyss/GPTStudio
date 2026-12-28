"""Telegram Stars (XTR) top-up packages; credits always go to paid_credits."""
import hashlib
import json
import logging
import math
import os
from dataclasses import dataclass
from decimal import Decimal

import cbr_rate
import pricing
from mini_app import credits_full

log = logging.getLogger(__name__)

CURRENCY = "XTR"
PAYLOAD_PREFIX = "topup"


def stars_for_rub(rub, usd_rub=None) -> int:
    """Stars that cover `rub` roubles: ceil(rub / (0.013 x CBR USD/RUB)) - a package never sells below its RUB nominal.
    The rate is the same one the finance reports use (pricing.star_rub_rate: STAR_USD x CBR, or the STAR_RUB_RATE override)."""
    rate = pricing.star_rub_rate(cbr_rate.last_known() if usd_rub is None else usd_rub)
    return max(1, math.ceil(Decimal(int(rub)) / rate))


@dataclass(frozen=True)
class Package:
    key: str
    credits: int
    rub: int   # nominal price in RUB (10 credits = 1 RUB); the Stars price is derived from it at the current CBR rate
    name: str = ""

    @property
    def stars(self) -> int:
        return stars_for_rub(self.rub)


# Tokenomics V2.1: 10 credits = 1 RUB. Stars are computed from the RUB nominal (see stars_for_rub), never typed in by hand.
# Every package is pure paid_credits at 0.10 RUB/credit (10 credits = 1 RUB), with no package bonus: free bonus_credits come only
# from registration, the Telegram channel, referrals and the starter generations.
PACKAGES = {p.key: p for p in (
    Package("p1000", 1000, 100, "Старт"),
    Package("p2500", 2500, 250, "Базовый"),
    Package("p5000", 5000, 500, "Оптимальный"),
    Package("p10000", 10000, 1000, "Профи"),
    Package("p25000", 25000, 2500, "Студия"),
)}


# Any whole-rouble amount (site YooKassa only): credits are always rub x 10, no bonus, computed here and never taken from the client.
def _env_int(name, default, lo, hi):
    try:
        return max(lo, min(hi, int(os.getenv(name, "").strip() or default)))
    except ValueError:
        return default


MIN_CUSTOM_RUB = 50
MAX_CUSTOM_RUB = _env_int("CUSTOM_TOPUP_MAX_RUB", 50000, MIN_CUSTOM_RUB, 1_000_000)   # one ceiling for the API, the form and the input fields


def custom_package(rub):
    """Package for a free amount in whole roubles, else None (bool / float / string / out of range are rejected)."""
    if type(rub) is not int or not MIN_CUSTOM_RUB <= rub <= MAX_CUSTOM_RUB:
        return None
    return Package("custom", rub * 10, rub, "Своя сумма")


def rub_minor(package):
    """RUB price in kopecks (what a payment intent freezes for RUB providers)."""
    return package.rub * 100


def stars_label(package):
    return credits_full(package.credits) + f" — {package.stars:,} ⭐".replace(",", " ")


def payload_for(user_id, package):
    return f"{PAYLOAD_PREFIX}:{package.key}:{user_id}"


def package_from_payload(payload, user_id):
    """Package for a payload issued to this very user, else None."""
    try:
        prefix, key, uid = payload.split(":")
        if prefix == PAYLOAD_PREFIX and int(uid) == user_id:
            return PACKAGES.get(key)
    except (AttributeError, ValueError):
        pass
    return None


INTENT_PREFIX = "pi"


def intent_payload(intent_id):
    """Payload of an invoice whose terms are frozen in a payment intent (<= 128 bytes)."""
    return f"{INTENT_PREFIX}:{intent_id}"


def intent_id_from_payload(payload):
    """UUID string of a payment intent payload, else None (legacy `topup:<key>:<uid>` payloads keep working)."""
    import uuid
    try:
        prefix, value = payload.split(":")
        if prefix == INTENT_PREFIX:
            return str(uuid.UUID(value))
    except (AttributeError, ValueError):
        pass
    return None


def intent_matches(intent, payment, user_id):
    """True only if the intent belongs to this user and still says exactly what the payment pays (frozen terms)."""
    return bool(intent and intent["user_id"] == user_id and intent["provider"] == "telegram_stars"
                and intent["currency"] == payment.currency == CURRENCY and intent["amount_minor"] == payment.total_amount
                and intent["status"] in ("created", "pending", "paid"))


def invoice_kwargs(user_id, package, payload=None):
    """Arguments for Bot.send_invoice / Message.answer_invoice (Stars: empty provider token)."""
    from aiogram.types import LabeledPrice
    title = f"{credits_full(package.credits)} GPT Studio"
    return {
        "title": title,
        "description": f"Пополнение основного баланса: {credits_full(package.credits)}. Не сгорают.",
        "payload": payload or payload_for(user_id, package),
        "currency": CURRENCY,
        "provider_token": "",
        "prices": [LabeledPrice(label=title, amount=package.stars)],
    }


# ---- payments Telegram took but we could not credit yet: one private JSON file per charge under <RESULT storage>/stars-pending
def _pending_path(root, charge_id):
    return os.path.join(root, "stars-pending", hashlib.sha256(charge_id.encode()).hexdigest() + ".json")


def save_pending(root, record):
    path = _pending_path(root, record["telegram_payment_charge_id"])
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    with open(path + ".tmp", "w", encoding="utf-8") as fh:
        json.dump(record, fh)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(path + ".tmp", path)


def load_pending(root):
    folder = os.path.join(root, "stars-pending")
    records = []
    for name in sorted(os.listdir(folder)) if os.path.isdir(folder) else ():
        if name.endswith(".json"):
            try:
                with open(os.path.join(folder, name), encoding="utf-8") as fh:
                    records.append(json.load(fh))
            except (OSError, ValueError):
                log.error("unreadable pending payment file %s", name)
    return records


def drop_pending(root, charge_id):
    try:
        os.remove(_pending_path(root, charge_id))
    except FileNotFoundError:
        pass


def payment_valid(payment, user_id):
    """Package matching a SuccessfulPayment/PreCheckoutQuery (currency, amount, owner) or None."""
    package = package_from_payload(payment.invoice_payload, user_id)
    if package and payment.currency == CURRENCY and payment.total_amount == package.stars:
        return package
    return None
