"""PostgreSQL-only storage for GPT Studio; async SQLAlchemy Core."""
import logging
from decimal import Decimal
import os
import re
from dataclasses import dataclass

import cbr_rate
import pricing
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

SCHEMA_REVISION = "0059_funds_refusals"
# Mini App request ids are replay-protected for longer than any auth credential lives (initData / token: 1 h).
CLAIM_RETENTION_HOURS = 2
# Transaction-scoped lock shared by every bot process for the global AI quota.
AI_QUOTA_LOCK = 817263041
# Namespace for per-user locks: pg_advisory_xact_lock(AI_USER_LOCK_NS, hashtext(user_id)).
AI_USER_LOCK_NS = 817263042
WELCOME_BONUS = 250   # One-time welcome bonus (bonus_credits), claimed explicitly.
STARTER_CT = WELCOME_BONUS
TELEGRAM_LINK_BONUS = WELCOME_BONUS   # One-time bonus for linking Telegram to a web account: the existing welcome-bonus sum, paid once per telegram_id.
NOTIFICATION_KINDS = ("generation_done", "bonus", "trend_approved", "trend_rejected", "promo", "support_reply")
NOTIFICATIONS_KEEP = 50   # newest rows returned to the bell; older ones are never shown
THEMES = ("default", "burgundy", "emerald", "sapphire", "ruby", "orchid", "indigo", "platinum", "titanium", "crimson", "aqua", "amethyst")
THEME_ALIASES = {"luxury": "burgundy"}  # retired theme -> its replacement
TRIAL_IP_LIMIT = 2    # free trials per IP hash per TRIAL_IP_DAYS
TRIAL_IP_DAYS = 30
TRIAL_PROVIDERS = ("telegram", "google", "yandex")   # only real, provider-verified identities may take the free trial (never e-mail)
REFERRAL_MIN_RUB = 50.0   # a payment below this does not trigger the referral reward (it stays available for the next one)
REFERRAL_BONUS = 20   # Per side, paid after the invitee's first successful payment.
BONUS_TTL_DAYS = 30   # Lifetime of promotional bonus_credits (referral / top-up). Welcome and gift bonuses never expire.


@dataclass(frozen=True)
class PaymentResult:
    """Outcome of credit_stars_payment; truthy only when the payment was credited now."""
    credited: bool
    referrer_id: int | None = None  # set when this payment triggered the referral reward

    def __bool__(self):
        return self.credited

    def __int__(self):
        return int(self.credited)

    def __radd__(self, other):  # lets sum(results) count credited payments like bools
        return other + int(self)


@dataclass(frozen=True)
class Reservation:
    """Credits frozen before an API call: ledger row plus the split they were taken from."""
    ledger_id: int
    paid: int
    bonus: int
    bonus_exp: int = 0          # part of `bonus` that was the expiring (promotional) bucket
    bonus_exp_at: object = None  # its original expires_at (timestamptz) - never extended on restore

    @property
    def total(self):
        return self.paid + self.bonus


def database_url(value=None):
    url = (value if value is not None else os.getenv("DATABASE_URL", "")).strip()
    if not url.startswith("postgresql+asyncpg://"):
        raise ValueError("DATABASE_URL must use postgresql+asyncpg://")
    return url


async def query(conn, sql, **params):
    return await conn.execute(text(sql), params)


HISTORY_RETENTION_SECONDS = {"1h": 3600, "24h": 86400, "7d": 7 * 86400, "30d": 30 * 86400, "90d": 90 * 86400}
DEFAULT_RETENTION = "90d"
MAX_RETENTION_SECONDS = 90 * 86400


def retention_seconds(value):
    """Visible lifetime of history in seconds; unknown/NULL falls back to the 90-day ceiling."""
    return min(HISTORY_RETENTION_SECONDS.get(value, MAX_RETENTION_SECONDS), MAX_RETENTION_SECONDS)


class PaymentMismatch(ValueError):
    """A payment does not match the terms frozen in its payment intent (owner / credits / amount / currency / state)."""


class BudgetExceeded(Exception):
    """The atomic spend / API-budget check refused a reservation ('limit' = per-user hourly cap, 'budget' = global API budget)."""

    def __init__(self, kind):
        super().__init__(kind)
        self.kind = kind


def _fully_refunded(row) -> bool:
    """One payment row of has_net_deposit. Telegram refunds Stars in full; YooKassa may refund in parts (legacy rows only recorded rounded coins)."""
    if row["provider"] == "yookassa":
        if row.get("refund_events"):
            # A rounded debit can reach the credit limit before the last kopeck.
            return sum(event["minor"] for event in row["refund_events"]) >= row["amount_minor"]
        noted = sum(int(n) for n in re.findall(r"refund:[^=;]+=(\d+);", row["note"] or ""))
        return max(noted, int(row["taken"])) >= int(row["amount"])
    return bool(row["refunded_at"] or row["marked"] or int(row["taken"]) > 0)


class Database:
    def __init__(self, url=None):
        self.engine = create_async_engine(
            database_url(url), pool_pre_ping=True, pool_size=5, max_overflow=5,
            pool_timeout=10, hide_parameters=True, connect_args={"timeout": 10, "command_timeout": 15},
        )

    async def init(self):
        # Deployment applies migrations separately; never silently create/reset a database.
        async with self.engine.connect() as conn:
            revisions = (await query(conn, "SELECT version_num FROM alembic_version")).scalars().all()
            if revisions != [SCHEMA_REVISION]:
                raise RuntimeError("Unexpected database schema; apply the approved Alembic migration")

    async def close(self):
        await self.engine.dispose()

    async def ensure_user(self, user_id, username, referrer_id=None, *, marketing_payload=None, marketing_platform="bot"):
        """Register on first sight (0 credits) and return the live balance.
        referrer_id is stored only for a brand-new user and never overwritten or self-referencing."""
        async with self.engine.begin() as conn:
            # a Telegram id already linked to another (web) account must never earn a second welcome bonus
            owned = (await query(conn, "SELECT user_id FROM auth_identities WHERE provider='telegram' AND provider_subject=:s AND user_id<>:uid",
                                 s=str(user_id), uid=user_id)).scalar_one_or_none() is not None
            inserted = (await query(conn, """
                INSERT INTO users(user_id, username, referrer_id, telegram_id, welcome_bonus_at)
                VALUES (:uid, :name, (SELECT user_id FROM users WHERE user_id=:ref AND user_id<>:uid),
                       CASE WHEN :owned THEN NULL ELSE CAST(:uid AS BIGINT) END, CASE WHEN :owned THEN now() END)
                ON CONFLICT (user_id) DO NOTHING RETURNING user_id
            """, uid=user_id, name=username, ref=referrer_id, owned=owned)).scalar_one_or_none()
            if inserted is not None:
                await query(conn, "INSERT INTO auth_identities(user_id, provider, provider_subject) VALUES (:uid, 'telegram', :s) ON CONFLICT DO NOTHING", uid=user_id, s=str(user_id))
                await query(conn, "INSERT INTO wallets(user_id, balance) VALUES (:uid, 0)", uid=user_id)
            else:
                await query(conn, "UPDATE users SET username=:name WHERE user_id=:uid AND username IS DISTINCT FROM :name", uid=user_id, name=username)
            await query(conn, """
                INSERT INTO preferences(user_id) VALUES (:uid) ON CONFLICT (user_id) DO NOTHING
            """, uid=user_id)
            await self._expire_bonus(conn, user_id)
            if marketing_payload:
                from marketing.runtime import claim_telegram
                # Linked identities belong to the canonical account, not a raw
                # Telegram-id stub that the legacy bot registration may create.
                account = (await query(conn, "SELECT user_id FROM auth_identities WHERE provider='telegram' AND provider_subject=:s",
                                       s=str(user_id))).scalar_one_or_none()
                await claim_telegram(conn, account or user_id, marketing_payload, marketing_platform)
            return (await query(conn, "SELECT balance FROM wallets WHERE user_id=:uid", uid=user_id)).scalar_one()

    async def _expire_bonus(self, conn, user_id):
        """Burn the promotional part (bonus_expiring_credits) whose 30-day lifetime is over and record it in the ledger.
        Permanent bonus credits (welcome / gift) stay. Returns the burned amount."""
        burned = (await query(conn, """
            WITH old AS (
                SELECT user_id, bonus_expiring_credits AS burn FROM wallets
                WHERE user_id=:uid AND bonus_expiring_credits>0 AND bonus_expires_at IS NOT NULL AND bonus_expires_at<=now()
                FOR UPDATE
            )
            UPDATE wallets w SET bonus_credits=w.bonus_credits-old.burn, bonus_expiring_credits=0,
                balance=w.balance-old.burn, bonus_expires_at=NULL
            FROM old WHERE w.user_id=old.user_id RETURNING old.burn
        """, uid=user_id)).scalar_one_or_none()
        if burned:
            await query(conn, "INSERT INTO ledger(user_id, amount, reason) VALUES (:uid, :amount, :reason)",
                        uid=user_id, amount=-burned, reason="Сгорание бонусных кредитов (30 дней)")
        return burned or 0

    async def _grant_bonus(self, conn, user_id, amount, reason, *, permanent=False):
        """Add bonus_credits with a ledger row. permanent=True (welcome / gift): never expires. Otherwise promotional:
        it joins the expiring part, whose lifetime restarts at BONUS_TTL_DAYS."""
        await self._expire_bonus(conn, user_id)
        if permanent:
            await query(conn, "UPDATE wallets SET bonus_credits=bonus_credits+:a, balance=balance+:a WHERE user_id=:uid",
                        a=amount, uid=user_id)
        else:
            await query(conn, """
                UPDATE wallets SET bonus_credits=bonus_credits+:a, bonus_expiring_credits=bonus_expiring_credits+:a, balance=balance+:a,
                    bonus_expires_at=now() + make_interval(days => :days)
                WHERE user_id=:uid
            """, a=amount, days=BONUS_TTL_DAYS, uid=user_id)
        await query(conn, "INSERT INTO ledger(user_id, amount, reason) VALUES (:uid, :amount, :reason)",
                    uid=user_id, amount=amount, reason=reason)
        await self._notify(conn, user_id, "bonus", f"Начислено {int(amount)} бонусных монеток", reason, "#wallet")

    async def _notify(self, conn, user_id, kind, title, body="", link="", ref=None):
        """Best-effort row for the notification bell, inside the caller's transaction but behind a SAVEPOINT: a notification problem
        (missing table, bad data) can never roll back or block a balance / moderation change. `ref` makes the row idempotent."""
        if kind not in NOTIFICATION_KINDS:
            return False
        try:
            async with conn.begin_nested():
                await query(conn, "INSERT INTO user_notifications(user_id, kind, title, body, link, ref) VALUES (:u, :k, :t, :b, :l, :r) "
                                  "ON CONFLICT DO NOTHING", u=user_id, k=kind, t=str(title)[:120], b=str(body or "")[:300], l=str(link or "")[:200], r=ref)
            return True
        except Exception:
            return False

    async def add_notification(self, user_id, kind, title, body="", link="", ref=None):
        async with self.engine.begin() as conn:
            return await self._notify(conn, user_id, kind, title, body, link, ref)

    async def list_notifications(self, user_id):
        """-> (newest NOTIFICATIONS_KEEP rows, unread count, promo consent)."""
        async with self.engine.connect() as conn:
            rows = (await query(conn, "SELECT id, kind, title, body, link, ref, created_at, read_at FROM user_notifications WHERE user_id=:u "
                                      "ORDER BY id DESC LIMIT :n", u=user_id, n=NOTIFICATIONS_KEEP)).mappings().all()
            unread = (await query(conn, "SELECT count(*) FROM user_notifications WHERE user_id=:u AND read_at IS NULL", u=user_id)).scalar_one()
            promos = (await query(conn, "SELECT promos FROM notification_settings WHERE user_id=:u", u=user_id)).scalar_one_or_none()
        return ([{**r, "created_at": r["created_at"].isoformat(), "read": r["read_at"] is not None} for r in rows], int(unread), bool(promos))

    async def mark_notifications_read(self, user_id, ids=None):
        """ids=None marks every unread row of the account; otherwise only the listed ids (always scoped to the account)."""
        async with self.engine.begin() as conn:
            if ids is None:
                res = await query(conn, "UPDATE user_notifications SET read_at=now() WHERE user_id=:u AND read_at IS NULL", u=user_id)
            else:
                res = await query(conn, "UPDATE user_notifications SET read_at=now() WHERE user_id=:u AND read_at IS NULL AND id = ANY(:ids)",
                                  u=user_id, ids=[int(i) for i in ids])
        return res.rowcount

    async def set_promo_consent(self, user_id, enabled):
        async with self.engine.begin() as conn:
            await query(conn, "INSERT INTO notification_settings(user_id, promos) VALUES (:u, :p) "
                              "ON CONFLICT (user_id) DO UPDATE SET promos=EXCLUDED.promos, updated_at=now()", u=user_id, p=bool(enabled))

    async def broadcast_promo(self, title, body="", link=""):
        """A promo / announcement for the bell of every account that agreed to receive them in the profile. Returns the number of accounts."""
        async with self.engine.begin() as conn:
            res = await query(conn, "INSERT INTO user_notifications(user_id, kind, title, body, link) "
                                    "SELECT user_id, 'promo', :t, :b, :l FROM notification_settings WHERE promos",
                              t=str(title)[:120], b=str(body or "")[:300], l=str(link or "")[:200])
        return res.rowcount

    async def set_saved_prompt_category(self, user_id, prompt_id, category):
        async with self.engine.begin() as conn:
            res = await query(conn, "UPDATE saved_prompts SET category=:c WHERE id=:id AND user_id=:uid AND deleted_at IS NULL",
                              c=category, id=prompt_id, uid=user_id)
        return res.rowcount > 0

    async def _revoke_bonus(self, conn, user_id, amount, reason):
        """Take back up to `amount` bonus credits (the expiring promotional part first); never below zero, once per `reason`.
        Returns the amount actually taken (a bonus that was already spent cannot be clawed back)."""
        if (await query(conn, "SELECT 1 FROM ledger WHERE user_id=:u AND reason=:r", u=user_id, r=reason)).scalar_one_or_none():
            return 0
        row = (await query(conn, "SELECT bonus_credits, bonus_expiring_credits FROM wallets WHERE user_id=:u FOR UPDATE", u=user_id)).one_or_none()
        take = min(int(amount), int(row[0])) if row else 0
        if take <= 0:
            return 0
        from_exp = min(take, int(row[1]))
        await query(conn, """
            UPDATE wallets SET bonus_credits=bonus_credits-:t, bonus_expiring_credits=bonus_expiring_credits-:e, balance=balance-:t,
                bonus_expires_at=CASE WHEN bonus_expiring_credits-:e <= 0 THEN NULL ELSE bonus_expires_at END WHERE user_id=:u
        """, t=take, e=from_exp, u=user_id)
        await query(conn, "INSERT INTO ledger(user_id, amount, reason) VALUES (:u, :a, :r)", u=user_id, a=-take, r=reason)
        return take

    async def _revoke_referral_bonus(self, conn, user_id, charge_id, *, full=True):
        """Rule: the bonus is revoked only when the first payment is refunded IN FULL (full=True). A partial refund never
        takes it back (it would let a tiny refund wipe the whole bonus); a later refund that completes the payment
        revokes it. Idempotent per charge (_revoke_bonus journals once per reason, never below zero).
        The refunded payment was the first one of a referred user and paid REFERRAL_BONUS to both sides: take the bonus back
        (idempotent, never below zero, journaled in the ledger). -> {'referrer': taken, 'user': taken}."""
        out = {"referrer": 0, "user": 0}
        if not full:
            return out
        first = (await query(conn, "SELECT MIN(id) FROM ledger WHERE user_id=:u AND charge_id IS NOT NULL", u=user_id)).scalar_one_or_none()
        this = (await query(conn, "SELECT id FROM ledger WHERE user_id=:u AND charge_id=:c", u=user_id, c=charge_id)).scalar_one_or_none()
        user = (await query(conn, "SELECT referrer_id, referral_rewarded_at FROM users WHERE user_id=:u", u=user_id)).one_or_none()
        if not user or user[0] is None or user[1] is None or first is None or first != this:
            return out
        referrer = user[0]
        granted = (await query(conn, "SELECT 1 FROM ledger WHERE user_id=:r AND reason=:why", r=referrer,
                               why=f"Бонус за приглашённого друга (ID {user_id})")).scalar_one_or_none()
        if granted:
            out["referrer"] = await self._revoke_bonus(conn, referrer, REFERRAL_BONUS, f"Отзыв бонуса за приглашённого друга (ID {user_id}, charge {charge_id})")
        if (await query(conn, "SELECT 1 FROM ledger WHERE user_id=:u AND reason='Бонус за первую оплату по приглашению'", u=user_id)).scalar_one_or_none():
            out["user"] = await self._revoke_bonus(conn, user_id, REFERRAL_BONUS, f"Отзыв бонуса за первую оплату по приглашению (charge {charge_id})")
        return out

    async def referrer_of(self, user_id):
        async with self.engine.connect() as conn:
            return (await query(conn, "SELECT referrer_id FROM users WHERE user_id=:u", u=user_id)).scalar_one_or_none()

    async def welcome_bonus_claimed(self, user_id):
        async with self.engine.connect() as conn:
            return (await query(conn, "SELECT welcome_bonus_at IS NOT NULL FROM users WHERE user_id=:uid",
                                uid=user_id)).scalar_one_or_none() is True

    async def claim_welcome_bonus(self, user_id):
        """Grant WELCOME_BONUS exactly once per telegram_id. True = granted now."""
        async with self.engine.begin() as conn:
            claimed = (await query(conn, """
                UPDATE users SET welcome_bonus_at=now() WHERE user_id=:uid AND welcome_bonus_at IS NULL RETURNING user_id
            """, uid=user_id)).scalar_one_or_none()
            if claimed is None:
                return False
            await self._grant_bonus(conn, user_id, WELCOME_BONUS, "Приветственный бонус", permanent=True)
            return True

    async def bonus_expiry(self, user_id):
        """Expiry timestamp of the promotional (expiring) bonus_credits, or None."""
        async with self.engine.connect() as conn:
            return (await query(conn, """
                SELECT bonus_expires_at FROM wallets WHERE user_id=:uid AND bonus_expiring_credits>0
            """, uid=user_id)).scalar_one_or_none()

    async def _spend(self, conn, user_id, amount, paid_only):
        """Debit bonus first, then paid (paid only for premium). Returns (paid, bonus) or None."""
        await self._expire_bonus(conn, user_id)
        row = (await query(conn, "SELECT paid_credits, bonus_credits, bonus_expiring_credits, bonus_expires_at FROM wallets "
                                 "WHERE user_id=:uid FOR UPDATE", uid=user_id)).one_or_none()
        if row is None:
            return None
        paid_have, bonus_have, exp_have, exp_at = row
        bonus = 0 if paid_only else min(bonus_have, amount)
        exp = min(exp_have, bonus)  # the expiring bucket is spent first
        paid = amount - bonus
        if paid > paid_have:
            return None
        await query(conn, """
            UPDATE wallets SET paid_credits=paid_credits-:p, bonus_credits=bonus_credits-:b, balance=balance-:t,
                bonus_expiring_credits=GREATEST(bonus_expiring_credits-:b, 0)
            WHERE user_id=:uid
        """, p=paid, b=bonus, t=amount, uid=user_id)
        return paid, bonus, exp, (exp_at if exp else None)

    async def _restore(self, conn, user_id, paid, bonus, bonus_exp, exp_at):
        """Give frozen credits back to the exact buckets they came from. The expiring part keeps its ORIGINAL expiry:
        if it passed meanwhile it burns instead of turning permanent. Returns the amount actually restored."""
        perm = bonus - bonus_exp
        alive = 0
        if bonus_exp > 0:
            alive = bonus_exp if exp_at is not None and (await query(conn, "SELECT CAST(:t AS TIMESTAMPTZ) > now()", t=exp_at)).scalar_one() else 0
        await self._expire_bonus(conn, user_id)
        await query(conn, """
            UPDATE wallets SET paid_credits=paid_credits+:p, bonus_credits=bonus_credits+:b, bonus_expiring_credits=bonus_expiring_credits+:e,
                balance=balance+:t,
                bonus_expires_at=CASE WHEN CAST(:e AS BIGINT) > 0 THEN GREATEST(COALESCE(bonus_expires_at, CAST(:ea AS TIMESTAMPTZ)), CAST(:ea AS TIMESTAMPTZ))
                                      ELSE bonus_expires_at END
            WHERE user_id=:uid
        """, p=paid, b=perm + alive, e=alive, t=paid + perm + alive, ea=exp_at, uid=user_id)
        return paid + perm + alive

    async def change_balance(self, user_id, amount, reason, *, paid_only=False):
        """Credit (amount>0 -> paid_credits) or debit (bonus first, then paid)."""
        if not isinstance(amount, int) or isinstance(amount, bool) or amount == 0:
            return False
        async with self.engine.begin() as conn:
            if amount > 0:
                ok = (await query(conn, """
                    UPDATE wallets SET paid_credits=paid_credits+:a, balance=balance+:a
                    WHERE user_id=:uid RETURNING user_id
                """, a=amount, uid=user_id)).scalar_one_or_none() is not None
            else:
                ok = await self._spend(conn, user_id, -amount, paid_only) is not None
            if ok:
                await query(conn, "INSERT INTO ledger(user_id, amount, reason) VALUES (:uid, :amount, :reason)",
                            uid=user_id, amount=amount, reason=reason)
            return ok

    async def claim_stars_checkout(self, intent_id, user_id, checkout_id):
        """One Telegram checkout per invoice. A duplicate delivery of the same query is safe."""
        import hashlib
        marker = "stars-checkout:" + hashlib.sha256(checkout_id.encode()).hexdigest()
        async with self.engine.begin() as conn:
            return (await query(conn, """
                UPDATE payment_intents SET note=:marker, updated_at=now()
                WHERE id=CAST(:i AS UUID) AND user_id=:u AND provider='telegram_stars'
                  AND status IN ('created','pending') AND external_id IS NULL
                  AND (note IS NULL OR note='' OR note=:marker)
                RETURNING id
            """, marker=marker, i=str(intent_id), u=user_id)).scalar_one_or_none() is not None

    async def credit_stars_payment(self, user_id, credits, stars, charge_id, *, intent_id=None, currency="XTR", provider="telegram_stars", reason=None):
        """Credit paid_credits for a Stars payment exactly once per charge_id.
        Truthy PaymentResult = credited now; falsy = duplicate charge_id (or unknown user).
        The first payment of a referred user also pays REFERRAL_BONUS to both sides (result.referrer_id).
        Other providers reuse it: `stars` is then the frozen amount in minor units (kopecks for RUB), `provider` must match the intent."""
        if not charge_id or not isinstance(credits, int) or credits <= 0:
            raise ValueError("charge_id and positive credits are required")
        async with self.engine.begin() as conn:
            # The unique index makes the ledger row the idempotency guard; wallet moves only if it was inserted.
            wallet = (await query(conn, "SELECT 1 FROM wallets WHERE user_id=:uid FOR UPDATE", uid=user_id)).scalar_one_or_none()
            if intent_id is not None:
                # terms frozen at invoice time: what is credited is what the invoice promised, never today's tariff
                intent = (await query(conn, "SELECT user_id, provider, credits, amount_minor, currency, status, external_id FROM payment_intents "
                                            "WHERE id=CAST(:i AS UUID) FOR UPDATE", i=str(intent_id))).mappings().one_or_none()
                if (intent is None or intent["provider"] != provider or intent["user_id"] != user_id or intent["credits"] != credits or intent["amount_minor"] != stars
                        or intent["currency"] != currency or (intent["status"] not in ("created", "pending", "paid")
                            and not (provider == "telegram_stars" and intent["external_id"]
                                     and intent["status"] in ("refunded", "reconciliation"))
                            # a paid YooKassa payment on an intent we marked failed/cancelled (timeout / racing events):
                            # credit only when the frozen external id IS this payment; the ledger charge_id stays the idempotency guard
                            and not (provider == "yookassa" and intent["external_id"] and charge_id == f"yk:{intent['external_id']}"
                                     and intent["status"] in ("failed", "cancelled")))):
                    raise PaymentMismatch("payment does not match its invoice")
            if wallet is None:
                return PaymentResult(False)
            inserted = (await query(conn, """
                INSERT INTO ledger(user_id, amount, reason, stars, charge_id)
                VALUES (:uid, :amount, :reason, :stars, :charge)
                ON CONFLICT (charge_id) WHERE charge_id IS NOT NULL DO NOTHING RETURNING id
            """, uid=user_id, amount=credits, stars=stars if currency == "XTR" else 0, charge=charge_id,
                reason=reason or f"Пополнение Telegram Stars: {stars} ⭐ (charge {charge_id})")).scalar_one_or_none()
            if inserted is None:
                return PaymentResult(False)
            await query(conn, """
                UPDATE wallets SET paid_credits=paid_credits+:a, balance=balance+:a WHERE user_id=:uid
            """, a=credits, uid=user_id)
            if (intent_id is not None and provider == "telegram_stars"
                    and intent["external_id"] and intent["external_id"] != charge_id):
                # Another actual charge for this invoice needs its own refund state.
                # Preserve the frozen terms and the parent invoice even after refund.
                import uuid
                await query(conn, """
                    INSERT INTO payment_intents(id, user_id, provider, package_key, credits, amount_minor,
                        currency, status, external_id, paid_at, legal_hash, legal_effective, receipt_email, idempotency_key)
                    SELECT CAST(:child AS UUID), user_id, provider, package_key, credits, amount_minor,
                        currency, 'paid', :charge, now(), legal_hash, legal_effective, receipt_email, :origin
                    FROM payment_intents WHERE id=CAST(:i AS UUID)
                """, child=str(uuid.uuid4()), charge=charge_id, i=str(intent_id),
                    origin=f"stars:{intent_id}:{inserted}")
            elif intent_id is not None:
                await query(conn, "UPDATE payment_intents SET status='paid', external_id=COALESCE(external_id, :c), paid_at=now(), updated_at=now() "
                                  "WHERE id=CAST(:i AS UUID)", c=charge_id, i=str(intent_id))
            # Anti-farming: the reward needs a real payment (>= REFERRAL_MIN_RUB) and never pays a self-referral.
            paid_rub = float(stars) * float(pricing.star_rub_rate(cbr_rate.last_known())) if currency == "XTR" else float(stars) / 100 if currency == "RUB" else 0.0
            referrer = (await query(conn, """
                UPDATE users SET referral_rewarded_at=now()
                WHERE user_id=:uid AND referrer_id IS NOT NULL AND referrer_id<>user_id AND referral_rewarded_at IS NULL
                  AND CAST(:paid AS float) >= CAST(:minpay AS float) RETURNING referrer_id
            """, uid=user_id, paid=paid_rub, minpay=REFERRAL_MIN_RUB)).scalar_one_or_none()
            if referrer is not None:
                await self._grant_bonus(conn, referrer, REFERRAL_BONUS, f"Бонус за приглашённого друга (ID {user_id})")
                await self._grant_bonus(conn, user_id, REFERRAL_BONUS, "Бонус за первую оплату по приглашению")
            rub = paid_rub
            await self._theme_payment(conn, user_id, rub)
            return PaymentResult(True, referrer)

    async def balances(self, user_id):
        async with self.engine.begin() as conn:
            await self._expire_bonus(conn, user_id)
            row = (await query(conn, "SELECT paid_credits, bonus_credits, balance FROM wallets WHERE user_id=:uid",
                               uid=user_id)).mappings().one_or_none()
            return dict(row) if row else None

    async def _budget_error(self, conn, user_id, amount, budget):
        """Atomic budget check inside the reserving transaction (the caller holds the per-user lock).
        budget = {"user_cr_per_hour": int, "global_usd_per_hour": float, "est_usd": Decimal}. -> None | 'limit' | 'budget'.
        Open reservations count: their estimated api_usd sits on the reservation row, so parallel requests cannot overshoot."""
        if not budget:
            return None
        cap = await self.effective_cap(user_id, int(budget.get("user_cr_per_hour") or 0))
        if cap > 0:
            spent = (await query(conn, """
                SELECT COALESCE(-SUM(amount), 0) FROM ledger WHERE user_id=:uid AND created_at > now() - interval '1 hour'
                  AND ((amount < 0 AND reason NOT LIKE 'Сгорание%' AND reason NOT LIKE 'Отзыв%') OR reason LIKE 'Возврат%')
            """, uid=user_id)).scalar_one()
            if max(0, int(spent)) + amount > cap:
                return "limit"
        gcap = float(budget.get("global_usd_per_hour") or 0)
        if gcap > 0 and budget.get("est_usd") is not None:
            await query(conn, "SELECT pg_advisory_xact_lock(CAST(:ns AS INTEGER), 0)", ns=AI_USER_LOCK_NS + 6)
            usd = (await query(conn, "SELECT COALESCE(SUM(api_usd), 0) FROM ledger WHERE created_at > now() - interval '1 hour'")).scalar_one()
            if float(usd) + float(budget["est_usd"]) > gcap:
                return "budget"
        return None

    async def _reserve_row(self, conn, user_id, amount, reason, split, est_usd):
        return (await query(conn, """
            INSERT INTO ledger(user_id, amount, reason, settle_state, api_usd, api_usd_estimated, res_paid, res_bonus, res_bonus_exp, res_bonus_exp_at)
            VALUES (:uid, :amount, :reason, 'reserved', CAST(:usd AS NUMERIC), CAST(:usd AS NUMERIC) IS NOT NULL, :p, :b, :e, CAST(:ea AS TIMESTAMPTZ)) RETURNING id
        """, uid=user_id, amount=-amount, reason=reason, usd=est_usd, p=split[0], b=split[1], e=split[2], ea=split[3])).scalar_one()

    async def reserve_credits(self, user_id, amount, reason, *, paid_only=False, budget=None):
        """Freeze `amount` credits before the API call. None if the allowed balance is too small; BudgetExceeded when the
        atomic spend / API-budget check refuses. The split is stored on the ledger row: a crash leaves a recoverable reservation."""
        if not isinstance(amount, int) or isinstance(amount, bool) or amount <= 0:
            raise ValueError("amount must be a positive int")
        async with self.engine.begin() as conn:
            if budget:
                await query(conn, "SELECT pg_advisory_xact_lock(CAST(:ns AS INTEGER), hashtext(:key))", ns=AI_USER_LOCK_NS + 4, key=str(user_id))
                verdict = await self._budget_error(conn, user_id, amount, budget)
                if verdict:
                    raise BudgetExceeded(verdict)
            split = await self._spend(conn, user_id, amount, paid_only)
            if split is None:
                return None
            ledger_id = await self._reserve_row(conn, user_id, amount, f"Резерв: {reason}", split, (budget or {}).get("est_usd"))
            return Reservation(ledger_id, *split)

    async def recover_stale_reservations(self, max_age_minutes=45, limit=100, collect=None):
        """Refund reservations that were never settled (crash / restart between Reserve and Capture) and do not belong to a job.
        Exactly-once thanks to the settle_state guard. Returns the number of refunded reservations.
        `collect` (a list) receives {"user_id", "label", "credits"} for every refunded reservation, so the caller can tell the user."""
        async with self.engine.connect() as conn:
            rows = (await query(conn, """
                SELECT l.id, l.user_id, l.res_paid, l.res_bonus, l.res_bonus_exp, l.res_bonus_exp_at, l.reason FROM ledger l
                WHERE l.settle_state='reserved' AND l.res_paid IS NOT NULL AND l.created_at < now() - make_interval(mins => :m)
                  AND NOT EXISTS (SELECT 1 FROM generation_jobs j WHERE j.reservation_ledger_id=l.id)
                ORDER BY l.id LIMIT :n
            """, m=max_age_minutes, n=limit)).mappings().all()
        done = 0
        for r in rows:
            if await self.refund_credits(r["user_id"], Reservation(r["id"], r["res_paid"], r["res_bonus"], r["res_bonus_exp"] or 0, r["res_bonus_exp_at"]),
                                         "Возврат: незавершённая операция"):
                done += 1
                if collect is not None:
                    collect.append({"user_id": r["user_id"], "label": str(r["reason"] or "").removeprefix("Резерв: "),
                                    "credits": int(r["res_paid"] or 0) + int(r["res_bonus"] or 0)})
        return done

    async def capture_credits(self, user_id, reservation, final, reason, *, api_usd=None, model=None, paid_only=False,
                              api_estimated=False):
        """Settle a reservation at `final` credits: return the unused rest or charge the shortfall
        (capped by what the allowed balance still holds). Records the real API_USD. Returns charged amount."""
        async with self.engine.begin() as conn:
            return await self._capture(conn, user_id, reservation, final, reason, api_usd, model, paid_only, api_estimated)

    async def _capture(self, conn, user_id, reservation, final, reason, api_usd, model, paid_only, api_estimated, provider_used=None):
        if not isinstance(final, int) or isinstance(final, bool) or final <= 0:
            raise ValueError("final must be a positive int")
        # settle exactly once: a second capture / a capture after a refund changes nothing
        opened = (await query(conn, """
            UPDATE ledger SET settle_state='captured' WHERE id=:id AND user_id=:uid AND (settle_state IS NULL OR settle_state='reserved')
            RETURNING id""", id=reservation.ledger_id, uid=user_id)).scalar_one_or_none()
        if opened is None:
            return 0
        charged = final
        settled_paid = reservation.paid
        if final < reservation.total:
            back = reservation.total - final
            # The charge consumed the buckets in spend order (expiring bonus, permanent bonus, paid), so the unused tail
            # goes back paid first, then permanent bonus, then the expiring bonus with its original expiry.
            back_paid = min(reservation.paid, back)
            settled_paid -= back_paid
            back_bonus = back - back_paid
            back_perm = min(reservation.bonus - reservation.bonus_exp, back_bonus)
            await self._restore(conn, user_id, back_paid, back_bonus, back_bonus - back_perm, reservation.bonus_exp_at)
        elif final > reservation.total:
            extra = final - reservation.total
            while extra:
                split = await self._spend(conn, user_id, extra, paid_only)
                if split is not None:
                    settled_paid += split[0]
                    break
                extra -= 1  # never fail a delivered answer: charge what is available
            charged = reservation.total + extra
        await query(conn, """
            UPDATE ledger SET amount=:amount, reason=:reason, api_usd=:api, model=:model, api_usd_estimated=:est, provider_used=COALESCE(:pu, provider_used),
                settled_paid_credits=:paid, settled_at=now()
            WHERE id=:id AND user_id=:uid
        """, amount=-charged, reason=reason, api=api_usd, model=model, est=bool(api_estimated), pu=provider_used, paid=settled_paid, id=reservation.ledger_id, uid=user_id)
        return charged

    async def refund_credits(self, user_id, reservation, reason):
        """Return a whole reservation to the exact balances it was taken from."""
        async with self.engine.begin() as conn:
            return await self._refund(conn, user_id, reservation, reason)

    async def _refund(self, conn, user_id, reservation, reason):
        """Idempotent: the reservation row flips to 'refunded' once; any repeat (or a refund after a capture) is a no-op -> False."""
        opened = (await query(conn, """
            UPDATE ledger SET settle_state='refunded', api_usd=NULL WHERE id=:id AND user_id=:uid AND (settle_state IS NULL OR settle_state='reserved')
            RETURNING id""", id=reservation.ledger_id, uid=user_id)).scalar_one_or_none()
        if opened is None:
            return False
        restored = await self._restore(conn, user_id, reservation.paid, reservation.bonus, reservation.bonus_exp, reservation.bonus_exp_at)
        await query(conn, "INSERT INTO ledger(user_id, amount, reason) VALUES (:uid, :amount, :reason)",
                    uid=user_id, amount=restored, reason=reason)
        return True

    async def ledger(self, user_id):
        async with self.engine.connect() as conn:
            return (await query(conn, """
                SELECT amount, reason, created_at FROM ledger WHERE user_id=:uid ORDER BY id DESC LIMIT 10
            """, uid=user_id)).mappings().all()

    async def operations(self, user_id, limit=50):
        """Own balance movements (top-ups, bonuses, charges, refunds), newest first.
        `state`: reserved (frozen, not yet settled) | captured | refunded | None; `partial`: a batch charged for fewer
        results than were reserved; `reconciling`: the provider outcome is being reviewed."""
        limit = max(1, min(int(limit), 100))
        async with self.engine.connect() as conn:
            rows = (await query(conn, """
                SELECT l.amount, l.reason, l.created_at, l.settle_state AS state, (l.refund_charge_id IS NOT NULL) AS is_refund,
                       COALESCE(j.status = 'reconciliation', FALSE) AS reconciling,
                       COALESCE(j.status = 'succeeded' AND j.charged_credits > 0 AND j.charged_credits < j.reserved_paid + j.reserved_bonus, FALSE) AS partial,
                       CASE WHEN p.receipt_status = 'issued' THEN p.receipt_url END AS receipt_url
                FROM ledger l LEFT JOIN generation_jobs j ON j.reservation_ledger_id = l.id
                LEFT JOIN payment_intents p ON p.provider = 'yookassa' AND l.charge_id IS NOT NULL AND l.charge_id = 'yk:' || p.external_id
                WHERE l.user_id=:uid ORDER BY l.id DESC LIMIT :lim""", uid=user_id, lim=limit)).mappings().all()
        return [dict(r) for r in rows]

    async def pending_intents(self, user_id, limit=5):
        """Own RUB payments that were started at the provider and are not settled yet (shown in the history as «ожидает оплаты»).
        They drop out by themselves: a credited payment is `paid` (and has its ledger row), an abandoned one is hidden after 15 minutes
        (the row stays: a late webhook still credits it)."""
        async with self.engine.connect() as conn:
            rows = (await query(conn, """
                SELECT id, provider, credits, amount_minor, created_at FROM payment_intents
                WHERE user_id=:u AND status IN ('created','pending') AND external_id IS NOT NULL AND provider='yookassa'
                  AND created_at > now() - interval '15 minutes' ORDER BY created_at DESC LIMIT :n""", u=user_id, n=max(1, min(int(limit), 20)))).mappings().all()
        return [dict(r) for r in rows]

    # ------------------------------------------------------------------ refused for lack of coins (what they asked, which model, how much was missing)
    FUNDS_REFUSAL_DAYS = 30
    FUNDS_REFUSAL_PROMPT = 500

    async def record_funds_refusal(self, user_id, action, model_slot, need, have, prompt):
        """One row per user, model and hour (repeats only count `attempts`); rows older than FUNDS_REFUSAL_DAYS go with the next write.
        Best-effort bookkeeping for the admin: the caller never lets a failure here change the 402 the user gets."""
        async with self.engine.begin() as conn:
            await query(conn, "DELETE FROM funds_refusals WHERE created_at < now() - make_interval(days => :d)", d=self.FUNDS_REFUSAL_DAYS)
            await query(conn, """
                INSERT INTO funds_refusals(user_id, action, model_slot, need, have, prompt, hour_bucket)
                VALUES (:u, :a, :m, :n, :h, :p, floor(extract(epoch FROM now()) / 3600)::bigint)
                ON CONFLICT (user_id, model_slot, hour_bucket)
                DO UPDATE SET attempts = funds_refusals.attempts + 1, last_at = now(), need = EXCLUDED.need, have = EXCLUDED.have""",
                        u=user_id, a=str(action)[:40], m=str(model_slot)[:80], n=int(need), h=int(have),
                        p=str(prompt or "")[:self.FUNDS_REFUSAL_PROMPT])

    async def list_funds_refusals(self, limit=200):
        """Newest first; `paid_after` = the same account paid for a top-up after the refusal (the wall turned into money)."""
        async with self.engine.connect() as conn:
            rows = (await query(conn, """
                SELECT f.id, f.user_id, f.action, f.model_slot, f.need, f.have, f.prompt, f.attempts, f.created_at, f.last_at,
                       EXISTS(SELECT 1 FROM payment_intents p WHERE p.user_id=f.user_id AND p.status='paid' AND p.created_at >= f.created_at) AS paid_after
                FROM funds_refusals f ORDER BY f.last_at DESC, f.id DESC LIMIT :n""", n=max(1, min(int(limit), 500)))).mappings().all()
        return [dict(r) for r in rows]

    async def funds_refusal_summary(self):
        """Per model: distinct people refused, attempts, median shortfall (need - have) and how many of them paid afterwards. Most attempts first."""
        async with self.engine.connect() as conn:
            rows = (await query(conn, """
                SELECT f.model_slot, min(f.action) AS action, count(DISTINCT f.user_id) AS users, sum(f.attempts) AS attempts,
                       percentile_cont(0.5) WITHIN GROUP (ORDER BY f.need - f.have) AS median_short,
                       count(DISTINCT f.user_id) FILTER (WHERE EXISTS(SELECT 1 FROM payment_intents p
                           WHERE p.user_id=f.user_id AND p.status='paid' AND p.created_at >= f.created_at)) AS paid_users
                FROM funds_refusals f GROUP BY f.model_slot ORDER BY sum(f.attempts) DESC, f.model_slot""")).mappings().all()
        return [{**dict(r), "users": int(r["users"]), "attempts": int(r["attempts"]), "paid_users": int(r["paid_users"]),
                 "median_short": round(float(r["median_short"]))} for r in rows]

    async def recent_pending_intents(self, user_id, provider, minutes=10):
        """Unsettled intents of one provider created in the last `minutes` (anti-spam: reuse a fresh duplicate, cap the pile)."""
        async with self.engine.connect() as conn:
            rows = (await query(conn, """
                SELECT id, user_id, provider, package_key, credits, amount_minor, currency, status, external_id, note, created_at FROM payment_intents
                WHERE user_id=:u AND provider=:p AND status IN ('created','pending') AND created_at > now() - make_interval(mins => :m)
                ORDER BY created_at DESC LIMIT 20""", u=user_id, p=provider, m=int(minutes))).mappings().all()
        return [dict(r) for r in rows]

    async def set_intent_note(self, intent_id, note):
        async with self.engine.begin() as conn:
            await query(conn, "UPDATE payment_intents SET note=:n WHERE id=CAST(:i AS UUID) AND status IN ('created','pending')", n=note, i=str(intent_id))

    async def wallet_overview(self, user_id):
        """One source for every surface (site, Mini App, bot): permanent / expiring bonus (+ burn date), frozen reservations,
        jobs under reconciliation. Expired promo credits are burned first, so the numbers never include dead credits."""
        async with self.engine.begin() as conn:
            await self._expire_bonus(conn, user_id)
            w = (await query(conn, "SELECT bonus_credits, bonus_expiring_credits, bonus_expires_at FROM wallets WHERE user_id=:u", u=user_id)).mappings().one_or_none()
            reserved = (await query(conn, "SELECT COALESCE(SUM(-amount), 0) FROM ledger WHERE user_id=:u AND settle_state='reserved'", u=user_id)).scalar_one()
            reconciling = (await query(conn, "SELECT COUNT(*) FROM generation_jobs WHERE user_id=:u AND status='reconciliation'", u=user_id)).scalar_one()
        w = w or {"bonus_credits": 0, "bonus_expiring_credits": 0, "bonus_expires_at": None}
        expiring = int(w["bonus_expiring_credits"])
        return {"bonus_permanent": int(w["bonus_credits"]) - expiring, "bonus_expiring": expiring,
                "bonus_expires_at": w["bonus_expires_at"].isoformat() if expiring and w["bonus_expires_at"] else None,
                "reserved": int(reserved), "reconciling": int(reconciling)}

    async def usage_counts(self, user_id):
        """Succeeded works of THIS account by kind: {'text': n, 'image': n, 'video': n, 'edit': n, 'music': n, 'voice': n}."""
        import models_catalog as mc
        async with self.engine.connect() as conn:
            rows = (await query(conn, "SELECT action, model_slot, COUNT(*) AS n FROM generation_jobs WHERE user_id=:uid AND status='succeeded' "
                                      "GROUP BY action, model_slot", uid=user_id)).mappings().all()
        out = {k: 0 for k in self.HISTORY_KINDS}
        for r in rows:
            if r["action"] == "text_request":
                out["text"] += r["n"]
            elif r["action"] == "photo_edit":
                out["edit"] += r["n"]
            elif r["action"] == "generate":
                spec = mc.ALL.get(r["model_slot"])
                if spec and spec.kind in out:
                    out[spec.kind] += r["n"]
        return out

    async def active_sessions(self, user_id):
        async with self.engine.connect() as conn:
            rows = (await query(conn, "SELECT created_at, expires_at FROM web_sessions WHERE user_id=:uid AND revoked_at IS NULL AND expires_at > now() "
                                      "ORDER BY created_at DESC LIMIT 20", uid=user_id)).mappings().all()
        return [dict(r) for r in rows]

    async def profile_stats(self, user_id):
        async with self.engine.connect() as conn:
            result = await query(conn, """
                SELECT (SELECT COUNT(*) FROM dialogs WHERE user_id=:uid) AS dialogs,
                       (SELECT COUNT(*) FROM messages m JOIN dialogs d ON d.id=m.dialog_id
                        WHERE d.user_id=:uid AND m.role='user') AS requests
            """, uid=user_id)
            return dict(result.mappings().one())

    async def _preference(self, user_id, column):
        # Column names are chosen exclusively by internal methods.
        if column not in {"mode", "section", "ai_enabled", "model_slot"}:
            raise ValueError("Unknown preference")
        async with self.engine.connect() as conn:
            return (await query(conn, f"SELECT {column} FROM preferences WHERE user_id=:uid", uid=user_id)).scalar_one()

    async def mode(self, user_id):
        return await self._preference(user_id, "mode")

    async def section(self, user_id):
        return await self._preference(user_id, "section")

    async def ai_enabled(self, user_id):
        return await self._preference(user_id, "ai_enabled")

    async def model_slot(self, user_id):
        return await self._preference(user_id, "model_slot")

    async def _set_preference(self, user_id, column, value):
        if column not in {"mode", "section", "ai_enabled"}:
            raise ValueError("Unknown preference")
        async with self.engine.begin() as conn:
            await query(conn, f"UPDATE preferences SET {column}=:value WHERE user_id=:uid", value=value, uid=user_id)

    async def set_section(self, user_id, section):
        if section not in ("home", "chat", "studio", "catalog", "profile", "wallet", "history", "help"):
            raise ValueError("Unknown section")
        await self._set_preference(user_id, "section", section)

    async def set_mode(self, user_id, mode):
        if mode not in ("fast", "creative"):
            raise ValueError("Unknown mode")
        await self._set_preference(user_id, "mode", mode)

    async def set_ai_enabled(self, user_id, enabled):
        await self._set_preference(user_id, "ai_enabled", bool(enabled))

    async def _lock_preferences(self, conn, user_id):
        return (await query(conn, """
            SELECT dialog_id, model_slot FROM preferences WHERE user_id=:uid FOR UPDATE
        """, uid=user_id)).mappings().one()

    async def _insert_dialog(self, conn, user_id):
        return (await query(conn, "INSERT INTO dialogs(user_id) VALUES (:uid) RETURNING id", uid=user_id)).scalar_one()

    async def new_dialog(self, user_id):
        async with self.engine.begin() as conn:
            await self._lock_preferences(conn, user_id)
            dialog = await self._insert_dialog(conn, user_id)
            await query(conn, "UPDATE preferences SET dialog_id=:dialog WHERE user_id=:uid", dialog=dialog, uid=user_id)
            return dialog

    async def save_exchange(self, user_id, prompt, answer, *, kind="demo", model_slot=None, reasoning=None):
        async with self.engine.begin() as conn:
            row = await self._lock_preferences(conn, user_id)
            dialog = row["dialog_id"]
            if dialog is None:
                dialog = await self._insert_dialog(conn, user_id)
                await query(conn, "UPDATE preferences SET dialog_id=:dialog WHERE user_id=:uid", dialog=dialog, uid=user_id)
            await query(conn, """
                INSERT INTO messages(dialog_id, role, content, kind, model_slot, reasoning)
                VALUES (:dialog, 'user', :prompt, :kind, :slot, NULL), (:dialog, 'assistant', :answer, :kind, :slot, :reasoning)
            """, dialog=dialog, prompt=prompt, answer=answer, kind=kind, slot=model_slot,
                reasoning=reasoning[:20000] if isinstance(reasoning, str) else None)

    async def save_user_message(self, user_id, job_id, prompt, *, model_slot=None):
        """Commit the question the moment the job is accepted (own timestamp; idempotent per job). Returns the message id or None if it already exists."""
        async with self.engine.begin() as conn:
            row = await self._lock_preferences(conn, user_id)
            dialog = row["dialog_id"]
            if dialog is None:
                dialog = await self._insert_dialog(conn, user_id)
                await query(conn, "UPDATE preferences SET dialog_id=:dialog WHERE user_id=:uid", dialog=dialog, uid=user_id)
            return (await query(conn, """
                INSERT INTO messages(dialog_id, role, content, kind, model_slot, job_id, created_at)
                VALUES (:dialog, 'user', :prompt, 'ai', :slot, CAST(:job AS UUID), clock_timestamp())
                ON CONFLICT (job_id, role) WHERE job_id IS NOT NULL DO NOTHING RETURNING id
            """, dialog=dialog, prompt=prompt, slot=model_slot, job=str(job_id))).scalar_one_or_none()

    async def save_assistant_message(self, user_id, job_id, prompt, answer, *, model_slot=None, reasoning=None):
        """Commit the answer of a job, idempotent per job (a retry / reconciliation never duplicates it). The question is created here when
        its early commit was lost, and both rows follow the user's CURRENT dialog (the backend may have started a fresh one). The answer gets its
        own, later timestamp than the question."""
        async with self.engine.begin() as conn:
            row = await self._lock_preferences(conn, user_id)
            dialog = row["dialog_id"]
            if dialog is None:
                dialog = await self._insert_dialog(conn, user_id)
                await query(conn, "UPDATE preferences SET dialog_id=:dialog WHERE user_id=:uid", dialog=dialog, uid=user_id)
            await query(conn, """
                INSERT INTO messages(dialog_id, role, content, kind, model_slot, job_id, created_at)
                VALUES (:dialog, 'user', :prompt, 'ai', :slot, CAST(:job AS UUID), clock_timestamp() - interval '1 millisecond')
                ON CONFLICT (job_id, role) WHERE job_id IS NOT NULL DO NOTHING
            """, dialog=dialog, prompt=prompt, slot=model_slot, job=str(job_id))
            await query(conn, "UPDATE messages SET dialog_id=:dialog WHERE job_id=CAST(:job AS UUID) AND role='user' AND dialog_id<>:dialog", dialog=dialog, job=str(job_id))
            await query(conn, """
                INSERT INTO messages(dialog_id, role, content, kind, model_slot, reasoning, job_id, created_at)
                VALUES (:dialog, 'assistant', :answer, 'ai', :slot, :reasoning, CAST(:job AS UUID), clock_timestamp())
                ON CONFLICT (job_id, role) WHERE job_id IS NOT NULL DO NOTHING
            """, dialog=dialog, answer=answer, slot=model_slot, job=str(job_id),
                reasoning=reasoning[:20000] if isinstance(reasoning, str) else None)

    # ------------------------------------------------------------------ price experiments: «the user saw this price»
    async def record_price_exposure(self, user_id, exp_id, model_key, arm):
        """Count one view of an experiment price (one row per experiment / user / model; never raises into the catalog)."""
        try:
            async with self.engine.begin() as conn:
                await query(conn, """
                    INSERT INTO price_exposures(exp_id, user_id, model_key, arm) VALUES (:e, :u, :m, :a)
                    ON CONFLICT (exp_id, user_id, model_key) DO UPDATE SET views=price_exposures.views+1, last_seen=now()
                """, e=str(exp_id)[:40], u=user_id, m=str(model_key)[:64], a=str(arm)[:8])
        except Exception:
            logging.getLogger(__name__).warning("price exposure was not recorded", exc_info=True)

    async def price_experiment_stats(self, exp_id):
        """Per arm: users who saw the price, users / jobs that started a generation, paid jobs and the coins / provider USD they brought."""
        async with self.engine.connect() as conn:
            seen = (await query(conn, "SELECT arm, COUNT(DISTINCT user_id) AS users, COALESCE(SUM(views),0) AS views FROM price_exposures WHERE exp_id=:e GROUP BY arm", e=exp_id)).mappings().all()
            jobs = (await query(conn, """
                SELECT params->'quote'->>'arm' AS arm, COUNT(DISTINCT user_id) AS users, COUNT(*) AS jobs,
                       COUNT(*) FILTER (WHERE status='succeeded' AND COALESCE(charged_credits,0) > 0) AS paid_jobs,
                       COUNT(DISTINCT user_id) FILTER (WHERE status='succeeded' AND COALESCE(charged_credits,0) > 0) AS buyers,
                       COALESCE(SUM(charged_credits) FILTER (WHERE status='succeeded'), 0) AS coins,
                       COALESCE(SUM(api_usd) FILTER (WHERE status='succeeded'), 0) AS api_usd
                FROM generation_jobs WHERE params->'quote'->>'exp' = :e GROUP BY 1""", e=exp_id)).mappings().all()
        arms = {}
        for r in seen:
            arms.setdefault(r["arm"], {})["seen_users"] = int(r["users"]); arms[r["arm"]]["views"] = int(r["views"])
        for r in jobs:
            arms.setdefault(r["arm"], {}).update(job_users=int(r["users"]), jobs=int(r["jobs"]), paid_jobs=int(r["paid_jobs"]),
                                                 buyers=int(r["buyers"]), coins=int(r["coins"]), api_usd=float(r["api_usd"]))
        return arms

    # ------------------------------------------------------------------ web chat: "Мои диалоги" over the shared dialogs/messages
    async def list_dialogs(self, user_id, limit=50):
        """-> (non-empty dialogs of THIS account, newest activity first; id of the current dialog or None)."""
        limit = max(1, min(int(limit), 100))
        async with self.engine.connect() as conn:
            secs = await self._retention_secs(conn, user_id)
            rows = (await query(conn, """
                SELECT d.id, d.created_at,
                       (SELECT m.content FROM messages m WHERE m.dialog_id=d.id AND m.role='user' ORDER BY m.id LIMIT 1) AS first_prompt,
                       (SELECT COUNT(*) FROM messages m WHERE m.dialog_id=d.id) AS total,
                       (SELECT MAX(m.created_at) FROM messages m WHERE m.dialog_id=d.id) AS last_at
                FROM dialogs d
                WHERE d.user_id=:uid AND d.hidden_at IS NULL AND EXISTS (SELECT 1 FROM messages m WHERE m.dialog_id=d.id)
                  AND COALESCE((SELECT MAX(m.created_at) FROM messages m WHERE m.dialog_id=d.id), d.created_at) > now() - make_interval(secs => :secs)
                ORDER BY last_at DESC, d.id DESC LIMIT :lim
            """, uid=user_id, lim=limit, secs=secs)).mappings().all()
            current = (await query(conn, "SELECT dialog_id FROM preferences WHERE user_id=:uid", uid=user_id)).scalar_one_or_none()
        return [dict(r) for r in rows], current

    async def dialog_messages(self, user_id, dialog_id, limit=200):
        """Chronological newest `limit` messages of a dialog owned by this account; None for a foreign/unknown dialog."""
        limit = max(1, min(int(limit), 500))
        async with self.engine.connect() as conn:
            if (await query(conn, "SELECT 1 FROM dialogs WHERE id=:d AND user_id=:uid AND hidden_at IS NULL", d=dialog_id, uid=user_id)).first() is None:
                return None
            rows = (await query(conn, """
                SELECT id, role, content, model_slot, created_at, reasoning FROM messages WHERE dialog_id=:d ORDER BY id DESC LIMIT :lim
            """, d=dialog_id, lim=limit)).mappings().all()
        return [dict(r) for r in reversed(rows)]

    async def activate_dialog(self, user_id, dialog_id) -> bool:
        """Make an owned dialog the current one (the next web/bot AI turn continues it). False for a foreign dialog."""
        async with self.engine.begin() as conn:
            await self._lock_preferences(conn, user_id)
            if (await query(conn, "SELECT 1 FROM dialogs WHERE id=:d AND user_id=:uid AND hidden_at IS NULL", d=dialog_id, uid=user_id)).first() is None:
                return False
            await query(conn, "UPDATE preferences SET dialog_id=:d WHERE user_id=:uid", d=dialog_id, uid=user_id)
            return True

    async def hide_dialog(self, user_id, dialog_id) -> bool:
        """Hide an owned dialog and detach it from the active preference atomically."""
        async with self.engine.begin() as conn:
            await self._lock_preferences(conn, user_id)
            changed = (await query(conn, """
                UPDATE dialogs SET hidden_at=now()
                WHERE id=:d AND user_id=:uid AND hidden_at IS NULL RETURNING id
            """, d=dialog_id, uid=user_id)).first()
            if changed is None:
                return False
            await query(conn, """
                UPDATE preferences SET dialog_id=NULL WHERE user_id=:uid AND dialog_id=:d
            """, uid=user_id, d=dialog_id)
            return True

    async def fresh_dialog(self, user_id):
        """Start an empty dialog; an already-empty current dialog is reused so repeated clicks do not pile up rows."""
        async with self.engine.begin() as conn:
            current = (await self._lock_preferences(conn, user_id))["dialog_id"]
            if current is not None and (await query(conn, "SELECT 1 FROM messages WHERE dialog_id=:d LIMIT 1", d=current)).first() is None:
                return current
            dialog = await self._insert_dialog(conn, user_id)
            await query(conn, "UPDATE preferences SET dialog_id=:dialog WHERE user_id=:uid", dialog=dialog, uid=user_id)
            return dialog

    async def recent_prompts(self, user_id):
        async with self.engine.connect() as conn:
            return (await query(conn, """
                SELECT m.content, m.created_at FROM messages m
                JOIN dialogs d ON d.id=m.dialog_id WHERE d.user_id=:uid AND m.role='user'
                ORDER BY m.id DESC LIMIT 10
            """, uid=user_id)).mappings().all()

    async def clear_history(self, user_id):
        async with self.engine.begin() as conn:
            await self._lock_preferences(conn, user_id)
            await query(conn, "UPDATE preferences SET dialog_id=NULL WHERE user_id=:uid", uid=user_id)
            await query(conn, "DELETE FROM dialogs WHERE user_id=:uid", uid=user_id)

    async def select_model(self, user_id, slot):
        from models_catalog import LEGACY_SLOTS, TEXT_BY_KEY
        slot = LEGACY_SLOTS.get(slot, slot)  # removed slots (claude = Sonnet 4.6) follow their successor
        if slot not in TEXT_BY_KEY:
            raise ValueError("Unknown model slot")
        async with self.engine.begin() as conn:
            row = await self._lock_preferences(conn, user_id)
            if row["model_slot"] == slot:
                return False
            dialog = await self._insert_dialog(conn, user_id)
            await query(conn, """
                UPDATE preferences SET model_slot=:slot, dialog_id=:dialog, ai_enabled=FALSE WHERE user_id=:uid
            """, slot=slot, dialog=dialog, uid=user_id)
            return True

    async def ai_context(self, user_id):
        async with self.engine.connect() as conn:
            rows = (await query(conn, """
                SELECT role, content FROM messages
                WHERE dialog_id=(SELECT dialog_id FROM preferences WHERE user_id=:uid) AND kind='ai'
                ORDER BY id DESC LIMIT 6
            """, uid=user_id)).mappings().all()
            return [{"role": row["role"], "content": row["content"][:3000]} for row in reversed(rows)]

    async def _purge_request_claims(self, conn):
        # Never purge an active durable job, even when the legacy claim TTL has passed.
        await query(conn, """
            DELETE FROM request_claims
            WHERE (miniapp_state IS NULL OR miniapp_state IN ('finished','uncertain','expired'))
              AND COALESCE(miniapp_updated_at, created_at) < now() - make_interval(hours => :h)
        """, h=CLAIM_RETENTION_HOURS)

    async def claim_request(self, user_id, request_id) -> bool:
        """True only for the first claim of this (user, request id); durable across restarts and Redis loss."""
        async with self.engine.begin() as conn:
            await self._purge_request_claims(conn)
            row = (await query(conn, """
                INSERT INTO request_claims(user_id, request_id) VALUES (:uid, :rid)
                ON CONFLICT DO NOTHING RETURNING 1
            """, uid=user_id, rid=request_id)).first()
            return row is not None

    async def enqueue_miniapp_request(self, user_id, request_id, payload):
        """Atomically persist a validated job and its replay guard, without reserving credits.

        Internal API: caller supplies a JSON-serializable, authenticated and validated payload.
        Returns (created/existing/conflict/busy/overload, state or None).
        """
        import hashlib
        import json
        if not isinstance(payload, dict):
            raise ValueError("Mini App payload must be an object")
        encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)
        if len(encoded) > 32 * 1024 * 1024:
            raise ValueError("Mini App payload exceeds durable intake limit")
        fingerprint = hashlib.sha256(encoded.encode("ascii")).hexdigest()
        async with self.engine.begin() as conn:
            # Serialize admission globally to enforce a hard bound on retained payloads.
            await query(conn, "SELECT pg_advisory_xact_lock(:namespace, 0)", namespace=AI_USER_LOCK_NS + 7)
            await self._purge_request_claims(conn)
            old_sql = """
                SELECT miniapp_state, miniapp_fingerprint FROM request_claims
                WHERE user_id = :uid AND request_id = :rid
            """
            existing = (await query(conn, old_sql, uid=user_id, rid=request_id)).mappings().first()
            if existing is not None:
                if existing["miniapp_fingerprint"] == fingerprint:
                    return "existing", existing["miniapp_state"]
                return "conflict", None
            active = (await query(conn, """
                SELECT count(*) AS total,
                       count(*) FILTER (WHERE user_id = :uid) AS owned
                FROM request_claims WHERE miniapp_state IN ('queued','running')
            """, uid=user_id)).mappings().one()
            if active["owned"]:
                return "busy", None
            if active["total"] >= 32:
                return "overload", None
            inserted = (await query(conn, """
                INSERT INTO request_claims
                    (user_id, request_id, miniapp_state, miniapp_payload, miniapp_fingerprint, miniapp_updated_at)
                VALUES (:uid, :rid, 'queued', CAST(:payload AS jsonb), :fingerprint, now())
                ON CONFLICT DO NOTHING RETURNING 1
            """, uid=user_id, rid=request_id, payload=encoded, fingerprint=fingerprint)).first()
            if inserted is not None:
                return "created", "queued"
            # A legacy claim may have raced this insert. Never overwrite it.
            existing = (await query(conn, old_sql, uid=user_id, rid=request_id)).mappings().first()
            if existing is not None and existing["miniapp_fingerprint"] == fingerprint:
                return "existing", existing["miniapp_state"]
            return "conflict", None

    async def start_miniapp_request(self, user_id, request_id):
        """Claim a queued payload exactly once; expired or started jobs cannot be replayed."""
        import json
        async with self.engine.begin() as conn:
            row = (await query(conn, """
                SELECT miniapp_payload, created_at <= now() - interval '15 minutes' AS expired
                FROM request_claims
                WHERE user_id = :uid AND request_id = :rid AND miniapp_state = 'queued'
                FOR UPDATE
            """, uid=user_id, rid=request_id)).mappings().first()
            if row is None:
                return None
            await query(conn, """
                UPDATE request_claims SET miniapp_state = :state,
                    miniapp_payload = NULL, miniapp_updated_at = now()
                WHERE user_id = :uid AND request_id = :rid
            """, uid=user_id, rid=request_id, state="expired" if row["expired"] else "running")
            if row["expired"]:
                return None
            payload = row["miniapp_payload"]
            return json.loads(payload) if isinstance(payload, str) else payload

    async def finish_miniapp_request(self, user_id, request_id, *, uncertain=False):
        """Record handler termination, not a financial or delivery success guarantee."""
        async with self.engine.begin() as conn:
            row = (await query(conn, """
                UPDATE request_claims SET miniapp_state = :state, miniapp_updated_at = now()
                WHERE user_id = :uid AND request_id = :rid AND miniapp_state = 'running'
                RETURNING 1
            """, uid=user_id, rid=request_id, state="uncertain" if uncertain else "finished")).first()
            return row is not None

    async def recover_miniapp_requests(self):
        """Single-worker startup only, after the old worker has stopped.

        Return fresh queued keys and newly interrupted/expired keys. Never retry
        a running job: its provider call, charge or delivery may have happened.
        """
        async with self.engine.begin() as conn:
            interrupted = (await query(conn, """
                UPDATE request_claims SET
                    miniapp_state = CASE WHEN miniapp_state = 'running' THEN 'uncertain' ELSE 'expired' END,
                    miniapp_payload = NULL, miniapp_updated_at = now()
                WHERE miniapp_state = 'running'
                   OR (miniapp_state = 'queued' AND created_at <= now() - interval '15 minutes')
                RETURNING user_id, request_id, miniapp_state
            """)).mappings().all()
            queued = (await query(conn, """
                SELECT user_id, request_id FROM request_claims
                WHERE miniapp_state = 'queued' ORDER BY created_at, user_id, request_id
            """)).mappings().all()
            return {"queued": [dict(row) for row in queued],
                    "interrupted": [dict(row) for row in interrupted]}

    async def ai_history(self, user_id, limit=200, model_slot=None):
        """Chronological AI turns of the current dialog (newest `limit`), with the id of the last one."""
        async with self.engine.connect() as conn:
            rows = (await query(conn, """
                SELECT id, role, content, created_at FROM messages
                WHERE dialog_id=(SELECT dialog_id FROM preferences WHERE user_id=:uid) AND kind='ai'
                  AND (CAST(:slot AS TEXT) IS NULL OR model_slot = CAST(:slot AS TEXT))
                ORDER BY id DESC LIMIT :lim
            """, uid=user_id, lim=limit, slot=model_slot)).mappings().all()
            return [dict(row) for row in reversed(rows)]

    async def reserve_ai_attempt(self, user_id, *, total_limit=40, personal_limit=10):
        async with self.engine.begin() as conn:
            # Per-user lock (two-key form never collides with the global one-key lock).
            await query(conn, "SELECT pg_advisory_xact_lock(CAST(:ns AS INTEGER), hashtext(CAST(:uid AS TEXT)))",
                        ns=AI_USER_LOCK_NS, uid=str(user_id))
            now = (await query(conn, "SELECT CAST(EXTRACT(EPOCH FROM clock_timestamp()) AS BIGINT)")).scalar_one()
            await query(conn, "DELETE FROM ai_attempts WHERE user_id=:uid AND at<=:cutoff",
                        uid=user_id, cutoff=now-86400)
            personal = (await query(conn, "SELECT COUNT(*) FROM ai_attempts WHERE user_id=:uid",
                                    uid=user_id)).scalar_one()
            if personal >= personal_limit:
                return None  # rejected without waiting on the global lock
            # Global cap needs one serialization point; held only for count+insert+commit.
            await query(conn, "SELECT pg_advisory_xact_lock(CAST(:key AS BIGINT))", key=AI_QUOTA_LOCK)
            total, minute = (await query(conn, """
                SELECT COUNT(*) FILTER (WHERE at>:day), COUNT(*) FILTER (WHERE at>:minute)
                FROM ai_attempts
            """, day=now-86400, minute=now-60)).one()
            if total >= total_limit or minute >= 15:
                return None
            return (await query(conn, """
                INSERT INTO ai_attempts(user_id, at) VALUES (:uid, :now) RETURNING id
            """, uid=user_id, now=now)).scalar_one()

    async def release_ai_attempt(self, attempt_id):
        """Refund a reserved attempt after an upstream failure (A-05)."""
        async with self.engine.begin() as conn:
            await query(conn, "DELETE FROM ai_attempts WHERE id=:id", id=attempt_id)

    async def release_image_trial(self, user_id):
        """Refund the image attempt after an upstream failure: newest reservation first."""
        async with self.engine.begin() as conn:
            retry = (await query(conn, "DELETE FROM image_retry WHERE id=1 AND user_id=:uid RETURNING id",
                                 uid=user_id)).scalar_one_or_none()
            if retry is None:
                await query(conn, "DELETE FROM image_trial WHERE id=1 AND user_id=:uid", uid=user_id)

    async def admin_credit(self, admin_id, user_id, amount):
        """Credit with a mandatory ledger entry naming the admin; False if user is unknown."""
        if not isinstance(amount, int) or isinstance(amount, bool) or amount <= 0:
            raise ValueError("amount must be a positive int")
        return await self.change_balance(user_id, amount, f"Начисление администратора (admin {admin_id})")

    async def admin_stats(self):
        """Aggregates for /stats: payments (Stars/credits), real API_USD, active bonus liability."""
        async with self.engine.connect() as conn:
            ledger = (await query(conn, """
                SELECT
                  COALESCE(SUM(stars) FILTER (WHERE charge_id IS NOT NULL), 0) AS stars_all,
                  COALESCE(SUM(amount) FILTER (WHERE charge_id IS NOT NULL), 0) AS sold_all,
                  COALESCE(SUM(stars) FILTER (WHERE charge_id IS NOT NULL AND created_at > now() - interval '24 hours'), 0) AS stars_24h,
                  COALESCE(SUM(amount) FILTER (WHERE charge_id IS NOT NULL AND created_at > now() - interval '24 hours'), 0) AS sold_24h,
                  COALESCE(SUM(api_usd), 0) AS api_usd_all,
                  COALESCE(SUM(api_usd) FILTER (WHERE created_at > now() - interval '24 hours'), 0) AS api_usd_24h,
                  COALESCE(SUM(api_usd) FILTER (WHERE api_usd_estimated), 0) AS api_usd_est_all,
                  COALESCE(SUM(api_usd) FILTER (WHERE api_usd_estimated AND created_at > now() - interval '24 hours'), 0) AS api_usd_est_24h
                FROM ledger
            """)).mappings().one()
            wallets = (await query(conn, """
                SELECT (SELECT COUNT(*) FROM users) AS users,
                       COALESCE(SUM(live), 0) AS bonus_credits,
                       COUNT(*) AS bonus_holders
                FROM (SELECT bonus_credits - CASE WHEN bonus_expires_at<=now() THEN bonus_expiring_credits ELSE 0 END AS live
                      FROM wallets) w WHERE live>0
            """)).mappings().one()
            return {**ledger, **wallets}

    async def image_trial_used(self, *, allow_retry=False):
        async with self.engine.connect() as conn:
            used, retried = (await query(conn, """
                SELECT EXISTS(SELECT 1 FROM image_trial), EXISTS(SELECT 1 FROM image_retry)
            """)).one()
            return used and (not allow_retry or retried)

    async def reserve_image_trial(self, user_id, *, allow_retry=False):
        async with self.engine.begin() as conn:
            now = (await query(conn, "SELECT CAST(EXTRACT(EPOCH FROM clock_timestamp()) AS BIGINT)")).scalar_one()
            first = (await query(conn, """
                INSERT INTO image_trial(id,user_id,at) VALUES (1,:uid,:now)
                ON CONFLICT (id) DO NOTHING RETURNING id
            """, uid=user_id, now=now)).scalar_one_or_none()
            if first is not None:
                return True
            if not allow_retry:
                return False
            return (await query(conn, """
                INSERT INTO image_retry(id,user_id,at) VALUES (1,:uid,:now)
                ON CONFLICT (id) DO NOTHING RETURNING id
            """, uid=user_id, now=now)).scalar_one_or_none() is not None

    # ------------------------------------------------------------------ Sprint 6: web accounts, sessions, OTP, history
    async def _new_web_account(self, conn, display_name, referrer_id=None):
        """Account without Telegram: id from web_account_seq (above the Telegram id range). Never gets the welcome bonus
        (welcome_bonus_at is pre-set), so signing in through more methods cannot multiply it. users+wallet+preferences are atomic."""
        uid = (await query(conn, "SELECT nextval('web_account_seq')")).scalar_one()
        # referrer_id (the author's code from gs_ref) is stored only for a brand-new account, only if that user exists and is not itself;
        # the referral reward is paid by the shared first-payment rule (REFERRAL_BONUS to both sides)
        await query(conn, """INSERT INTO users(user_id, display_name, welcome_bonus_at, referrer_id)
                             VALUES (:uid, :name, now(), (SELECT user_id FROM users WHERE user_id=:ref AND user_id<>:uid))""",
                    uid=uid, name=display_name[:80] if display_name else None, ref=referrer_id)
        await query(conn, "INSERT INTO wallets(user_id, balance) VALUES (:uid, 0)", uid=uid)
        await query(conn, "INSERT INTO preferences(user_id) VALUES (:uid)", uid=uid)
        return uid

    async def login_identity(self, provider, subject, display_name=None, referrer_id=None, *, marketing_browser=None):
        """Account id for a verified (provider, subject); creates account + identity atomically on first sight.
        Never merges by e-mail: a different provider means a different account until an explicit, two-sided link."""
        if provider not in ("email", "yandex", "google") or not subject:
            raise ValueError("Unsupported identity provider")
        async with self.engine.begin() as conn:
            found = (await query(conn, "SELECT user_id FROM auth_identities WHERE provider=:p AND provider_subject=:s",
                                 p=provider, s=subject)).scalar_one_or_none()
            if found is not None:
                if marketing_browser is not None:
                    from marketing.runtime import claim_web
                    await claim_web(conn, found, marketing_browser)
                return found
            await query(conn, "SELECT pg_advisory_xact_lock(CAST(:ns AS INTEGER), hashtext(:key))",
                        ns=AI_USER_LOCK_NS + 1, key=f"{provider}:{subject}")
            found = (await query(conn, "SELECT user_id FROM auth_identities WHERE provider=:p AND provider_subject=:s",
                                 p=provider, s=subject)).scalar_one_or_none()
            if found is not None:
                if marketing_browser is not None:
                    from marketing.runtime import claim_web
                    await claim_web(conn, found, marketing_browser)
                return found
            uid = await self._new_web_account(conn, display_name, referrer_id)
            await query(conn, "INSERT INTO auth_identities(user_id, provider, provider_subject) VALUES (:uid, :p, :s)",
                        uid=uid, p=provider, s=subject)
            if marketing_browser is not None:
                from marketing.runtime import claim_web
                await claim_web(conn, uid, marketing_browser, new=True)
            return uid

    async def login_google(self, subject, email=None, display_name=None, referrer_id=None, *, marketing_browser=None):
        """Google sign-in. Known Google id -> its account. Otherwise, with a *verified* Google e-mail (caller checks email_verified)
        that already belongs to an e-mail identity, the Google identity joins that account (merge by confirmed e-mail);
        else a new account is created. Never merges on an unverified address."""
        if not subject:
            raise ValueError("Unsupported identity provider")
        email = (email or "").strip().lower() or None
        async with self.engine.begin() as conn:
            await query(conn, "SELECT pg_advisory_xact_lock(CAST(:ns AS INTEGER), hashtext(:key))",
                        ns=AI_USER_LOCK_NS + 1, key=f"google:{subject}")
            found = (await query(conn, "SELECT user_id FROM auth_identities WHERE provider='google' AND provider_subject=:s", s=subject)).scalar_one_or_none()
            if found is not None:
                if marketing_browser is not None:
                    from marketing.runtime import claim_web
                    await claim_web(conn, found, marketing_browser)
                return found
            owner = None
            if email:
                owner = (await query(conn, "SELECT user_id FROM auth_identities WHERE provider='email' AND provider_subject=:e", e=email)).scalar_one_or_none()
            if owner is not None:
                has = (await query(conn, "SELECT COUNT(*) FROM auth_identities WHERE user_id=:u AND provider='google'", u=owner)).scalar_one()
                if not has:
                    await query(conn, "INSERT INTO auth_identities(user_id, provider, provider_subject) VALUES (:u, 'google', :s)", u=owner, s=subject)
                    if marketing_browser is not None:
                        from marketing.runtime import claim_web
                        await claim_web(conn, owner, marketing_browser)
                    return owner
            uid = await self._new_web_account(conn, display_name, referrer_id)
            await query(conn, "INSERT INTO auth_identities(user_id, provider, provider_subject) VALUES (:uid, 'google', :s)", uid=uid, s=subject)
            if marketing_browser is not None:
                from marketing.runtime import claim_web
                await claim_web(conn, uid, marketing_browser, new=True)
            return uid

    async def link_identity(self, user_id, provider, subject):
        """Attach a verified email/yandex identity to an existing account (shared wallet).
        'linked' | 'already' | 'taken' (belongs to another account) | 'has_provider' (account already has another one)."""
        if provider not in ("email", "yandex", "google") or not subject:
            raise ValueError("Unsupported identity provider")
        async with self.engine.begin() as conn:
            await query(conn, "SELECT pg_advisory_xact_lock(CAST(:ns AS INTEGER), hashtext(:key))",
                        ns=AI_USER_LOCK_NS + 1, key=f"{provider}:{subject}")
            owner = (await query(conn, "SELECT user_id FROM auth_identities WHERE provider=:p AND provider_subject=:s",
                                 p=provider, s=subject)).scalar_one_or_none()
            if owner == user_id:
                return "already"
            if owner is not None:
                return "taken"
            have = (await query(conn, "SELECT COUNT(*) FROM auth_identities WHERE user_id=:u AND provider=:p",
                                u=user_id, p=provider)).scalar_one()
            if have:
                return "has_provider"
            await query(conn, "INSERT INTO auth_identities(user_id, provider, provider_subject) VALUES (:u, :p, :s)",
                        u=user_id, p=provider, s=subject)
            return "linked"

    async def create_session(self, user_id, token_hash, ttl_seconds):
        async with self.engine.begin() as conn:
            await query(conn, "DELETE FROM web_sessions WHERE expires_at < now() - interval '1 day'")
            await query(conn, """
                INSERT INTO web_sessions(user_id, token_hash, expires_at) VALUES (:uid, :h, now() + make_interval(secs => :ttl))
            """, uid=user_id, h=token_hash, ttl=int(ttl_seconds))

    async def session_user(self, token_hash):
        """Account id of a live (not revoked, not expired) session, else None."""
        async with self.engine.connect() as conn:
            return (await query(conn, """
                SELECT user_id FROM web_sessions WHERE token_hash=:h AND revoked_at IS NULL AND expires_at > now()
            """, h=token_hash)).scalar_one_or_none()

    async def revoke_session(self, token_hash):
        async with self.engine.begin() as conn:
            await query(conn, "UPDATE web_sessions SET revoked_at=now() WHERE token_hash=:h AND revoked_at IS NULL", h=token_hash)

    async def revoke_user_sessions(self, user_id):
        async with self.engine.begin() as conn:
            await query(conn, "UPDATE web_sessions SET revoked_at=now() WHERE user_id=:uid AND revoked_at IS NULL", uid=user_id)

    async def issue_otp(self, subject_hash, code_hmac, ip_hash, *, ttl=600, cooldown=60, per_hour=5, per_ip_hour=20):
        """Store a fresh code. 'ok' | 'cooldown' | 'limited'. Rate limits per subject and per IP; an older code is invalidated."""
        async with self.engine.begin() as conn:
            await query(conn, "SELECT pg_advisory_xact_lock(CAST(:ns AS INTEGER), hashtext(:key))",
                        ns=AI_USER_LOCK_NS + 2, key=subject_hash)
            await query(conn, "DELETE FROM auth_challenges WHERE created_at < now() - interval '1 day'")
            recent, hourly = (await query(conn, """
                SELECT COUNT(*) FILTER (WHERE created_at > now() - make_interval(secs => :cd)),
                       COUNT(*) FILTER (WHERE created_at > now() - interval '1 hour')
                FROM auth_challenges WHERE kind='email_otp' AND subject_hash=:s
            """, cd=cooldown, s=subject_hash)).one()
            if recent:
                return "cooldown"
            by_ip = (await query(conn, """
                SELECT COUNT(*) FROM auth_challenges WHERE ip_hash=:ip AND created_at > now() - interval '1 hour'
            """, ip=ip_hash)).scalar_one() if ip_hash else 0
            if hourly >= per_hour or by_ip >= per_ip_hour:
                return "limited"
            await query(conn, "UPDATE auth_challenges SET consumed_at=now() WHERE kind='email_otp' AND subject_hash=:s AND consumed_at IS NULL",
                        s=subject_hash)
            await query(conn, """
                INSERT INTO auth_challenges(kind, subject_hash, code_hmac, ip_hash, expires_at)
                VALUES ('email_otp', :s, :c, :ip, now() + make_interval(secs => :ttl))
            """, s=subject_hash, c=code_hmac, ip=ip_hash, ttl=ttl)
            return "ok"

    async def consume_otp(self, subject_hash, code_hmac, *, max_attempts=5):
        """True only for the right, unexpired code, once. Wrong guesses count; after max_attempts the code is dead."""
        import hmac as _hmac
        async with self.engine.begin() as conn:
            row = (await query(conn, """
                SELECT id, code_hmac, attempts FROM auth_challenges
                WHERE kind='email_otp' AND subject_hash=:s AND consumed_at IS NULL AND expires_at > now()
                ORDER BY id DESC LIMIT 1 FOR UPDATE
            """, s=subject_hash)).mappings().one_or_none()
            if row is None or row["attempts"] >= max_attempts:
                return False
            if _hmac.compare_digest(row["code_hmac"], code_hmac):
                await query(conn, "UPDATE auth_challenges SET consumed_at=now(), attempts=attempts+1 WHERE id=:id", id=row["id"])
                return True
            await query(conn, "UPDATE auth_challenges SET attempts=attempts+1 WHERE id=:id", id=row["id"])
            return False

    async def link_telegram(self, user_id, telegram_id):
        """Attach a bot-verified Telegram id to a web-only account. 'linked' | 'already' | 'conflict'.
        'conflict' = that Telegram already owns another account/wallet: nothing is overwritten and nothing is merged
        automatically (manual procedure in deploy/web-platform.md)."""
        async with self.engine.begin() as conn:
            await query(conn, "SELECT pg_advisory_xact_lock(CAST(:ns AS INTEGER), hashtext(:key))",
                        ns=AI_USER_LOCK_NS + 3, key=str(telegram_id))
            owner = (await query(conn, "SELECT user_id FROM auth_identities WHERE provider='telegram' AND provider_subject=:s",
                                 s=str(telegram_id))).scalar_one_or_none()
            if owner == user_id:
                return "already"
            mine = (await query(conn, "SELECT telegram_id FROM users WHERE user_id=:uid FOR UPDATE", uid=user_id)).scalar_one_or_none()
            if owner is not None or mine is not None:
                return "conflict"
            await query(conn, "UPDATE users SET telegram_id=:t WHERE user_id=:uid", t=telegram_id, uid=user_id)
            await query(conn, "INSERT INTO auth_identities(user_id, provider, provider_subject) VALUES (:uid, 'telegram', :s)",
                        uid=user_id, s=str(telegram_id))
            return "linked"

    async def account_telegram_id(self, user_id):
        async with self.engine.connect() as conn:
            return (await query(conn, "SELECT telegram_id FROM users WHERE user_id=:uid", uid=user_id)).scalar_one_or_none()

    # ------------------------------------------------------------------ history retention (soft-hide only: the app role has no DELETE)
    async def _retention_secs(self, conn, user_id):
        value = (await query(conn, "SELECT history_retention FROM users WHERE user_id=:uid", uid=user_id)).scalar_one_or_none()
        return retention_seconds(value)

    async def history_retention(self, user_id):
        async with self.engine.connect() as conn:
            value = (await query(conn, "SELECT history_retention FROM users WHERE user_id=:uid", uid=user_id)).scalar_one_or_none()
        return value if value in HISTORY_RETENTION_SECONDS else DEFAULT_RETENTION

    async def set_history_retention(self, user_id, value) -> bool:
        if value not in HISTORY_RETENTION_SECONDS:
            return False
        async with self.engine.begin() as conn:
            await query(conn, "UPDATE users SET history_retention=:v WHERE user_id=:uid", v=value, uid=user_id)
        return True

    async def hide_history(self, user_id):
        """Manual clear: hide finished generations and dialogs of THIS account. Ledger/wallet/jobs rows stay for the billing audit."""
        async with self.engine.begin() as conn:
            jobs = await query(conn, "UPDATE generation_jobs SET hidden_at=now() WHERE user_id=:uid AND hidden_at IS NULL "
                                     "AND status NOT IN ('queued','running','reconciliation')", uid=user_id)
            dialogs = await query(conn, "UPDATE dialogs SET hidden_at=now() WHERE user_id=:uid AND hidden_at IS NULL", uid=user_id)
            await query(conn, "UPDATE preferences SET dialog_id=NULL WHERE user_id=:uid", uid=user_id)
        return jobs.rowcount, dialogs.rowcount

    async def hide_expired_history(self):
        """Periodic TTL sweep: hide everything older than min(user period, 90 days) EXCEPT works published in Trends (approved stay visible). Returns (jobs, dialogs) hidden."""
        age = ("make_interval(secs => LEAST(CASE u.history_retention WHEN '1h' THEN 3600 WHEN '24h' THEN 86400 "
               f"WHEN '7d' THEN 604800 WHEN '30d' THEN 2592000 ELSE {MAX_RETENTION_SECONDS} END, {MAX_RETENTION_SECONDS}))")
        async with self.engine.begin() as conn:
            jobs = await query(conn, f"UPDATE generation_jobs j SET hidden_at=now() FROM users u WHERE u.user_id=j.user_id "
                                     f"AND j.hidden_at IS NULL AND j.status NOT IN ('queued','running','reconciliation') AND j.trend_status <> 'approved' "
                                     f"AND j.created_at < now() - {age}")
            dialogs = await query(conn, f"UPDATE dialogs d SET hidden_at=now() FROM users u WHERE u.user_id=d.user_id AND d.hidden_at IS NULL "
                                        f"AND COALESCE((SELECT MAX(m.created_at) FROM messages m WHERE m.dialog_id=d.id), d.created_at) < now() - {age}")
        return jobs.rowcount, dialogs.rowcount

    async def approved_trend_keys(self):
        """Storage keys (results, covers, the small «До» copy) of every work published in Trends: the file sweep must never delete them."""
        async with self.engine.connect() as conn:
            rows = (await query(conn, "SELECT result FROM generation_jobs WHERE trend_status='approved' AND result IS NOT NULL")).all()
        keys = set()
        for (result,) in rows:
            if not isinstance(result, dict):
                continue
            for entry in [*(result.get("files") or []), result.get("before"), result.get("ref_video")]:
                if isinstance(entry, dict) and entry.get("key"):
                    keys.add(str(entry["key"]).replace("\\", "/"))
        async with self.engine.connect() as conn:   # the explicitly chosen «Референс стиля» of a published trend is permanent too (never the other input photos)
            for (key,) in (await query(conn, "SELECT style_ref_key FROM generation_jobs WHERE trend_status='approved' AND style_ref_key IS NOT NULL")).all():
                keys.add(str(key).replace("\\", "/"))
        return keys

    PROMPT_CATEGORIES = ("chat", "image", "video", "photo_editor")
    MAX_SAVED_PROMPTS = 200

    async def load_price_cache(self):
        """{mode: {model, prompt_usd, completion_usd, credits, synced_at}} from the daily OpenRouter sync."""
        async with self.engine.connect() as conn:
            rows = (await query(conn, "SELECT mode, model_id, prompt_usd, completion_usd, credits, synced_at FROM openrouter_price_cache")).mappings().all()
        return {r["mode"]: {"model": r["model_id"], "prompt_usd": r["prompt_usd"], "completion_usd": r["completion_usd"],
                            "credits": r["credits"], "synced_at": r["synced_at"]} for r in rows}

    async def save_price_cache(self, rows):
        """Upsert validated rows [(mode, model, prompt_usd, completion_usd, credits)] in one transaction."""
        async with self.engine.begin() as conn:
            for mode, model, prompt_usd, completion_usd, credits in rows:
                await query(conn, """
                    INSERT INTO openrouter_price_cache(mode, model_id, prompt_usd, completion_usd, credits, synced_at)
                    VALUES (:m, :model, :p, :c, :cr, now())
                    ON CONFLICT (mode) DO UPDATE SET model_id=:model, prompt_usd=:p, completion_usd=:c, credits=:cr, synced_at=now()
                """, m=mode, model=model, p=prompt_usd, c=completion_usd, cr=credits)

    async def list_saved_prompts(self, user_id, category=None):
        async with self.engine.connect() as conn:
            rows = (await query(conn, "SELECT id, title, category, prompt_text, created_at FROM saved_prompts "
                                      "WHERE user_id=:uid AND deleted_at IS NULL AND (CAST(:cat AS text) IS NULL OR category=:cat) "
                                      "ORDER BY created_at DESC, id DESC LIMIT 200", uid=user_id, cat=category)).mappings().all()
        return [{**r, "created_at": r["created_at"].isoformat()} for r in rows]

    async def create_saved_prompt(self, user_id, title, category, prompt_text):
        """Returns the new id, or None when the per-user limit of active prompts is reached."""
        async with self.engine.begin() as conn:
            await query(conn, "SELECT pg_advisory_xact_lock(:ns, hashtext(:k))", ns=AI_USER_LOCK_NS, k=f"prompts:{user_id}")
            count = (await query(conn, "SELECT count(*) FROM saved_prompts WHERE user_id=:uid AND deleted_at IS NULL", uid=user_id)).scalar_one()
            if count >= self.MAX_SAVED_PROMPTS:
                return None
            return (await query(conn, "INSERT INTO saved_prompts(user_id, title, category, prompt_text) VALUES (:uid, :t, :c, :p) RETURNING id",
                                uid=user_id, t=title, c=category, p=prompt_text)).scalar_one()

    async def archive_saved_prompt(self, user_id, prompt_id):
        """Soft delete: the app role has no DELETE right."""
        async with self.engine.begin() as conn:
            res = await query(conn, "UPDATE saved_prompts SET deleted_at=now() WHERE id=:id AND user_id=:uid AND deleted_at IS NULL",
                              id=prompt_id, uid=user_id)
        return res.rowcount > 0

    async def account_profile(self, user_id):
        async with self.engine.connect() as conn:
            user = (await query(conn, "SELECT display_name, username, telegram_id, history_retention, (created_at > now() - interval '15 minutes') AS fresh_signup FROM users WHERE user_id=:uid", uid=user_id)).mappings().one_or_none()
            if user is None:
                return None
            ids = (await query(conn, "SELECT provider FROM auth_identities WHERE user_id=:uid ORDER BY provider", uid=user_id)).scalars().all()
            email = (await query(conn, "SELECT provider_subject FROM auth_identities WHERE user_id=:uid AND provider='email' LIMIT 1", uid=user_id)).scalar_one_or_none()
        balances = await self.balances(user_id) or {"paid_credits": 0, "bonus_credits": 0, "balance": 0}
        extra = await self.wallet_overview(user_id)
        return {**extra, "name": user["display_name"] or user["username"], "telegram_linked": user["telegram_id"] is not None, "fresh_signup": bool(user["fresh_signup"]),
                "providers": list(ids), "email": email, "receipt_email": await self.last_receipt_email(user_id), "history_retention": user["history_retention"], "paid": balances["paid_credits"], "bonus": balances["bonus_credits"],
                "paid_credits": balances["paid_credits"], "bonus_credits": balances["bonus_credits"], "balance": balances["balance"]}

    HISTORY_COLUMNS = "id, action, model_slot, actual_model, prompt, status, charged_credits, refunded, result, error, created_at, trend_status, progress"

    HISTORY_KINDS = ("text", "image", "video", "edit", "music", "voice")

    @staticmethod
    def _search_clause(q, params):
        """Escaped, length-capped substring filter over the prompt text (never concatenated into SQL)."""
        q = " ".join(str(q or "").split())[:100]
        if not q:
            return ""
        params["q"] = "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        return " AND prompt ILIKE :q ESCAPE '\\'"

    async def list_generation_queue(self, user_id):
        """Active shared jobs first, then recent visible outcomes; never read other accounts."""
        async with self.engine.connect() as conn:
            secs = min(await self._retention_secs(conn, user_id), 86400)
            rows = (await query(conn, """
                SELECT id, model_slot, status, refunded, error, created_at
                FROM generation_jobs
                WHERE user_id=:uid AND hidden_at IS NULL
                  AND (status IN ('queued','running','reconciliation')
                       OR (status IN ('succeeded','failed')
                           AND created_at > now() - make_interval(secs => :secs)))
                ORDER BY CASE WHEN status IN ('queued','running','reconciliation') THEN 0 ELSE 1 END,
                         created_at DESC, id DESC
                LIMIT 32
            """, uid=user_id, secs=secs)).mappings().all()
        return [dict(row) for row in rows]

    async def list_generations(self, user_id, limit=20, cursor=None, kind=None, q=None, oldest=False):
        """Newest first, only this account. cursor = (created_at ISO, id) of the last row of the previous page.
        kind (text | image | video | edit | music | voice) narrows the section; an unknown kind is rejected by the caller."""
        limit = max(1, min(int(limit), 50))
        where, params = "user_id=:uid AND hidden_at IS NULL AND NOT (status = 'failed' AND COALESCE(refunded, false)) AND created_at > now() - make_interval(secs => :secs)", {"uid": user_id, "lim": limit + 1}
        # a refunded failure is not clutter-worthy work; an UNrefunded one stays visible so the user can report it
        if kind:
            if kind not in self.HISTORY_KINDS and kind not in ("photo", "visual", "audio"):
                raise ValueError("unknown history kind")
            if kind == "visual":  # the library «Все»: only pictures, photo edits and videos (music and voice live in «Музыка и голос»)
                import models_catalog as mc
                where += " AND (action IN ('photo_edit','reel_draft','reel_render','reel_scene','reel_stitch') OR (action = 'generate' AND model_slot = ANY(CAST(:slots AS TEXT[]))))"
                params["slots"] = [k for k, spec in mc.ALL.items() if spec.kind in ("image", "video")]
            elif kind == "audio":  # «Музыка и голос»: tracks and voiceovers
                import models_catalog as mc
                where += " AND action = 'generate' AND model_slot = ANY(CAST(:slots AS TEXT[]))"
                params["slots"] = [k for k, spec in mc.ALL.items() if spec.kind in ("music", "voice")]
            elif kind == "photo":  # generated photos and photo edits
                import models_catalog as mc
                where += " AND (action = 'photo_edit' OR (action = 'generate' AND model_slot = ANY(CAST(:slots AS TEXT[]))))"
                params["slots"] = [k for k, spec in mc.ALL.items() if spec.kind == "image"]
            elif kind == "text":
                where += " AND action = 'text_request'"
            elif kind == "edit":
                where += " AND action = 'photo_edit'"
            else:
                import models_catalog as mc
                reels = "action IN ('reel_draft','reel_render','reel_scene','reel_stitch') OR " if kind == "video" else ""   # reels are videos in the library
                where += f" AND ({reels}(action = 'generate' AND model_slot = ANY(CAST(:slots AS TEXT[]))))"
                params["slots"] = [k for k, spec in mc.ALL.items() if spec.kind == kind]
        where += self._search_clause(q, params)
        if cursor:
            where += f" AND (created_at, id) {'>' if oldest else '<'} (CAST(:c AS TIMESTAMPTZ), CAST(:i AS UUID))"
            params.update(c=cursor[0], i=cursor[1])
        direction = "ASC" if oldest else "DESC"
        async with self.engine.connect() as conn:
            params["secs"] = await self._retention_secs(conn, user_id)
            rows = (await query(conn, f"SELECT {self.HISTORY_COLUMNS} FROM generation_jobs WHERE {where} "
                                      f"ORDER BY created_at {direction}, id {direction} LIMIT :lim", **params)).mappings().all()
        return [dict(r) for r in rows[:limit]], len(rows) > limit

    async def list_trash(self, user_id, limit=20, cursor=None, q=None):
        """Works hidden by the user (or by clearing history) in the last 30 days; the rows are never deleted."""
        limit = max(1, min(int(limit), 50))
        params = {"uid": user_id, "lim": limit + 1, "secs": MAX_RETENTION_SECONDS}
        where = "user_id=:uid AND hidden_at IS NOT NULL AND status NOT IN ('queued','running','reconciliation') " \
                "AND created_at > now() - make_interval(secs => :secs)"
        where += self._search_clause(q, params)
        if cursor:
            where += " AND (created_at, id) < (CAST(:c AS TIMESTAMPTZ), CAST(:i AS UUID))"
            params.update(c=cursor[0], i=cursor[1])
        async with self.engine.connect() as conn:
            rows = (await query(conn, f"SELECT {self.HISTORY_COLUMNS} FROM generation_jobs WHERE {where} "
                                      "ORDER BY created_at DESC, id DESC LIMIT :lim", **params)).mappings().all()
        return [dict(r) for r in rows[:limit]], len(rows) > limit

    async def set_generation_hidden(self, user_id, generation_id, hidden):
        """Move a finished work of THIS account to the trash / restore it (soft hide via UPDATE only).
        Returns 'ok' | 'missing' | 'expired' (restoring something older than the user's retention would be hidden again at once)."""
        import uuid
        try:
            uuid.UUID(str(generation_id))
        except ValueError:
            return "missing"
        async with self.engine.begin() as conn:
            secs = await self._retention_secs(conn, user_id)
            row = (await query(conn, "SELECT hidden_at IS NOT NULL AS hid, created_at > now() - make_interval(secs => :secs) AS fresh "
                                     "FROM generation_jobs WHERE user_id=:uid AND id=CAST(:id AS UUID) "
                                     "AND status NOT IN ('queued','running','reconciliation') FOR UPDATE",
                               uid=user_id, id=str(generation_id), secs=secs)).mappings().one_or_none()
            if row is None:
                return "missing"
            if hidden:
                await query(conn, "UPDATE generation_jobs SET hidden_at=COALESCE(hidden_at, now()) WHERE user_id=:uid AND id=CAST(:id AS UUID)",
                            uid=user_id, id=str(generation_id))
                return "ok"
            if not row["fresh"]:
                return "expired"
            await query(conn, "UPDATE generation_jobs SET hidden_at=NULL WHERE user_id=:uid AND id=CAST(:id AS UUID)",
                        uid=user_id, id=str(generation_id))
        return "ok"

    async def get_generation(self, user_id, generation_id, *, trash=False):
        """One job of THIS account (a foreign or malformed id is simply None -> 404).
        trash=True reads a work from the owner's trash (same 30-day window as list_trash) instead of the library."""
        import uuid
        try:
            uuid.UUID(str(generation_id))
        except ValueError:
            return None
        async with self.engine.connect() as conn:
            secs = MAX_RETENTION_SECONDS if trash else await self._retention_secs(conn, user_id)
            row = (await query(conn, f"SELECT {self.HISTORY_COLUMNS} FROM generation_jobs WHERE user_id=:uid AND id=CAST(:id AS UUID) "
                                     f"AND {'hidden_at IS NOT NULL' if trash else 'hidden_at IS NULL'} AND created_at > now() - make_interval(secs => :secs)",
                               uid=user_id, id=str(generation_id), secs=secs)).mappings().one_or_none()
        return dict(row) if row else None

    # ------------------------------------------------------------------ trends showcase + private share links
    MEDIA_ACTIONS_SQL = ("status = 'succeeded' AND action IN ('generate','photo_edit') "
                         "AND jsonb_array_length(COALESCE(result->'files', CAST('[]' AS JSONB))) > 0")
    # Private share links also cover the finished reel video; trends/publication keep MEDIA_ACTIONS_SQL (no reels there).
    SHARE_ACTIONS_SQL = MEDIA_ACTIONS_SQL.replace("('generate','photo_edit')", "('generate','photo_edit','reel_render','reel_stitch')")
    SHARE_COLUMNS = "id, action, model_slot, prompt, result, created_at, shared_by_ref_code, style_ref_key, style_ref_mime"

    async def account_email(self, user_id):
        async with self.engine.connect() as conn:
            return (await query(conn, "SELECT provider_subject FROM auth_identities WHERE user_id=:u AND provider='email' LIMIT 1",
                                u=user_id)).scalar_one_or_none()

    @staticmethod
    def input_refs(result):
        refs = result.get("input_refs") if isinstance(result, dict) else None
        return [r for r in refs if isinstance(r, dict) and r.get("key")] if isinstance(refs, list) else []

    async def set_trend_status(self, user_id, generation_id, status, pending_limit=None, style_ref=None):
        """Own finished media work -> 'pending' | 'approved'. -> (state, row): 'ok' | 'missing' | 'already' (pending/approved) | 'rejected' | 'limit'
        | 'style_ref' (2+ input photos and no explicit choice: `style_ref` is an input index or 'none'; nothing is ever picked automatically)."""
        import uuid
        if status not in ("pending", "approved"):
            raise ValueError("status")
        try:
            uuid.UUID(str(generation_id))
        except ValueError:
            return "missing", None
        async with self.engine.begin() as conn:
            row = (await query(conn, f"SELECT {self.HISTORY_COLUMNS} FROM generation_jobs WHERE user_id=:u AND id=CAST(:i AS UUID) "
                                     f"AND hidden_at IS NULL AND {self.MEDIA_ACTIONS_SQL} FOR UPDATE", u=user_id, i=str(generation_id))).mappings().one_or_none()
            if row is None:
                return "missing", None
            row = dict(row)
            if row["trend_status"] == "rejected":
                return "rejected", row
            if row["trend_status"] == "approved" or (row["trend_status"] == "pending" and status == "pending"):
                return "already", row
            refs = self.input_refs(row.get("result"))
            chosen = None
            if len(refs) >= 2:
                if style_ref == "none":
                    chosen = None
                elif isinstance(style_ref, int) and not isinstance(style_ref, bool) and 0 <= style_ref < len(refs):
                    chosen = refs[style_ref]
                else:
                    return "style_ref", row
            if status == "pending" and pending_limit:
                n = (await query(conn, "SELECT COUNT(*) FROM generation_jobs WHERE user_id=:u AND trend_status='pending'", u=user_id)).scalar_one()
                if n >= pending_limit:
                    return "limit", row
            await query(conn, "UPDATE generation_jobs SET trend_status=:s, style_ref_key=:k, style_ref_mime=:m WHERE id=CAST(:i AS UUID)", s=status, i=str(generation_id),
                        k=(chosen or {}).get("key"), m=(chosen or {}).get("mime"))
            row["trend_status"] = status
            return "ok", row

    async def set_style_ref(self, generation_id, style_ref):
        """Admin: confirm / switch / clear the public «Референс стиля» of a pending or approved trend. -> 'ok' | 'missing' | 'invalid'."""
        import uuid
        try:
            uuid.UUID(str(generation_id))
        except ValueError:
            return "missing"
        async with self.engine.begin() as conn:
            row = (await query(conn, "SELECT result, trend_status FROM generation_jobs WHERE id=CAST(:i AS UUID) FOR UPDATE", i=str(generation_id))).one_or_none()
            if row is None or row[1] not in ("pending", "approved"):
                return "missing"
            refs = self.input_refs(row[0])
            if style_ref == "none":
                chosen = None
            elif isinstance(style_ref, int) and not isinstance(style_ref, bool) and 0 <= style_ref < len(refs):
                chosen = refs[style_ref]
            else:
                return "invalid"
            await query(conn, "UPDATE generation_jobs SET style_ref_key=:k, style_ref_mime=:m WHERE id=CAST(:i AS UUID)", k=(chosen or {}).get("key"), m=(chosen or {}).get("mime"), i=str(generation_id))
            return "ok"

    # ------------------------------------------------------------------ «Роли» чата: свои системные пресеты (владелец проверяется в каждом запросе)
    async def list_chat_roles(self, user_id):
        async with self.engine.connect() as conn:
            rows = (await query(conn, "SELECT id, icon, name, description, prompt FROM chat_roles WHERE user_id=:u ORDER BY id", u=user_id)).mappings().all()
        return [{"id": f"c:{r['id']}", "icon": r["icon"], "name": r["name"], "desc": r["description"], "prompt": r["prompt"]} for r in rows]

    async def get_chat_role(self, user_id, role_id):
        if not isinstance(role_id, str) or not role_id.startswith("c:") or not role_id[2:].isdigit():
            return None
        async with self.engine.connect() as conn:
            r = (await query(conn, "SELECT id, icon, name, description, prompt FROM chat_roles WHERE id=:i AND user_id=:u", i=int(role_id[2:]), u=user_id)).mappings().one_or_none()
        return {"id": f"c:{r['id']}", "icon": r["icon"], "name": r["name"], "desc": r["description"], "prompt": r["prompt"]} if r else None

    async def save_chat_role(self, user_id, role_id, name, icon, desc, prompt, limit):
        """Create (role_id None) or edit an own role. -> role dict | 'limit' | None (foreign / missing)."""
        async with self.engine.begin() as conn:
            if role_id is None:
                await query(conn, "SELECT user_id FROM users WHERE user_id=:u FOR UPDATE", u=user_id)
                if (await query(conn, "SELECT COUNT(*) FROM chat_roles WHERE user_id=:u", u=user_id)).scalar_one() >= limit:
                    return "limit"
                new = (await query(conn, "INSERT INTO chat_roles(user_id,name,icon,description,prompt) VALUES (:u,:n,:i,:d,:p) RETURNING id",
                                   u=user_id, n=name, i=icon, d=desc, p=prompt)).scalar_one()
            else:
                new = (await query(conn, "UPDATE chat_roles SET name=:n, icon=:i, description=:d, prompt=:p, updated_at=now() WHERE id=:r AND user_id=:u RETURNING id",
                                   r=int(role_id[2:]), u=user_id, n=name, i=icon, d=desc, p=prompt)).scalar_one_or_none()
                if new is None:
                    return None
        return {"id": f"c:{new}", "icon": icon, "name": name, "desc": desc, "prompt": prompt}

    async def delete_chat_role(self, user_id, role_id):
        if not isinstance(role_id, str) or not role_id.startswith("c:") or not role_id[2:].isdigit():
            return False
        async with self.engine.begin() as conn:
            return (await query(conn, "DELETE FROM chat_roles WHERE id=:i AND user_id=:u RETURNING id", i=int(role_id[2:]), u=user_id)).scalar_one_or_none() is not None

    async def moderate_trend(self, generation_id, approve):
        """Admin decision on a pending work. -> 'ok' | 'missing' | 'done' (already decided)."""
        import uuid
        try:
            uuid.UUID(str(generation_id))
        except ValueError:
            return "missing"
        async with self.engine.begin() as conn:
            row = (await query(conn, "SELECT trend_status, user_id FROM generation_jobs WHERE id=CAST(:i AS UUID) FOR UPDATE", i=str(generation_id))).one_or_none()
            status = row[0] if row else None
            if status is None or status == "none":
                return "missing"
            if status != "pending":
                return "done"
            await query(conn, "UPDATE generation_jobs SET trend_status=:s WHERE id=CAST(:i AS UUID)", s="approved" if approve else "rejected", i=str(generation_id))
            await self._notify(conn, row[1], "trend_approved" if approve else "trend_rejected",
                               "Работа опубликована в Идеях" if approve else "Публикация в Идеях отклонена",
                               "Её увидят все посетители сайта." if approve else "Работа не прошла модерацию Идей.", "#library", ref=f"trend:{generation_id}")
            return "ok"

    async def list_trends(self, limit=24):
        limit = max(1, min(int(limit), 50))
        async with self.engine.connect() as conn:
            rows = (await query(conn, f"SELECT {self.SHARE_COLUMNS} FROM generation_jobs WHERE trend_status='approved' AND hidden_at IS NULL "
                                      f"AND {self.MEDIA_ACTIONS_SQL} ORDER BY created_at DESC, id DESC LIMIT :lim", lim=limit)).mappings().all()
        return [dict(r) for r in rows]

    async def get_trend(self, generation_id):
        import uuid
        try:
            uuid.UUID(str(generation_id))
        except ValueError:
            return None
        async with self.engine.connect() as conn:
            row = (await query(conn, f"SELECT {self.SHARE_COLUMNS} FROM generation_jobs WHERE id=CAST(:i AS UUID) AND trend_status='approved' "
                                     f"AND hidden_at IS NULL AND {self.MEDIA_ACTIONS_SQL}", i=str(generation_id))).mappings().one_or_none()
        return dict(row) if row else None

    # ------------------------------------------------------------------ admin-managed trend cards (hero «летающие карточки» + «Идеи» catalog)
    SITE_TREND_COLUMNS = ("id, placement, kind, title, badge, category, description, prompt, model, official, media_key, media_mime, "
                          "before_key, before_mime, sort_order, enabled, created_by, created_at, updated_at, in_trends, in_hero, ref_id, "
                          "source_hash, media_sha, manual_edit, demo_prompt, reference_count, disabled_reason, uses, likes_count, drive_key, drive_mime, audio_key, audio_mime")
    SITE_TREND_INSERT = ("placement", "kind", "title", "badge", "category", "description", "prompt", "model", "official", "media_key", "media_mime",
                         "before_key", "before_mime", "sort_order", "enabled", "in_trends", "in_hero", "ref_id", "source_hash", "media_sha",
                         "manual_edit", "demo_prompt", "reference_count", "disabled_reason", "drive_key", "drive_mime", "audio_key", "audio_mime")
    SITE_TREND_FIELDS = ("kind", "title", "badge", "category", "description", "prompt", "model", "official", "media_key", "media_mime",
                         "before_key", "before_mime", "sort_order", "enabled", "in_trends", "in_hero", "ref_id", "source_hash", "media_sha",
                         "manual_edit", "demo_prompt", "reference_count", "disabled_reason", "drive_key", "drive_mime", "audio_key", "audio_mime")
    SITE_TREND_DEFAULTS = {"in_trends": True, "in_hero": False, "ref_id": None, "source_hash": None, "media_sha": None, "manual_edit": False,
                           "demo_prompt": "", "reference_count": 0, "disabled_reason": "", "drive_key": None, "drive_mime": None, "audio_key": None, "audio_mime": None}

    async def list_site_trends(self, placement=None, enabled_only=False):
        """placement: 'trend' -> cards switched on for the Trends showcase, 'hero' -> cards in the Hero rotation, None -> the whole catalog."""
        where = ["TRUE"]
        if placement == "hero":
            where.append("in_hero")
        elif placement == "trend":
            where.append("in_trends")
        if enabled_only:
            where.append("enabled")
        async with self.engine.connect() as conn:
            rows = (await query(conn, f"SELECT {self.SITE_TREND_COLUMNS} FROM site_trends WHERE {' AND '.join(where)} "
                                      "ORDER BY sort_order, id LIMIT 500")).mappings().all()
        return [dict(r) for r in rows]

    async def get_site_trend(self, trend_id):
        async with self.engine.connect() as conn:
            row = (await query(conn, f"SELECT {self.SITE_TREND_COLUMNS} FROM site_trends WHERE id=:i", i=int(trend_id))).mappings().one_or_none()
        return dict(row) if row else None

    async def _insert_site_trend(self, conn, admin_id, data):
        data = {**self.SITE_TREND_DEFAULTS, **data}
        cols = self.SITE_TREND_INSERT
        row = (await query(conn, f"INSERT INTO site_trends ({', '.join(cols)}, created_by) VALUES ({', '.join(':' + c for c in cols)}, :by) "
                                 f"RETURNING {self.SITE_TREND_COLUMNS}", by=admin_id, **{c: data[c] for c in cols})).mappings().one()
        await self.audit(admin_id, "site_trend_create", str(row["id"]), {"kind": data["kind"], "ref": data["ref_id"]})
        return dict(row)

    async def create_site_trend(self, admin_id, data):
        async with self.engine.begin() as conn:
            return await self._insert_site_trend(conn, admin_id, data)

    async def _update_site_trend(self, conn, admin_id, trend_id, data):
        fields = {k: v for k, v in data.items() if k in self.SITE_TREND_FIELDS}
        if not fields:
            return None
        sets = ", ".join(f"{k}=:{k}" for k in fields)
        row = (await query(conn, f"UPDATE site_trends SET {sets}, updated_at=now() WHERE id=:i RETURNING {self.SITE_TREND_COLUMNS}",
                           i=int(trend_id), **fields)).mappings().one_or_none()
        if row:
            await self.audit(admin_id, "site_trend_update", str(trend_id), {"fields": sorted(fields)})
        return dict(row) if row else None

    async def update_site_trend(self, admin_id, trend_id, data):
        """Partial update of the allowed columns; None when the card does not exist."""
        if not any(k in self.SITE_TREND_FIELDS for k in data):
            return await self.get_site_trend(trend_id)
        async with self.engine.begin() as conn:
            return await self._update_site_trend(conn, admin_id, trend_id, data)

    async def apply_site_import(self, admin_id, ops):
        """ALL-OR-NOTHING bulk import: ops = [("create", None, data) | ("update", id, data)] in one transaction. -> the saved rows."""
        saved = []
        async with self.engine.begin() as conn:
            for op, trend_id, data in ops:
                row = await (self._insert_site_trend(conn, admin_id, data) if op == "create" else self._update_site_trend(conn, admin_id, trend_id, data))
                if row is None:
                    raise ValueError(f"site trend {trend_id} disappeared during the import")
                saved.append(row)
            await self.audit(admin_id, "site_trend_import", None, {"created": sum(1 for o in ops if o[0] == "create"), "updated": sum(1 for o in ops if o[0] == "update")})
        return saved

    async def delete_site_trend(self, admin_id, trend_id):
        async with self.engine.begin() as conn:
            row = (await query(conn, f"DELETE FROM site_trends WHERE id=:i RETURNING {self.SITE_TREND_COLUMNS}", i=int(trend_id))).mappings().one_or_none()
            if row:
                await self.audit(admin_id, "site_trend_delete", str(trend_id), {})
        return dict(row) if row else None

    async def list_pending_trends(self, limit=50):
        """User submissions waiting for the admin decision (newest first)."""
        limit = max(1, min(int(limit), 100))
        async with self.engine.connect() as conn:
            rows = (await query(conn, f"SELECT {self.SHARE_COLUMNS}, user_id FROM generation_jobs WHERE trend_status='pending' AND hidden_at IS NULL "
                                      f"AND {self.MEDIA_ACTIONS_SQL} ORDER BY created_at DESC, id DESC LIMIT :lim", lim=limit)).mappings().all()
        return [dict(r) for r in rows]

    async def get_pending_trend(self, generation_id):
        import uuid
        try:
            uuid.UUID(str(generation_id))
        except ValueError:
            return None
        async with self.engine.connect() as conn:
            row = (await query(conn, f"SELECT {self.SHARE_COLUMNS}, user_id FROM generation_jobs WHERE id=CAST(:i AS UUID) AND trend_status='pending' "
                                     f"AND {self.MEDIA_ACTIONS_SQL}", i=str(generation_id))).mappings().one_or_none()
        return dict(row) if row else None

    async def ensure_private_share(self, user_id, generation_id, ref_code):
        """Own finished media work -> its personal share token (created once, then returned as is). None for a foreign / unfinished work.
        The work stays out of every public list: only the unguessable token opens it."""
        import secrets
        import string
        import uuid
        try:
            uuid.UUID(str(generation_id))
        except ValueError:
            return None
        async with self.engine.begin() as conn:
            row = (await query(conn, f"SELECT private_share_token FROM generation_jobs WHERE user_id=:u AND id=CAST(:i AS UUID) "
                                     f"AND hidden_at IS NULL AND {self.SHARE_ACTIONS_SQL} FOR UPDATE", u=user_id, i=str(generation_id))).mappings().one_or_none()
            if row is None:
                return None
            token = row["private_share_token"]
            if not token:  # new codes are 8 base62 characters; older 32-character tokens stay valid as stored
                alphabet = string.ascii_letters + string.digits
                for _ in range(8):
                    token = "".join(secrets.choice(alphabet) for _ in range(8))
                    if (await query(conn, "SELECT 1 FROM generation_jobs WHERE private_share_token=:t", t=token)).first() is None:
                        break
                else:
                    raise RuntimeError("share code space is exhausted")
            await query(conn, "UPDATE generation_jobs SET private_share_token=:t, shared_by_ref_code=:r WHERE id=CAST(:i AS UUID)",
                        t=token, r=ref_code or None, i=str(generation_id))
            return token

    async def get_shared(self, token):
        """The work behind a private share token (the owner's trash or a stopped job -> None)."""
        if not isinstance(token, str) or not (len(token) in (7, 8) or 16 <= len(token) <= 64) or not re.fullmatch(r"[A-Za-z0-9_-]+", token):
            return None
        async with self.engine.connect() as conn:
            row = (await query(conn, f"SELECT {self.SHARE_COLUMNS} FROM generation_jobs WHERE private_share_token=:t AND hidden_at IS NULL "
                                     f"AND {self.SHARE_ACTIONS_SQL}", t=token)).mappings().one_or_none()
        return dict(row) if row else None

    # ------------------------------------------------------------------ Sprint 6: durable browser generation jobs
    JOB_COLUMNS = ("id, user_id, request_id, fingerprint, action, model_slot, actual_model, prompt, params, status, "
                   "reservation_ledger_id, reserved_paid, reserved_bonus, reserved_bonus_exp, reserved_bonus_exp_at, charged_credits, refunded, "
                   "result, error, progress, provider_task_id, created_at, updated_at")
    REVIEW_FREES_SLOT_HOURS = 6  # a needs_review job older than this stops counting toward MAX_ACTIVE_JOBS (its reserve stays held)
    QUEUE_LIMIT = 50  # queued web jobs (PostgreSQL is the queue): new submissions are refused BEFORE credits are reserved
    MAX_ACTIVE_JOBS = max(1, int(os.getenv("MAX_USER_CONCURRENT_JOBS", "4") or 4)) if os.getenv("MAX_USER_CONCURRENT_JOBS", "4").strip().isdigit() else 4

    async def create_job(self, user_id, job, amount, label, *, paid_only, budget=None, trial=False):
        """Atomically: idempotent job row + credit reservation. ('created'|'existing', row) | ('conflict'|'busy'|'funds', None).
        The same request id with the same fingerprint returns the same job; a different payload is a conflict."""
        import json
        async with self.engine.begin() as conn:
            await query(conn, "SELECT pg_advisory_xact_lock(CAST(:ns AS INTEGER), hashtext(:key))",
                        ns=AI_USER_LOCK_NS + 4, key=str(user_id))
            old = (await query(conn, f"SELECT {self.JOB_COLUMNS} FROM generation_jobs WHERE user_id=:uid AND request_id=:rid",
                               uid=user_id, rid=job["request_id"])).mappings().one_or_none()
            if old is not None:
                return ("existing", dict(old)) if old["fingerprint"] == job["fingerprint"] else ("conflict", None)
            active = (await query(conn, "SELECT COUNT(*) FROM generation_jobs WHERE user_id=:uid AND (status IN ('queued','running') OR (status='reconciliation' "
                                  "AND NOT (error LIKE 'needs_review%' AND updated_at < now() - make_interval(hours => :h))))",
                                  uid=user_id, h=self.REVIEW_FREES_SLOT_HOURS)).scalar_one()
            if active >= self.MAX_ACTIVE_JOBS:
                return "busy", None
            if (await query(conn, "SELECT COUNT(*) FROM generation_jobs WHERE status='queued'")).scalar_one() >= self.QUEUE_LIMIT:
                return "overload", None  # decided in the same transaction as the reserve: nothing is frozen when the queue is full
            verdict = await self._budget_error(conn, user_id, amount, budget)
            if verdict:
                return verdict, None
            if trial:  # the free trial never touches the wallet: no reservation row, nothing to capture or refund
                split, ledger_id = (0, 0, 0, None), None
            else:
                split = await self._spend(conn, user_id, amount, paid_only)
                if split is None:
                    return "funds", None
                ledger_id = await self._reserve_row(conn, user_id, amount, f"Резерв: {label}", split, (budget or {}).get("est_usd"))
            row = (await query(conn, f"""
                INSERT INTO generation_jobs(id, user_id, request_id, fingerprint, source, action, model_slot, actual_model, prompt, params,
                                            reservation_ledger_id, reserved_paid, reserved_bonus, reserved_bonus_exp, reserved_bonus_exp_at)
                VALUES (CAST(:id AS UUID), :uid, :rid, :fp, 'web', :action, :slot, :actual, :prompt, CAST(:params AS JSONB), :lid, :p, :b, :e, :ea)
                RETURNING {self.JOB_COLUMNS}
            """, id=job["id"], uid=user_id, rid=job["request_id"], fp=job["fingerprint"], action=job["action"], slot=job["model_slot"],
                                     actual=job.get("actual_model"), prompt=job["prompt"], params=json.dumps(job.get("params") or {}),
                                     lid=ledger_id, p=split[0], b=split[1], e=split[2], ea=split[3])).mappings().one()
            if trial:   # True = the free photo; "music" = the free Suno generation (its own table, its own one-per-identity slot)
                await query(conn, f"UPDATE {self._trial_table(trial)} SET job_id=CAST(:j AS UUID), updated_at=now() WHERE user_id=:uid", j=job["id"], uid=user_id)
            return "created", dict(row)

    # ------------------------------------------------------------------ anti-abuse counters (read-only, from the ledger)
    async def user_spend_last_hour(self, user_id):
        """Net credits spent by one user in the rolling last hour: reservations / charges minus refunds (burned bonuses excluded)."""
        async with self.engine.connect() as conn:
            value = (await query(conn, """
                SELECT COALESCE(-SUM(amount), 0) FROM ledger
                WHERE user_id=:uid AND created_at > now() - interval '1 hour'
                  AND ((amount < 0 AND reason NOT LIKE 'Сгорание%' AND reason NOT LIKE 'Отзыв%') OR reason LIKE 'Возврат%')
            """, uid=user_id)).scalar_one()
            return max(0, int(value))

    async def global_api_usd_last_hour(self):
        """Real/estimated provider cost (api_usd) recorded in the ledger over the last 60 minutes, all users."""
        async with self.engine.connect() as conn:
            return (await query(conn, "SELECT COALESCE(SUM(api_usd), 0) FROM ledger WHERE created_at > now() - interval '1 hour'")).scalar_one()

    @staticmethod
    def job_reservation(job):
        return Reservation(job["reservation_ledger_id"], job["reserved_paid"], job["reserved_bonus"],
                           job.get("reserved_bonus_exp") or 0, job.get("reserved_bonus_exp_at"))

    async def claim_next_job(self, lane="fast"):
        """PostgreSQL is the queue: the oldest queued job moves to 'running' for exactly one worker
        (FOR UPDATE SKIP LOCKED: concurrent workers / processes never take the same row). None when nothing is queued."""
        async with self.engine.begin() as conn:
            row = (await query(conn, f"""
                UPDATE generation_jobs SET status='running', updated_at=now() WHERE id = (
                    SELECT id FROM generation_jobs WHERE source='web' AND status='queued' AND COALESCE(params->>'lane','fast')=:lane
                    ORDER BY created_at LIMIT 1 FOR UPDATE SKIP LOCKED) AND status='queued'
                RETURNING {self.JOB_COLUMNS}""", lane=lane)).mappings().one_or_none()
            return dict(row) if row else None

    async def queued_count(self):
        async with self.engine.connect() as conn:
            return (await query(conn, "SELECT COUNT(*) FROM generation_jobs WHERE status='queued'")).scalar_one()

    async def set_provider_task(self, job_id, task_id):
        """Persist the provider's request id as soon as it is known (so polling can resume after a restart)."""
        async with self.engine.begin() as conn:
            await query(conn, "UPDATE generation_jobs SET provider_task_id=:t, updated_at=now() WHERE id=CAST(:id AS UUID)", id=str(job_id), t=str(task_id)[:120])

    async def save_progress(self, job_id, progress):
        """Replace the per-segment progress list of a long video (segments are files on disk; stitching can be retried without AI)."""
        import json
        async with self.engine.begin() as conn:
            await query(conn, "UPDATE generation_jobs SET progress=CAST(:p AS JSONB), updated_at=now() WHERE id=CAST(:id AS UUID)",
                        id=str(job_id), p=json.dumps(progress))

    async def resume_job(self, job_id):
        """running/reconciliation -> queued for a job whose finished video segments are on disk (the next segment is generated, not the old ones)."""
        async with self.engine.begin() as conn:
            row = (await query(conn, "UPDATE generation_jobs SET status='queued', updated_at=now() WHERE id=CAST(:id AS UUID) "
                                     "AND status IN ('running','reconciliation') AND charged_credits IS NULL AND NOT refunded RETURNING id",
                               id=str(job_id))).scalar_one_or_none()
            return row is not None

    async def claim_job(self, job_id):
        """queued -> running exactly once (a second worker gets None)."""
        async with self.engine.begin() as conn:
            row = (await query(conn, f"UPDATE generation_jobs SET status='running', updated_at=now() WHERE id=CAST(:id AS UUID) "
                                     f"AND status='queued' RETURNING {self.JOB_COLUMNS}", id=str(job_id))).mappings().one_or_none()
            return dict(row) if row else None

    async def job_by_id(self, job_id):
        async with self.engine.connect() as conn:
            row = (await query(conn, f"SELECT {self.JOB_COLUMNS} FROM generation_jobs WHERE id=CAST(:id AS UUID)", id=str(job_id))).mappings().one_or_none()
            return dict(row) if row else None

    async def save_job_result(self, job_id, result, *, api_usd=None, estimated=False, actual_model=None, provider_used=None, provider_fallback=None):
        """Persist the provider outcome (files already stored privately) BEFORE the capture, so a failed capture is retried
        without calling the provider again."""
        import json
        async with self.engine.begin() as conn:
            await query(conn, """
                UPDATE generation_jobs SET result=CAST(:r AS JSONB), api_usd=:usd, api_usd_estimated=:est, actual_model=COALESCE(:m, actual_model), provider_used=COALESCE(:pu, provider_used), provider_fallback=COALESCE(:pf, provider_fallback), updated_at=now()
                WHERE id=CAST(:id AS UUID) AND status IN ('running','reconciliation') AND charged_credits IS NULL
            """, id=str(job_id), r=json.dumps(result), usd=api_usd, est=bool(estimated), m=actual_model, pu=provider_used, pf=provider_fallback)

    async def finalize_job_success(self, job, final, label, *, paid_only):
        """Capture + status 'succeeded' in ONE transaction; settles at most once. Returns charged credits or None if already settled."""
        async with self.engine.begin() as conn:
            row = (await query(conn, "SELECT status, charged_credits, api_usd, api_usd_estimated, actual_model, provider_used FROM generation_jobs "
                                     "WHERE id=CAST(:id AS UUID) FOR UPDATE", id=str(job["id"]))).mappings().one()
            if row["status"] not in ("running", "reconciliation") or row["charged_credits"] is not None or job["refunded"]:
                return None
            if job.get("reservation_ledger_id") is None and (job.get("params") or {}).get("trial"):
                charged = 0  # free trial: nothing was reserved, nothing is charged; the provider cost stays on the job row
                for table in self.TRIAL_TABLES.values():
                    await query(conn, f"UPDATE {table} SET status='used', updated_at=now() WHERE job_id=CAST(:id AS UUID)", id=str(job["id"]))
            else:
                reservation = self.job_reservation(job)
                charged = await self._capture(conn, job["user_id"], reservation, final, label, row["api_usd"], row["actual_model"],
                                              paid_only, row["api_usd_estimated"], provider_used=row["provider_used"])
            await query(conn, "UPDATE generation_jobs SET status='succeeded', charged_credits=:c, updated_at=now() WHERE id=CAST(:id AS UUID)",
                        c=charged, id=str(job["id"]))
            return charged

    async def finalize_job_failure(self, job, error, label):
        """Refund the whole reservation + status 'failed' in one transaction, once. True if this call refunded."""
        async with self.engine.begin() as conn:
            row = (await query(conn, "SELECT status, charged_credits, refunded FROM generation_jobs WHERE id=CAST(:id AS UUID) FOR UPDATE",
                               id=str(job["id"]))).mappings().one()
            if row["status"] in ("succeeded", "failed") or row["charged_credits"] is not None or row["refunded"]:
                return False
            if job.get("reservation_ledger_id") is None and (job.get("params") or {}).get("trial"):
                for table in self.TRIAL_TABLES.values():
                    await query(conn, f"UPDATE {table} SET status='released', updated_at=now() WHERE job_id=CAST(:id AS UUID)", id=str(job["id"]))
            else:
                await self._refund(conn, job["user_id"], self.job_reservation(job),
                                   f"Возврат: ошибка · {label}")
            await query(conn, "UPDATE generation_jobs SET status='failed', refunded=TRUE, error=:e, updated_at=now() WHERE id=CAST(:id AS UUID)",
                        e=error[:800], id=str(job["id"]))
            return True

    async def mark_reconciliation(self, job_id, error="unknown provider outcome"):
        async with self.engine.begin() as conn:
            await query(conn, "UPDATE generation_jobs SET status='reconciliation', error=:e, updated_at=now() "
                              "WHERE id=CAST(:id AS UUID) AND status IN ('queued','running')", id=str(job_id), e=error[:800])

    async def unfinished_jobs(self):
        async with self.engine.connect() as conn:
            rows = (await query(conn, f"SELECT {self.JOB_COLUMNS} FROM generation_jobs WHERE source='web' AND status IN ('queued','running','reconciliation') "
                                      "ORDER BY created_at")).mappings().all()
            return [dict(r) for r in rows]

    # ------------------------------------------------------------------ Sprint 6: Telegram login / link through the bot
    async def issue_telegram_challenge(self, kind, code_hmac, ip_hash, user_id=None, *, ttl=600, per_hour=10):
        """Bot-confirmed challenge. kind 'telegram_login' (no account yet) or 'telegram_link' (bound to user_id). None when rate-limited."""
        if kind not in ("telegram_login", "telegram_link"):
            raise ValueError("kind")
        async with self.engine.begin() as conn:
            if ip_hash:
                n = (await query(conn, "SELECT COUNT(*) FROM auth_challenges WHERE ip_hash=:ip AND kind=:k AND created_at > now() - interval '1 hour'",
                                 ip=ip_hash, k=kind)).scalar_one()
                if n >= per_hour:
                    return None
            if user_id is not None:
                await query(conn, "UPDATE auth_challenges SET consumed_at=now() WHERE kind=:k AND user_id=:uid AND consumed_at IS NULL", k=kind, uid=user_id)
            return (await query(conn, """
                INSERT INTO auth_challenges(kind, subject_hash, code_hmac, ip_hash, user_id, expires_at)
                VALUES (:k, :s, :c, :ip, :uid, now() + make_interval(secs => :ttl)) RETURNING id
            """, k=kind, s=code_hmac, c=code_hmac, ip=ip_hash, uid=user_id, ttl=ttl)).scalar_one()

    async def confirm_telegram_challenge(self, code_hmac, telegram_id):
        """Called by the bot with the REAL sender id: records who pressed Start. True when a live challenge got confirmed."""
        async with self.engine.begin() as conn:
            row = (await query(conn, """
                UPDATE auth_challenges SET telegram_id=:t WHERE id=(
                    SELECT id FROM auth_challenges WHERE code_hmac=:c AND kind IN ('telegram_login','telegram_link')
                    AND consumed_at IS NULL AND telegram_id IS NULL AND expires_at > now() ORDER BY id DESC LIMIT 1 FOR UPDATE)
                RETURNING id
            """, c=code_hmac, t=telegram_id)).first()
            return row is not None

    async def telegram_challenge_kind(self, code_hmac):
        """'telegram_login' | 'telegram_link' of a live, unconfirmed challenge, else None (the bot words its warning by it)."""
        async with self.engine.connect() as conn:
            return (await query(conn, "SELECT kind FROM auth_challenges WHERE code_hmac=:c AND kind IN ('telegram_login','telegram_link') AND consumed_at IS NULL "
                                      "AND telegram_id IS NULL AND expires_at > now() ORDER BY id DESC LIMIT 1", c=code_hmac)).scalar_one_or_none()

    async def take_telegram_challenge(self, challenge_id, kind, user_id=None):
        """Single-use consume of a confirmed challenge. Returns its telegram_id, 'pending' (not confirmed yet) or None (gone/foreign)."""
        async with self.engine.begin() as conn:
            row = (await query(conn, """
                SELECT telegram_id, user_id FROM auth_challenges WHERE id=:id AND kind=:k AND consumed_at IS NULL AND expires_at > now() FOR UPDATE
            """, id=challenge_id, k=kind)).mappings().one_or_none()
            if row is None or (kind == "telegram_link" and row["user_id"] != user_id):
                return None
            if row["telegram_id"] is None:
                return "pending"
            await query(conn, "UPDATE auth_challenges SET consumed_at=now() WHERE id=:id", id=challenge_id)
            return row["telegram_id"]

    async def marketing_telegram_login(self, challenge_id, uid, browser):
        """Only after the signed browser consumed its own confirmed challenge.
        Its account is new only if created during that very login window."""
        from marketing.runtime import claim_web
        async with self.engine.begin() as conn:
            row = (await query(conn, """
                SELECT u.created_at>=c.created_at AND u.created_at<=c.consumed_at AS new
                FROM auth_challenges c JOIN auth_identities i ON i.provider='telegram'
                  AND i.provider_subject=CAST(c.telegram_id AS TEXT)
                JOIN users u ON u.user_id=i.user_id
                WHERE c.id=:id AND c.kind='telegram_login' AND c.consumed_at IS NOT NULL
                  AND c.consumed_at>now()-interval '10 minutes' AND u.user_id=:uid
            """, id=challenge_id, uid=uid)).one_or_none()
            if row:
                await claim_web(conn, uid, browser, new=bool(row[0]))

    async def telegram_account(self, telegram_id):
        async with self.engine.connect() as conn:
            return (await query(conn, "SELECT user_id FROM auth_identities WHERE provider='telegram' AND provider_subject=:s",
                                s=str(telegram_id))).scalar_one_or_none()

    async def merge_empty_web_account(self, web_uid, telegram_id):
        """Link when the Telegram id already owns an account: ONLY if the web account holds nothing that could be lost
        (zero main/bonus balances incl. expiring ones, no open reservation, no unsettled job, no unfinished payment intent).
        In ONE transaction with the wallet rows locked (FOR UPDATE, always lower id first) it moves identities,
        generations, saved prompts, payment intents and referral links to the Telegram account
        (chat dialogs / messages are bound to their owner by a composite FK and stay archived under the old id) and never touches that account's wallet.
        Ledger rows stay under the old id (immutable audit); users.merged_into records the canonical account.
        The welcome bonus is never paid again (web accounts are created with it already claimed).
        'merged' | 'conflict' (manual procedure in deploy/web-platform.md)."""
        async with self.engine.begin() as conn:
            await query(conn, "SELECT pg_advisory_xact_lock(CAST(:ns AS INTEGER), hashtext(:key))", ns=AI_USER_LOCK_NS + 3, key=str(telegram_id))
            target = (await query(conn, "SELECT user_id FROM auth_identities WHERE provider='telegram' AND provider_subject=:s",
                                  s=str(telegram_id))).scalar_one_or_none()
            if target is None or target == web_uid:
                return "conflict"
            for uid in sorted((web_uid, target)):
                await query(conn, "SELECT 1 FROM wallets WHERE user_id=:u FOR UPDATE", u=uid)
            wallet = (await query(conn, "SELECT paid_credits, bonus_credits, bonus_expiring_credits, balance FROM wallets WHERE user_id=:u", u=web_uid)).one_or_none()
            if wallet is None or any(wallet):
                return "conflict"
            if (await query(conn, "SELECT COUNT(*) FROM generation_jobs WHERE user_id=:u AND status IN ('queued','running','reconciliation')", u=web_uid)).scalar_one():
                return "conflict"
            if (await query(conn, "SELECT COUNT(*) FROM ledger WHERE user_id=:u AND settle_state='reserved'", u=web_uid)).scalar_one():
                return "conflict"
            if (await query(conn, "SELECT COUNT(*) FROM payment_intents WHERE user_id=:u AND status IN ('created','pending','reconciliation') "
                                  "AND created_at > now() - interval '2 days'", u=web_uid)).scalar_one():
                return "conflict"
            row = (await query(conn, "SELECT telegram_id, merged_into FROM users WHERE user_id=:u FOR UPDATE", u=web_uid)).one_or_none()
            if row is None or row[0] is not None or row[1] is not None:
                return "conflict"
            clash = (await query(conn, "SELECT COUNT(*) FROM generation_jobs a JOIN generation_jobs b ON a.request_id=b.request_id "
                                       "WHERE a.user_id=:w AND b.user_id=:t", w=web_uid, t=target)).scalar_one()
            if clash:
                return "conflict"
            # one provider per account: a second email / yandex identity on the target would break the sign-in rules
            dup = (await query(conn, "SELECT COUNT(*) FROM auth_identities a JOIN auth_identities b ON a.provider=b.provider "
                                     "WHERE a.user_id=:w AND b.user_id=:t AND a.provider<>'telegram'", w=web_uid, t=target)).scalar_one()
            if dup:
                return "conflict"
            await query(conn, "UPDATE auth_identities SET user_id=:t WHERE user_id=:w AND provider<>'telegram'", t=target, w=web_uid)
            await query(conn, "UPDATE generation_jobs SET user_id=:t WHERE user_id=:w", t=target, w=web_uid)
            await query(conn, "UPDATE saved_prompts SET user_id=:t WHERE user_id=:w", t=target, w=web_uid)
            await query(conn, "UPDATE projects SET user_id=:t WHERE user_id=:w", t=target, w=web_uid)   # works keep their project_id
            await query(conn, "UPDATE payment_intents SET user_id=:t WHERE user_id=:w", t=target, w=web_uid)
            await query(conn, "UPDATE users SET referrer_id=:t WHERE referrer_id=:w AND user_id<>:t", t=target, w=web_uid)
            await query(conn, "UPDATE users SET merged_into=:t WHERE user_id=:w", t=target, w=web_uid)
            await query(conn, "UPDATE web_sessions SET revoked_at=now() WHERE user_id=:w AND revoked_at IS NULL", w=web_uid)
            return "merged"

    # ------------------------------------------------------------------ durable photo-batch subjobs (one row per image)
    async def subjobs_init(self, job_id, count):
        """Create the 'pending' rows of a batch (idempotent: a restarted job keeps its finished rows) and return all rows by idx."""
        async with self.engine.begin() as conn:
            for idx in range(int(count)):
                await query(conn, "INSERT INTO generation_subjobs(job_id, idx) VALUES (CAST(:j AS UUID), :i) ON CONFLICT DO NOTHING", j=str(job_id), i=idx)
        return await self.subjobs(job_id)

    async def subjobs(self, job_id):
        async with self.engine.connect() as conn:
            rows = (await query(conn, "SELECT idx, status, storage_key, mime, filename, api_usd, usd_estimated, provider_request_id, error "
                                      "FROM generation_subjobs WHERE job_id=CAST(:j AS UUID) ORDER BY idx", j=str(job_id))).mappings().all()
        return [dict(r) for r in rows]

    async def subjob_start(self, job_id, idx):
        """pending -> started exactly once: the provider call is about to be paid. False = somebody already started it."""
        async with self.engine.begin() as conn:
            return (await query(conn, "UPDATE generation_subjobs SET status='started', updated_at=now() WHERE job_id=CAST(:j AS UUID) AND idx=:i "
                                      "AND status='pending' RETURNING idx", j=str(job_id), i=idx)).scalar_one_or_none() is not None

    async def subjob_done(self, job_id, idx, *, key, mime, filename, api_usd=None, estimated=False, request_id=None):
        """Store a finished image the moment it arrives (the file is already on disk)."""
        async with self.engine.begin() as conn:
            await query(conn, "UPDATE generation_subjobs SET status='done', storage_key=:k, mime=:m, filename=:f, api_usd=:u, usd_estimated=:e, "
                              "provider_request_id=:r, error=NULL, updated_at=now() WHERE job_id=CAST(:j AS UUID) AND idx=:i",
                        j=str(job_id), i=idx, k=key, m=mime, f=filename, u=api_usd, e=bool(estimated), r=(str(request_id)[:120] if request_id else None))

    async def subjob_failed(self, job_id, idx, error):
        async with self.engine.begin() as conn:
            await query(conn, "UPDATE generation_subjobs SET status='failed', error=:e, updated_at=now() WHERE job_id=CAST(:j AS UUID) AND idx=:i AND status<>'done'",
                        j=str(job_id), i=idx, e=str(error)[:200])

    async def subjobs_abandon_started(self, job_id):
        """After a restart a 'started' image has an unknown provider outcome: it is NOT re-sent (no second paid call) and not charged."""
        async with self.engine.begin() as conn:
            return (await query(conn, "UPDATE generation_subjobs SET status='lost', error='interrupted by restart', updated_at=now() "
                                      "WHERE job_id=CAST(:j AS UUID) AND status='started'", j=str(job_id))).rowcount

    # ------------------------------------------------------------------ payment intents (Stars now, YooKassa later)
    async def create_payment_intent(self, user_id, provider, package_key, credits, amount_minor, currency, *, idempotency_key=None, legal=None, receipt_email=None):
        """Freeze the terms of a purchase when the invoice is issued. Same (user, idempotency_key) returns the same intent.
        `legal` = {'hash', 'effective'} of the legal edition shown at checkout (legal_docs.version())."""
        import uuid
        legal = legal or {}
        if provider not in ("telegram_stars", "yookassa") or credits <= 0 or amount_minor <= 0:
            raise ValueError("invalid payment intent")
        async with self.engine.begin() as conn:
            if idempotency_key:
                old = (await query(conn, "SELECT id, user_id, provider, package_key, credits, amount_minor, currency, status FROM payment_intents "
                                         "WHERE user_id=:u AND idempotency_key=:k", u=user_id, k=idempotency_key)).mappings().one_or_none()
                if old is not None:
                    return dict(old)
            intent_id = str(uuid.uuid4())
            row = (await query(conn, """
                INSERT INTO payment_intents(id, user_id, provider, package_key, credits, amount_minor, currency, status, idempotency_key, legal_hash, legal_effective, receipt_email)
                VALUES (CAST(:i AS UUID), :u, :p, :pk, :c, :a, :cur, 'pending', :k, :lh, :le, :re)
                RETURNING id, user_id, provider, package_key, credits, amount_minor, currency, status
            """, i=intent_id, u=user_id, p=provider, pk=package_key, c=credits, a=amount_minor, cur=currency, k=idempotency_key,
                lh=legal.get("hash"), le=legal.get("effective") or None, re=receipt_email or None)).mappings().one()
            return dict(row)

    async def set_intent_external(self, intent_id, external_id, status=None):
        """Bind the provider's payment id to an intent (unique per provider). False when the id is already bound elsewhere."""
        async with self.engine.begin() as conn:
            row = (await query(conn, "UPDATE payment_intents SET external_id=:e, updated_at=now()" + (", status=:s" if status else "") +
                               " WHERE id=CAST(:i AS UUID) AND status IN ('created','pending') RETURNING id",
                               e=external_id, i=str(intent_id), **({"s": status} if status else {}))).scalar_one_or_none()
        return row is not None

    async def intent_status(self, intent_id, status, note=None):
        """Mark a not-yet-paid intent failed/cancelled (a paid one is never downgraded)."""
        async with self.engine.begin() as conn:
            await query(conn, "UPDATE payment_intents SET status=:s, note=COALESCE(:n, note), updated_at=now() "
                              "WHERE id=CAST(:i AS UUID) AND status IN ('created','pending')", s=status, n=note, i=str(intent_id))

    async def intent_reconciliation(self, intent_id, note):
        """A paid payment hit a failed/cancelled intent that cannot be matched safely: flag it for a manual decision (no credit)."""
        async with self.engine.begin() as conn:
            await query(conn, "UPDATE payment_intents SET status='reconciliation', note=:n, updated_at=now() "
                              "WHERE id=CAST(:i AS UUID) AND status IN ('failed','cancelled')", n=note, i=str(intent_id))

    async def payment_intent(self, intent_id):
        try:
            import uuid
            intent_id = str(uuid.UUID(str(intent_id)))
        except ValueError:
            return None
        async with self.engine.connect() as conn:
            row = (await query(conn, "SELECT id, user_id, provider, package_key, credits, amount_minor, currency, status, external_id, legal_hash FROM payment_intents "
                                     "WHERE id=CAST(:i AS UUID)", i=intent_id)).mappings().one_or_none()
        return dict(row) if row else None

    async def refund_stars_payment(self, user_id, charge_id, refund_charge_id=None):
        """A Stars payment was refunded by Telegram: take the credited main credits back, once.
        Returns {'done': bool, 'debited': n, 'deficit': n}. Credits that were already spent cannot be clawed back automatically:
        the shortfall is left on the intent ('reconciliation') for a manual decision; the balance never goes negative."""
        if not charge_id:
            raise ValueError("charge_id required")
        async with self.engine.begin() as conn:
            await query(conn, "SELECT 1 FROM wallets WHERE user_id=:u FOR UPDATE", u=user_id)
            paid = (await query(conn, "SELECT amount, stars FROM ledger WHERE charge_id=:c AND user_id=:u", c=charge_id, u=user_id)).one_or_none()
            if paid is None:
                return {"done": False, "debited": 0, "deficit": 0, "unknown": True}
            marker = refund_charge_id or f"refund:{charge_id}"
            # The wallet lock serializes refunds and top-ups. Check the original
            # charge before looking at available funds, including a zero debit.
            reason = f"Возврат Telegram Stars (charge {charge_id})"
            processed = (await query(conn, """
                SELECT EXISTS(SELECT 1 FROM payment_intents
                    WHERE provider='telegram_stars' AND external_id=:c
                    AND (refunded_at IS NOT NULL OR status='refunded'))
                OR EXISTS(SELECT 1 FROM ledger WHERE user_id=:u AND refund_charge_id IS NOT NULL
                    AND (charge_id=:c OR refund_charge_id IN (:m, :canonical) OR reason=:reason))
            """, c=charge_id, u=user_id, m=marker, canonical=f"refund:{charge_id}", reason=reason)).scalar_one()
            if processed:
                return {"done": False, "debited": 0, "deficit": 0}
            wallet = (await query(conn, "SELECT paid_credits FROM wallets WHERE user_id=:u", u=user_id)).scalar_one()
            take = min(int(paid[0]), int(wallet))
            if take:
                inserted = (await query(conn, """
                    INSERT INTO ledger(user_id, amount, reason, stars, refund_charge_id)
                    VALUES (:u, :a, :r, :s, :m) ON CONFLICT (refund_charge_id) WHERE refund_charge_id IS NOT NULL DO NOTHING RETURNING id
                """, u=user_id, a=-take, r=reason, s=-int(paid[1] or 0), m=marker)).scalar_one_or_none()
                if inserted is None:
                    return {"done": False, "debited": 0, "deficit": 0}
                await query(conn, "UPDATE wallets SET paid_credits=paid_credits-:t, balance=balance-:t WHERE user_id=:u", t=take, u=user_id)
            deficit = int(paid[0]) - take
            await query(conn, "UPDATE payment_intents SET status=:s, refunded_at=now(), updated_at=now(), note=:n WHERE provider='telegram_stars' AND external_id=:c",
                        s="reconciliation" if deficit else "refunded", n=f"deficit {deficit}" if deficit else None, c=charge_id)
            if not take:   # everything spent: no debit row, and an old payment may have no intent -> mark the payment itself as refunded
                await query(conn, "UPDATE ledger SET refund_charge_id=:m WHERE charge_id=:c AND user_id=:u AND refund_charge_id IS NULL "
                                  "AND NOT EXISTS(SELECT 1 FROM payment_intents WHERE provider='telegram_stars' AND external_id=:c)",
                            m=marker, c=charge_id, u=user_id)
            revoked = await self._revoke_referral_bonus(conn, user_id, charge_id)
            return {"done": True, "debited": take, "deficit": deficit, "referral_revoked": revoked}

    async def refund_yookassa_payment(self, payment_id, refund_id, amount_minor):
        """Settle each verified refund once. Never collect a previous shortfall from a later top-up."""
        if type(amount_minor) is not int or amount_minor <= 0 or not refund_id:
            raise ValueError("Invalid refund")
        charge_id = f"yk:{payment_id}"
        async with self.engine.begin() as conn:
            paid = (await query(conn, "SELECT l.user_id, l.amount, COALESCE(u.merged_into, l.user_id) FROM ledger l "
                                      "JOIN users u ON u.user_id=l.user_id WHERE l.charge_id=:c", c=charge_id)).one_or_none()
            if paid is None:
                return {"done": False, "debited": 0, "deficit": 0, "unknown": True}
            payer, credits, owner = paid[0], int(paid[1]), paid[2]
            await query(conn, "SELECT 1 FROM wallets WHERE user_id=:u FOR UPDATE", u=owner)
            intent = (await query(conn, "SELECT id, amount_minor, status, note, refund_events FROM payment_intents "
                                        "WHERE provider='yookassa' AND external_id=:e FOR UPDATE", e=payment_id)).mappings().one_or_none()
            if intent is None:
                return {"done": False, "debited": 0, "deficit": 0, "unknown": True}
            note = intent["note"] or ""
            events = intent["refund_events"]
            if f"refund:{refund_id}=" in note or any(event["id"] == refund_id for event in events):
                return {"done": False, "debited": 0, "deficit": 0}
            total = int(intent["amount_minor"])
            previous = sum(event["minor"] for event in events)
            cumulative = previous + amount_minor
            # Legacy notes have no kopecks. Keep new cash events for reporting, but
            # never guess a debit or silently reopen a settled payment.
            review = bool(re.search(r"refund:[^=;]+=\d+;", note)) or cumulative > total
            def target(minor):
                return -(-credits * minor // total)
            coins = 0 if review else target(cumulative) - target(previous)
            wallet = (await query(conn, "SELECT paid_credits FROM wallets WHERE user_id=:u", u=owner)).scalar_one()
            take = min(coins, int(wallet))
            if take:
                inserted = (await query(conn, """
                    INSERT INTO ledger(user_id, amount, reason, stars, refund_charge_id)
                    VALUES (:u, :a, :r, 0, :m) ON CONFLICT (refund_charge_id) WHERE refund_charge_id IS NOT NULL DO NOTHING RETURNING id
                """, u=owner, a=-take, r=f"Возврат ЮKassa (charge {charge_id})", m=f"yk:{refund_id}")).scalar_one_or_none()
                if inserted is None:
                    return {"done": False, "debited": 0, "deficit": 0}
                await query(conn, "UPDATE wallets SET paid_credits=paid_credits-:t, balance=balance-:t WHERE user_id=:u", t=take, u=owner)
            deficit = coins - take
            status = ("reconciliation" if review or deficit or intent["status"] == "reconciliation"
                      else "refunded" if cumulative == total else "paid")
            await query(conn, """
                UPDATE payment_intents SET status=:s, refunded_at=statement_timestamp(), updated_at=now(),
                    refund_events=refund_events || jsonb_build_array(jsonb_build_object(
                        'id', CAST(:rid AS text), 'minor', CAST(:minor AS bigint), 'at', statement_timestamp(),
                        'debited', CAST(:take AS bigint), 'deficit', CAST(:deficit AS bigint),
                        'review', CAST(:review AS boolean)))
                WHERE id=:i
            """, s=status, rid=refund_id, minor=amount_minor, take=take, deficit=deficit,
                review=review, i=intent["id"])
            if review:
                logging.warning("YooKassa refund requires manual reconciliation for intent %s", intent["id"])
            revoked = await self._revoke_referral_bonus(conn, payer, charge_id, full=cumulative >= total)
            return {"done": True, "debited": take, "deficit": deficit, "referral_revoked": revoked}

    # ------------------------------------------------------------------ self-employed (NPD) receipts for YooKassa top-ups
    _RECEIPT_COLS = "id, user_id, credits, amount_minor, paid_at, receipt_status, receipt_uuid, receipt_url, receipt_attempts, receipt_email, note, external_id"
    _FULLY_REFUNDED = ("(amount_minor > 0 AND COALESCE((SELECT SUM((e->>'minor')::bigint) FROM jsonb_array_elements(refund_events) e), 0) >= amount_minor)")
    _MAIL_TODO = (f"((receipt_status='pending' AND NOT {_FULLY_REFUNDED}) OR (receipt_status='issued' AND receipt_emailed_at IS NULL AND (receipt_next_at IS NOT NULL "
                  "OR (receipt_email IS NOT NULL AND receipt_attempts < 8))))")   # 8 = nalog_receipts.MAX_ATTEMPTS

    async def receipt_enqueue(self, intent_id):
        """Mark a credited RUB YooKassa intent `pending` exactly once (a repeated webhook finds receipt_status set). True = this call did it."""
        async with self.engine.begin() as conn:
            return (await query(conn, "UPDATE payment_intents SET receipt_status='pending', receipt_next_at=NULL, updated_at=now() "
                                      "WHERE id=CAST(:i AS UUID) AND provider='yookassa' AND currency='RUB' AND status='paid' AND receipt_status IS NULL "
                                      "RETURNING id", i=str(intent_id))).scalar_one_or_none() is not None

    async def receipt_claim(self, intent_id, lease_seconds):
        """Take a short lease on a due receipt (attempt+1, next try after the lease): the webhook task and the loop never issue the same one twice."""
        async with self.engine.begin() as conn:
            # a fully refunded payment never gets a receipt: retire a not-yet-issued one instead of issuing it
            await query(conn, f"UPDATE payment_intents SET receipt_status='cancelled', receipt_next_at=NULL, updated_at=now() "
                              f"WHERE id=CAST(:i AS UUID) AND receipt_status='pending' AND receipt_uuid IS NULL AND {self._FULLY_REFUNDED}", i=str(intent_id))
            row = (await query(conn, f"""UPDATE payment_intents SET receipt_attempts=receipt_attempts+1,
                       receipt_next_at=now() + make_interval(secs => :s), updated_at=now()
                    WHERE id=CAST(:i AS UUID) AND {self._MAIL_TODO}
                      AND (receipt_next_at IS NULL OR receipt_next_at <= now())
                    RETURNING {self._RECEIPT_COLS}""", i=str(intent_id), s=int(lease_seconds))).mappings().one_or_none()
        return dict(row) if row else None

    async def receipt_due(self, limit=20):
        async with self.engine.connect() as conn:
            rows = (await query(conn, f"""SELECT id FROM payment_intents
                    WHERE {self._MAIL_TODO}
                      AND (receipt_next_at IS NULL OR receipt_next_at <= now())
                    ORDER BY created_at LIMIT :n""", n=max(1, min(int(limit), 100)))).all()
        return [r[0] for r in rows]

    async def receipt_issued(self, intent_id, receipt_uuid, receipt_url):
        async with self.engine.begin() as conn:
            await query(conn, "UPDATE payment_intents SET receipt_status='issued', receipt_uuid=:u, receipt_url=:l, "
                              "receipt_next_at=now() + interval '2 minutes', updated_at=now() WHERE id=:i", u=receipt_uuid, l=receipt_url, i=intent_id)

    async def receipt_retry(self, intent_id, delay_seconds, max_attempts):
        """A transient FNS error: try again later; after `max_attempts` the receipt is `failed`. True = it just failed."""
        async with self.engine.begin() as conn:
            row = (await query(conn, "SELECT receipt_attempts FROM payment_intents WHERE id=:i FOR UPDATE", i=intent_id)).scalar_one()
            if int(row) >= int(max_attempts):
                await query(conn, "UPDATE payment_intents SET receipt_status='failed', receipt_next_at=NULL, updated_at=now() WHERE id=:i", i=intent_id)
                return True
            await query(conn, "UPDATE payment_intents SET receipt_next_at=now() + make_interval(secs => :d), updated_at=now() WHERE id=:i",
                        d=int(delay_seconds), i=intent_id)
            return False

    async def receipt_fail(self, intent_id):
        async with self.engine.begin() as conn:
            await query(conn, "UPDATE payment_intents SET receipt_status='failed', receipt_next_at=NULL, updated_at=now() WHERE id=:i", i=intent_id)

    async def receipt_mail_done(self, intent_id, sent):
        """sent=True stamps receipt_emailed_at; sent=False (no address) just stops the e-mail retries."""
        async with self.engine.begin() as conn:
            await query(conn, "UPDATE payment_intents SET receipt_next_at=NULL, receipt_emailed_at=CASE WHEN :s THEN now() ELSE receipt_emailed_at END, "
                              "updated_at=now() WHERE id=:i", s=bool(sent), i=intent_id)

    async def receipt_mail_retry(self, intent_id, delay_seconds, max_attempts):
        async with self.engine.begin() as conn:
            await query(conn, "UPDATE payment_intents SET receipt_next_at=CASE WHEN receipt_attempts >= :m THEN NULL "
                              "ELSE now() + make_interval(secs => :d) END, updated_at=now() WHERE id=:i",
                        m=int(max_attempts), d=int(delay_seconds), i=intent_id)

    async def receipt_cancel_target(self, payment_id):
        """The issued receipt of a fully refunded YooKassa payment, or None (not issued / still partly paid / already cancelled)."""
        async with self.engine.connect() as conn:
            row = (await query(conn, "SELECT id, receipt_uuid, paid_at FROM payment_intents WHERE provider='yookassa' AND external_id=:e "
                                     f"AND {self._FULLY_REFUNDED} AND receipt_status='issued' AND receipt_uuid IS NOT NULL", e=str(payment_id))).mappings().one_or_none()
        return dict(row) if row else None

    async def receipt_cancelled(self, intent_id):
        async with self.engine.begin() as conn:
            await query(conn, "UPDATE payment_intents SET receipt_status='cancelled', receipt_next_at=NULL, updated_at=now() WHERE id=:i", i=intent_id)

    async def yookassa_day_sums(self, start, end):
        """RUB accepted through YooKassa between two timestamps (by paid_at): payments (count, minor units) and refunds (by refunded_at)."""
        async with self.engine.connect() as conn:
            paid = (await query(conn, "SELECT COUNT(*), COALESCE(SUM(amount_minor),0) FROM payment_intents WHERE provider='yookassa' AND currency='RUB' "
                                      "AND paid_at>=:a AND paid_at<:b", a=start, b=end)).one()
            refunded = (await query(conn, """
                SELECT COALESCE(SUM(minor), 0) FROM (
                    SELECT CAST(event->>'minor' AS bigint) AS minor
                    FROM payment_intents CROSS JOIN LATERAL jsonb_array_elements(refund_events) AS event
                    WHERE provider='yookassa' AND currency='RUB' AND refunded_at>=:a
                      AND CAST(event->>'at' AS timestamptz)>=:a AND CAST(event->>'at' AS timestamptz)<:b
                    UNION ALL
                    SELECT amount_minor FROM payment_intents
                    WHERE provider='yookassa' AND currency='RUB' AND refund_events='[]'::jsonb
                      AND status='refunded' AND refunded_at>=:a AND refunded_at<:b
                ) AS refunds
            """, a=start, b=end)).scalar_one()
        return {"yk_count": int(paid[0]), "yk_rub": int(paid[1]) / 100, "yk_refund_rub": int(refunded) / 100}

    # ------------------------------------------------------------------ idempotent paid prompt enhancer
    async def enhance_claim(self, user_id, request_id, fingerprint):
        """('new'|'pending'|'done'|'failed'|'conflict', row). 'new' = this call owns the (only) paid attempt for the request id."""
        async with self.engine.begin() as conn:
            inserted = (await query(conn, "INSERT INTO enhance_requests(user_id, request_id, fingerprint) VALUES (:u, :r, :f) "
                                          "ON CONFLICT DO NOTHING RETURNING request_id", u=user_id, r=request_id, f=fingerprint)).scalar_one_or_none()
            if inserted is not None:
                return "new", None
            row = (await query(conn, "SELECT fingerprint, state, result_text, credits, EXTRACT(EPOCH FROM now()-updated_at) AS age FROM enhance_requests "
                                     "WHERE user_id=:u AND request_id=:r FOR UPDATE", u=user_id, r=request_id)).mappings().one()
            if row["fingerprint"] != fingerprint:
                return "conflict", None
            state = row["state"]
            if state == "pending" and row["age"] > 120:  # the owner died: its reservation is refunded by the stale sweep
                await query(conn, "UPDATE enhance_requests SET state='failed', updated_at=now() WHERE user_id=:u AND request_id=:r", u=user_id, r=request_id)
                state = "failed"
            return state, dict(row)

    async def enhance_finish(self, user_id, request_id, state, text=None, credits=None):
        async with self.engine.begin() as conn:
            await query(conn, "UPDATE enhance_requests SET state=:s, result_text=:t, credits=:c, updated_at=now() WHERE user_id=:u AND request_id=:r",
                        s=state, t=text, c=credits, u=user_id, r=request_id)

    # ------------------------------------------------------------------ admin diagnostics (every call is journaled)
    async def audit(self, admin_id, action, target=None, details=None):
        import json
        async with self.engine.begin() as conn:
            await query(conn, "INSERT INTO admin_audit_log(admin_id, action, target, details) VALUES (:a, :act, :t, CAST(:d AS JSONB))",
                        a=admin_id, act=action[:60], t=(str(target)[:120] if target is not None else None), d=json.dumps(details or {}, default=str))

    PRICE_AUDIT_ACTIONS = ("competitor_price_apply", "price_unpin", "price_revert")

    async def price_history(self, key, limit=5):
        """Newest-first price changes of ONE model from the audit journal (read-only): id, who, what, when and the stored state before."""
        async with self.engine.connect() as conn:
            rows = (await query(conn, "SELECT id, admin_id, action, details, created_at FROM admin_audit_log WHERE target=:k AND action = ANY(:a) "
                                      "ORDER BY id DESC LIMIT :n", k=str(key)[:120], a=list(self.PRICE_AUDIT_ACTIONS), n=max(1, min(int(limit), 20)))).mappings().all()
        return [dict(r) for r in rows]

    async def price_actuals(self, days=7):
        """{catalog key: {n, credits, api_usd, unknown}} of settled paid successes of the last `days` days (read-only, one grouped query).
        Same join as margin_audit: the final capture of the job's own reservation; `unknown` counts rows without a stored API cost."""
        async with self.engine.connect() as conn:
            rows = (await query(conn, """
                SELECT j.model_slot AS slot, COUNT(*) AS n, COALESCE(SUM(-l.amount), 0) AS credits,
                       COALESCE(SUM(COALESCE(l.api_usd, j.api_usd)), 0) AS usd,
                       COUNT(*) FILTER (WHERE COALESCE(l.api_usd, j.api_usd) IS NULL) AS unknown
                FROM generation_jobs j JOIN ledger l ON l.id=j.reservation_ledger_id
                WHERE j.status='succeeded' AND NOT j.refunded AND l.settle_state='captured' AND l.amount<0
                  AND j.updated_at >= now() - make_interval(days => :d)
                GROUP BY j.model_slot""", d=max(1, min(int(days), 90)))).mappings().all()
        return {r["slot"]: {"n": int(r["n"]), "credits": int(r["credits"]), "api_usd": Decimal(str(r["usd"])), "unknown": int(r["unknown"])} for r in rows}

    async def admin_open_reservations(self, limit=20):
        async with self.engine.connect() as conn:
            rows = (await query(conn, """
                SELECT l.id, l.user_id, -l.amount AS credits, l.reason, l.created_at,
                       EXISTS (SELECT 1 FROM generation_jobs j WHERE j.reservation_ledger_id=l.id) AS has_job
                FROM ledger l WHERE l.settle_state='reserved' ORDER BY l.id LIMIT :n""", n=limit)).mappings().all()
        return [dict(r) for r in rows]

    async def admin_stuck_jobs(self, limit=20, older_than_minutes=15):
        async with self.engine.connect() as conn:
            rows = (await query(conn, """
                SELECT id, user_id, action, model_slot, status, error, created_at, updated_at FROM generation_jobs
                WHERE status IN ('running','reconciliation') AND updated_at < now() - make_interval(mins => :m)
                   OR status='queued' AND created_at < now() - make_interval(mins => :m)
                ORDER BY created_at LIMIT :n""", m=older_than_minutes, n=limit)).mappings().all()
        return [dict(r) for r in rows]

    async def use_site_trend(self, user_id, trend_id):
        """«Взять за основу»: counts one use per user and card (idempotent). True when this user counted for the first time."""
        async with self.engine.begin() as conn:
            fresh = (await query(conn, """
                INSERT INTO site_trend_uses(trend_id, user_id) SELECT id, :uid FROM site_trends WHERE id=:t AND enabled
                ON CONFLICT DO NOTHING RETURNING trend_id""", uid=user_id, t=int(trend_id))).scalar_one_or_none()
            if fresh is not None:
                await query(conn, "UPDATE site_trends SET uses=uses+1 WHERE id=:t", t=int(trend_id))
        return fresh is not None

    async def toggle_site_trend_like(self, user_id, trend_id):
        """Like / unlike an enabled card (one like per user and card). Returns (liked, likes_count) or None when the card does not exist."""
        async with self.engine.begin() as conn:
            if (await query(conn, "SELECT 1 FROM site_trends WHERE id=:t AND enabled FOR UPDATE", t=int(trend_id))).scalar_one_or_none() is None:
                return None
            fresh = (await query(conn, "INSERT INTO site_trend_likes(trend_id, user_id) VALUES (:t, :uid) ON CONFLICT DO NOTHING RETURNING trend_id",
                                 t=int(trend_id), uid=user_id)).scalar_one_or_none()
            if fresh is None:
                await query(conn, "DELETE FROM site_trend_likes WHERE trend_id=:t AND user_id=:uid", t=int(trend_id), uid=user_id)
            count = (await query(conn, "UPDATE site_trends SET likes_count=GREATEST(0, likes_count + :d) WHERE id=:t RETURNING likes_count",
                                 d=1 if fresh is not None else -1, t=int(trend_id))).scalar_one()
        return fresh is not None, int(count)

    async def toggle_entity_like(self, user_id, entity_type, entity_id):
        """Like / unlike an approved user work (one like per user): (liked, likes_count), None when the work is not public."""
        import uuid
        try:
            gid = str(uuid.UUID(str(entity_id)))
        except ValueError:
            return None
        async with self.engine.begin() as conn:
            if (await query(conn, "SELECT 1 FROM generation_jobs WHERE id=CAST(:i AS UUID) AND trend_status='approved' AND hidden_at IS NULL FOR SHARE", i=gid)).scalar_one_or_none() is None:
                return None
            fresh = (await query(conn, "INSERT INTO entity_likes(entity_type, entity_id, user_id) VALUES (:t, :i, :u) ON CONFLICT DO NOTHING RETURNING user_id",
                                 t=entity_type, i=gid, u=user_id)).scalar_one_or_none()
            if fresh is None:
                await query(conn, "DELETE FROM entity_likes WHERE entity_type=:t AND entity_id=:i AND user_id=:u", t=entity_type, i=gid, u=user_id)
            count = (await query(conn, "SELECT count(*) FROM entity_likes WHERE entity_type=:t AND entity_id=:i", t=entity_type, i=gid)).scalar_one()
        return fresh is not None, int(count)

    async def entity_like_stats(self, entity_type, ids, viewer=None):
        """{id: (likes_count, liked_by_viewer)} for the given entity ids."""
        ids = [str(i) for i in ids]
        if not ids:
            return {}
        async with self.engine.connect() as conn:
            rows = (await query(conn, "SELECT entity_id, count(*) AS n, bool_or(user_id = CAST(:v AS BIGINT)) AS mine FROM entity_likes "
                                      "WHERE entity_type=:t AND entity_id = ANY(:ids) GROUP BY entity_id", t=entity_type, ids=ids, v=viewer)).mappings().all()
        return {r["entity_id"]: (int(r["n"]), bool(r["mine"])) for r in rows}

    async def liked_site_trend_ids(self, user_id):
        async with self.engine.connect() as conn:
            rows = (await query(conn, "SELECT trend_id FROM site_trend_likes WHERE user_id=:uid", uid=user_id)).scalars().all()
        return {int(r) for r in rows}

    async def add_error_report(self, user_id, job_id, model_slot, raw_error, prompt):
        """«⚑ Пожаловаться на ошибку»: one complaint per job (a repeat click is a no-op). Returns True when a new row was written."""
        async with self.engine.begin() as conn:
            row = (await query(conn, """
                INSERT INTO error_reports(user_id, job_id, model_slot, raw_error, prompt)
                VALUES (:uid, CAST(:job AS UUID), :slot, :raw, :prompt) ON CONFLICT (job_id) DO NOTHING RETURNING id""",
                               uid=user_id, job=str(job_id), slot=(model_slot or "")[:64], raw=(raw_error or "")[:4000], prompt=(prompt or "")[:4000])).scalar_one_or_none()
        return row is not None

    async def list_error_reports(self, limit=100):
        """(open complaints newest first, count of unresolved)."""
        async with self.engine.connect() as conn:
            rows = (await query(conn, """
                SELECT r.id, r.user_id, COALESCE(u.username, '') AS username, r.job_id, r.model_slot, r.raw_error, r.prompt, r.created_at
                FROM error_reports r LEFT JOIN users u ON u.user_id = r.user_id
                WHERE r.resolved_at IS NULL ORDER BY r.created_at DESC LIMIT :n""", n=max(1, min(int(limit), 200)))).mappings().all()
            total = (await query(conn, "SELECT count(*) FROM error_reports WHERE resolved_at IS NULL")).scalar_one()
        return [dict(r) for r in rows], int(total)

    async def resolve_error_report(self, admin_id, report_id):
        async with self.engine.begin() as conn:
            row = (await query(conn, "UPDATE error_reports SET resolved_at=now(), resolved_by=:a WHERE id=:id AND resolved_at IS NULL RETURNING id",
                               a=admin_id, id=int(report_id))).scalar_one_or_none()
        return row is not None

    async def admin_review_jobs(self, limit=50):
        """Generations parked for a manual decision (waited past the 30-minute window): reserved coins stay held until an admin resolves them."""
        async with self.engine.connect() as conn:
            rows = (await query(conn, """
                SELECT id, user_id, action, model_slot, LEFT(prompt, 160) AS prompt, reserved_paid + reserved_bonus AS credits, created_at
                FROM generation_jobs WHERE status='reconciliation' AND error LIKE 'needs_review%'
                ORDER BY created_at LIMIT :n""", n=max(1, min(int(limit), 200)))).mappings().all()
        return [dict(r) for r in rows]

    async def admin_settlement_errors(self, limit=20):
        """Jobs whose capture / refund did not finish (reconciliation with a settlement or refund problem)."""
        async with self.engine.connect() as conn:
            rows = (await query(conn, """
                SELECT id, user_id, status, error, charged_credits, refunded, created_at FROM generation_jobs
                WHERE status='reconciliation' OR (status='failed' AND NOT refunded) OR (status='succeeded' AND charged_credits IS NULL)
                ORDER BY created_at DESC LIMIT :n""", n=limit)).mappings().all()
        return [dict(r) for r in rows]

    async def admin_wallet_ledger_mismatches(self, limit=20):
        """wallets.balance must equal paid+bonus, and the ledger (reservations included) must add up to the balance."""
        async with self.engine.connect() as conn:
            rows = (await query(conn, """
                SELECT w.user_id, w.balance, w.paid_credits + w.bonus_credits AS parts, COALESCE(s.total, 0) AS ledger_sum
                FROM wallets w LEFT JOIN (SELECT user_id, SUM(amount) AS total FROM ledger GROUP BY user_id) s ON s.user_id=w.user_id
                WHERE w.balance <> w.paid_credits + w.bonus_credits OR w.balance <> COALESCE(s.total, 0)
                ORDER BY ABS(w.balance - COALESCE(s.total, 0)) DESC LIMIT :n""", n=limit)).mappings().all()
        return [dict(r) for r in rows]

    async def admin_spend_by_model(self, days=7):
        days = max(1, min(int(days), 90))
        async with self.engine.connect() as conn:
            rows = (await query(conn, """
                SELECT COALESCE(model, '—') AS model, COUNT(*) AS ops, COALESCE(SUM(-amount), 0) AS credits,
                       COALESCE(SUM(api_usd), 0) AS api_usd, COALESCE(SUM(api_usd) FILTER (WHERE api_usd_estimated), 0) AS api_usd_est
                FROM ledger WHERE api_usd IS NOT NULL AND created_at > now() - make_interval(days => :d)
                GROUP BY 1 ORDER BY 4 DESC LIMIT 30""", d=days)).mappings().all()
        return [dict(r) for r in rows]

    async def resolve_reconciliation(self, admin_id, job_id, action, note=""):
        """Manual decision for a disputed web job: 'refund' (return the reservation) or 'capture' (charge the stored result).
        Journaled; settles at most once (the same guards as the automatic paths). Returns 'refunded' | 'captured' | 'noop' | 'missing'."""
        if action not in ("refund", "capture"):
            raise ValueError("action must be refund or capture")
        job = await self.job_by_id(job_id)
        if job is None:
            return "missing"
        result = job.get("result") if isinstance(job.get("result"), dict) else {}
        if action == "capture" and "final" not in result:
            await self.audit(admin_id, "resolve_reconciliation", job_id, {"action": action, "outcome": "no stored result", "note": note[:200]})
            return "noop"
        if action == "refund":
            done = await self.finalize_job_failure(job, "Возврат по решению администратора", "ручной разбор")
            outcome = "refunded" if done else "noop"
        else:
            charged = await self.finalize_job_success(job, int(result["final"]), "Ручной разбор: списание", paid_only=True)
            outcome = "captured" if charged is not None else "noop"
        await self.audit(admin_id, "resolve_reconciliation", job_id, {"action": action, "outcome": outcome, "note": note[:200]})
        return outcome

    # ------------------------------------------------------------------ support requests («Нужна другая нейросеть?» / «Словарь терминов»)
    SUPPORT_STATUSES = ("new", "in_progress", "done", "rejected", "answered", "auto")
    SUPPORT_COLUMNS = ("id, user_id, kind, text, status, created_at, job_id, task_id, message_id, model_slot, cost_credits, admin_reply, replied_at, "
                       "ai_category, ai_needs_human, ai_draft, ai_replied")

    async def add_support_request(self, user_id, kind, text, *, job_id=None, task_id=None, message_id=None, model_slot=None, cost_credits=None, attachment_key=None):
        """Store a ticket from any visitor (user_id None = guest, virtual web ids included). No Telegram, no FK to users. The optional
        context (job / provider task / chat message / model / price) is filled on the SERVER from the user's own rows, never trusted from the browser."""
        async with self.engine.begin() as conn:
            rid = (await query(conn, """
                INSERT INTO support_requests(user_id, kind, text, job_id, task_id, message_id, model_slot, cost_credits)
                VALUES (:u, :k, :t, CAST(:j AS UUID), :task, :m, :slot, :cost) RETURNING id""",
                                u=user_id, k=str(kind)[:32], t=str(text)[:500], j=str(job_id) if job_id else None,
                                task=str(task_id)[:120] if task_id else None, m=str(message_id)[:40] if message_id else None,
                                slot=str(model_slot)[:64] if model_slot else None,
                                cost=int(cost_credits) if cost_credits is not None else None)).scalar_one()
            await query(conn, "INSERT INTO support_messages(request_id, author, text, attachment_key) VALUES (:r, 'user', :t, :a)", r=rid, t=str(text)[:2000], a=attachment_key)
        return rid

    async def open_job_review(self, user_id, job_id):
        """Id of this user's still-open «check the task» ticket for the job (a double click or a repeat must not open a second one), else None."""
        async with self.engine.connect() as conn:
            return (await query(conn, "SELECT id FROM support_requests WHERE user_id=:u AND job_id=CAST(:j AS UUID) AND kind='job_review' "
                                      "AND status NOT IN ('done','rejected') ORDER BY id DESC LIMIT 1", u=user_id, j=str(job_id))).scalar_one_or_none()

    async def list_support_requests(self, status=None, limit=200):
        async with self.engine.connect() as conn:
            rows = (await query(conn, f"""
                SELECT {self.SUPPORT_COLUMNS} FROM support_requests
                WHERE (CAST(:s AS TEXT) IS NULL OR status=:s) ORDER BY created_at DESC LIMIT :n""",
                                s=status, n=max(1, min(int(limit), 500)))).mappings().all()
            new = (await query(conn, "SELECT count(*) FROM support_requests WHERE status='new'")).scalar_one()
        return [dict(r) for r in rows], int(new)

    async def support_desk_queue(self, closed=False, limit=100, include_all=False):
        """Rows of the support desk: open (or, with closed=True, recently closed, or include_all=True both) tickets with the last message,
        its age in seconds and `unread` = customer messages after the last operator / AI reply."""
        statuses = (["done", "rejected", "new", "in_progress", "answered", "auto"] if include_all
                    else ["done", "rejected"] if closed else ["new", "in_progress", "answered", "auto"])
        async with self.engine.connect() as conn:
            rows = (await query(conn, """
                SELECT r.id, r.user_id, r.kind, r.channel, r.status, r.text, r.contact_hint, lm.author AS last_author, lm.text AS last_text,
                       EXTRACT(EPOCH FROM (now() - COALESCE(lm.created_at, r.created_at)))::bigint AS age_s,
                       (SELECT count(*) FROM support_messages u WHERE u.request_id=r.id AND u.author='user'
                          AND u.id > COALESCE((SELECT max(a.id) FROM support_messages a WHERE a.request_id=r.id AND a.author<>'user'), 0)) AS unread
                FROM support_requests r
                LEFT JOIN LATERAL (SELECT author, text, created_at FROM support_messages WHERE request_id=r.id ORDER BY id DESC LIMIT 1) lm ON TRUE
                WHERE r.status = ANY(:st) ORDER BY COALESCE(lm.created_at, r.created_at) DESC LIMIT :n""",
                                st=statuses, n=max(1, min(int(limit), 200)))).mappings().all()
        return [dict(r) for r in rows]

    async def support_thread(self, request_id, limit=200):
        """Read-only: the messages of one ticket (oldest first), its channel and the guest's contact hint."""
        async with self.engine.connect() as conn:
            meta = (await query(conn, "SELECT channel, contact_hint FROM support_requests WHERE id=:i", i=int(request_id))).mappings().one_or_none()
            rows = (await query(conn, "SELECT id, author, text, source, created_at, (attachment_key IS NOT NULL) AS has_attachment FROM support_messages WHERE request_id=:i ORDER BY id LIMIT :n",
                                i=int(request_id), n=max(1, min(int(limit), 400)))).mappings().all()
        return {"channel": meta["channel"] if meta else "ticket", "contact": (meta["contact_hint"] or "") if meta else "",
                "messages": [{"id": int(m["id"]), "author": m["author"], "text": m["text"], "source": m["source"], "at": m["created_at"].isoformat(),
                              "has_attachment": bool(m["has_attachment"])} for m in rows]}

    async def last_receipt_email(self, user_id):
        """Read-only: the e-mail the user last typed in the top-up modal (prefill), None if never."""
        async with self.engine.connect() as conn:
            return (await query(conn, "SELECT receipt_email FROM payment_intents WHERE user_id=:u AND receipt_email IS NOT NULL "
                                      "ORDER BY created_at DESC LIMIT 1", u=int(user_id))).scalar_one_or_none()

    async def user_email(self, user_id):
        """Read-only: the account's e-mail (email / google identity), None when it has none."""
        async with self.engine.connect() as conn:
            return (await query(conn, "SELECT provider_subject FROM auth_identities WHERE user_id=:u AND provider IN ('email','google') "
                                      "ORDER BY provider LIMIT 1", u=int(user_id))).scalar_one_or_none()

    async def user_recent_jobs(self, user_id, limit=8):
        """Read-only: the account's latest generations (support context)."""
        async with self.engine.connect() as conn:
            rows = (await query(conn, "SELECT id, model_slot, status, error, created_at, charged_credits, refunded, "
                                      "COALESCE(reserved_paid,0)+COALESCE(reserved_bonus,0) AS reserved FROM generation_jobs WHERE user_id=:u "
                                      "ORDER BY created_at DESC LIMIT :n", u=int(user_id), n=max(1, min(int(limit), 20)))).mappings().all()
        return [dict(r) for r in rows]

    async def get_support_request(self, request_id):
        async with self.engine.connect() as conn:
            row = (await query(conn, f"SELECT {self.SUPPORT_COLUMNS} FROM support_requests WHERE id=:i", i=int(request_id))).mappings().one_or_none()
        return dict(row) if row else None

    async def set_support_status(self, request_id, status):
        if status not in self.SUPPORT_STATUSES:
            raise ValueError("bad status")
        async with self.engine.begin() as conn:
            return (await query(conn, "UPDATE support_requests SET status=CAST(:s AS varchar), resolved_at=CASE WHEN CAST(:s AS varchar) IN ('done','rejected') THEN now() ELSE resolved_at END "
                                      "WHERE id=:i RETURNING id", s=status, i=int(request_id))).scalar_one_or_none() is not None

    async def add_support_reply(self, request_id, author, text, status, admin_id=None, *, group_reply=None):
        """Append an admin / AI reply to the ticket thread and set the ticket status. Returns the ticket owner's user_id (None for a guest)
        or False when the ticket does not exist. For an 'ai' reply the status flips only while the ticket is still unanswered."""
        if author not in ("admin", "ai") or status not in self.SUPPORT_STATUSES:
            raise ValueError("bad reply")
        async with self.engine.begin() as conn:
            row = (await query(conn, "SELECT user_id, status, ai_replied, ai_needs_human FROM support_requests WHERE id=:i FOR UPDATE", i=int(request_id))).mappings().one_or_none()
            if row is None:
                return False
            if author == "ai" and (row["ai_replied"] or row["ai_needs_human"] or row["status"] != "new"):
                return False
            if group_reply is not None:
                if author != "admin" or row["status"] in ("done", "rejected") or admin_id is None:
                    return False
                chat, parent, message = map(int, group_reply)
                accepted = (await query(conn, """
                    INSERT INTO support_group_replies(chat_id, message_id, request_id, admin_id)
                    SELECT :chat, :message, :rid, :admin
                    WHERE EXISTS(SELECT 1 FROM support_group_cards
                                 WHERE request_id=:rid AND chat_id=:chat AND message_id=:parent AND sent_at IS NOT NULL)
                    ON CONFLICT (chat_id, message_id) DO NOTHING RETURNING message_id
                    """, chat=chat, message=message, rid=int(request_id), admin=int(admin_id), parent=parent)).scalar_one_or_none()
                if accepted is None:
                    return False
            await query(conn, "INSERT INTO support_messages(request_id, author, text, source) VALUES (:r, :a, :t, :src)", r=int(request_id), a=author,
                        t=str(text)[:2000], src="telegram" if group_reply is not None else "web")
            await query(conn, """UPDATE support_requests SET status=:s, admin_reply=:t, replied_at=now(), replied_by=:adm, ai_draft=NULL,
                                 last_message_at=now(), ai_replied=(ai_replied OR :ai) WHERE id=:i""", s=status, t=str(text)[:2000], adm=admin_id, ai=author == "ai", i=int(request_id))
            return row["user_id"]

    async def add_user_support_message(self, request_id, user_id, text, *, attachment_key=None):
        """The ticket owner writes into their own open thread; the ticket goes back to «new» for the admins.
        'ok' | 'missing' (not this user's ticket) | 'closed' (done / rejected) | 'full' (thread cap)."""
        async with self.engine.begin() as conn:
            row = (await query(conn, "SELECT status FROM support_requests WHERE id=:i AND user_id=:u FOR UPDATE", i=int(request_id), u=user_id)).mappings().one_or_none()
            if row is None:
                return "missing"
            if row["status"] in ("done", "rejected"):
                return "closed"
            if (await query(conn, "SELECT count(*) FROM support_messages WHERE request_id=:i", i=int(request_id))).scalar_one() >= 60:
                return "full"
            await query(conn, "INSERT INTO support_messages(request_id, author, text, attachment_key) VALUES (:r, 'user', :t, :a)", r=int(request_id), t=str(text)[:2000], a=attachment_key)
            await query(conn, "UPDATE support_requests SET status='new', resolved_at=NULL, ai_needs_human=TRUE WHERE id=:i", i=int(request_id))
            return "ok"

    async def save_ai_triage(self, request_id, category, needs_human, draft):
        async with self.engine.begin() as conn:
            await query(conn, "UPDATE support_requests SET ai_category=:c, ai_needs_human=(COALESCE(ai_needs_human,FALSE) OR :h), ai_draft=:d WHERE id=:i",
                        c=str(category)[:16], h=bool(needs_human), d=(str(draft)[:2000] if draft else None), i=int(request_id))

    async def delete_support_request(self, request_id, *, removed_attachments=None):
        """Permanent delete of a resolved / rejected / spam ticket: 'deleted' | 'forbidden' (still open) | 'missing'."""
        async with self.engine.begin() as conn:
            row = (await query(conn, "SELECT status, ai_category FROM support_requests WHERE id=:i FOR UPDATE", i=int(request_id))).mappings().one_or_none()
            if row is None:
                return "missing"
            if row["status"] not in ("done", "rejected") and row["ai_category"] != "spam":
                return "forbidden"
            if removed_attachments is not None:
                rows = (await query(conn, "SELECT attachment_key FROM support_messages WHERE request_id=:i AND attachment_key IS NOT NULL", i=int(request_id))).scalars().all()
                removed_attachments.extend(rows)
            await query(conn, "DELETE FROM support_requests WHERE id=:i", i=int(request_id))
        return "deleted"

    async def user_support_threads(self, user_id, limit=20):
        """The account's own tickets with their replies (user / admin / AI), newest first. Internal drafts and AI triage are never exposed."""
        async with self.engine.connect() as conn:
            rows = (await query(conn, "SELECT id, kind, status, created_at FROM support_requests WHERE user_id=:u ORDER BY id DESC LIMIT :n",
                                u=user_id, n=max(1, min(int(limit), 50)))).mappings().all()
            ids = [int(r["id"]) for r in rows]
            msgs = (await query(conn, "SELECT request_id, author, text, created_at FROM support_messages WHERE request_id = ANY(:ids) ORDER BY id",
                                ids=ids)).mappings().all() if ids else []
        threads = {i: [] for i in ids}
        for m in msgs:
            threads[int(m["request_id"])].append({"author": "support" if m["author"] == "admin" else m["author"], "text": m["text"], "at": m["created_at"].isoformat()})
        return [{"id": int(r["id"]), "kind": r["kind"], "status": r["status"], "created_at": r["created_at"].isoformat(),
                 "messages": threads[int(r["id"])]} for r in rows]

    # ------------------------------------------------------------------ live support chat (channel='chat' threads of support_requests)
    CHAT_CAP = 400   # messages per thread; the next message opens a fresh thread (the reader merges all of the owner's chat threads)

    @staticmethod
    def _chat_owner(user_id, visitor_hash):
        """SQL fragment + params selecting the chat threads of ONE owner: an account, or a not-yet-signed-in visitor."""
        if user_id is not None:
            return "r.user_id=:owner", {"owner": int(user_id)}
        if visitor_hash:
            return "r.user_id IS NULL AND r.visitor_hash=:owner", {"owner": str(visitor_hash)}
        raise ValueError("no owner")

    async def chat_send(self, text, *, user_id=None, visitor_hash=None, contact=None):
        """The owner writes into their chat. Reopens a closed thread. Returns (request_id, message_id, first_message)."""
        where, params = self._chat_owner(user_id, visitor_hash)
        async with self.engine.begin() as conn:
            row = (await query(conn, f"""SELECT r.id, (SELECT count(*) FROM support_messages WHERE request_id=r.id) AS n
                                         FROM support_requests r WHERE r.channel='chat' AND {where} ORDER BY r.id DESC LIMIT 1 FOR UPDATE""",
                               **params)).mappings().one_or_none()
            first = row is None
            if row is None or int(row["n"]) >= self.CHAT_CAP:
                rid = (await query(conn, """INSERT INTO support_requests(user_id, kind, text, channel, visitor_hash, ai_needs_human, last_message_at)
                                            VALUES (:u, 'chat', :t, 'chat', :v, TRUE, now()) RETURNING id""",
                                   u=int(user_id) if user_id is not None else None, t=str(text)[:500],
                                   v=None if user_id is not None else str(visitor_hash))).scalar_one()
            else:
                rid = int(row["id"])
                await query(conn, "UPDATE support_requests SET status='new', resolved_at=NULL, ai_needs_human=TRUE, last_message_at=now() WHERE id=:i", i=rid)
            if contact:
                await query(conn, "UPDATE support_requests SET contact_hint=:c WHERE id=:i", c=str(contact)[:120], i=rid)
            mid = (await query(conn, "INSERT INTO support_messages(request_id, author, text, source) VALUES (:r, 'user', :t, 'web') RETURNING id",
                               r=rid, t=str(text)[:2000])).scalar_one()
        return int(rid), int(mid), first

    async def chat_messages(self, *, user_id=None, visitor_hash=None, after=0, limit=100):
        """All chat messages of the owner (every chat thread, oldest first): the last `limit`, or those after id `after`."""
        where, params = self._chat_owner(user_id, visitor_hash)
        limit = max(1, min(int(limit), 200))
        async with self.engine.connect() as conn:
            if after:
                rows = (await query(conn, f"""SELECT m.id, m.author, m.text, m.source, m.created_at FROM support_messages m JOIN support_requests r ON r.id=m.request_id
                                              WHERE r.channel='chat' AND {where} AND m.id>:after ORDER BY m.id LIMIT :n""", after=int(after), n=limit, **params)).mappings().all()
            else:
                rows = list(reversed((await query(conn, f"""SELECT m.id, m.author, m.text, m.source, m.created_at FROM support_messages m JOIN support_requests r ON r.id=m.request_id
                                              WHERE r.channel='chat' AND {where} ORDER BY m.id DESC LIMIT :n""", n=limit, **params)).mappings().all()))
            meta = (await query(conn, f"""SELECT r.status, r.contact_hint FROM support_requests r WHERE r.channel='chat' AND {where} ORDER BY r.id DESC LIMIT 1""",
                                **params)).mappings().one_or_none()
        return {"status": meta["status"] if meta else None, "contact": (meta["contact_hint"] or "") if meta else "",
                "messages": [{"id": int(m["id"]), "author": "support" if m["author"] == "admin" else m["author"], "text": m["text"],
                              "source": m["source"], "at": m["created_at"].isoformat()} for m in rows]}

    async def chat_unread(self, *, user_id=None, visitor_hash=None):
        """Operator / AI messages the owner has not seen yet, across all their chat threads."""
        where, params = self._chat_owner(user_id, visitor_hash)
        async with self.engine.connect() as conn:
            return int((await query(conn, f"""SELECT count(*) FROM support_messages m JOIN support_requests r ON r.id=m.request_id
                                              WHERE r.channel='chat' AND {where} AND m.author IN ('admin','ai') AND m.id>r.user_read_msg_id""", **params)).scalar_one())

    async def chat_mark_read(self, *, user_id=None, visitor_hash=None):
        where, params = self._chat_owner(user_id, visitor_hash)
        async with self.engine.begin() as conn:
            await query(conn, f"""UPDATE support_requests r SET user_read_msg_id=COALESCE((SELECT max(id) FROM support_messages WHERE request_id=r.id), 0)
                                  WHERE r.channel='chat' AND {where}""", **params)

    async def claim_visitor_chats(self, visitor_hash, user_id):
        """A visitor signed in: their pre-login chat threads (used within the last 2 hours; older ones stay unclaimed, so a shared computer does not leak them) now belong to the account (the visitor hash is cleared). Returns the number moved."""
        if not visitor_hash or user_id is None:
            return 0
        async with self.engine.begin() as conn:
            return (await query(conn, "UPDATE support_requests SET user_id=:u, visitor_hash=NULL WHERE channel='chat' AND user_id IS NULL AND visitor_hash=:v AND COALESCE(last_message_at, created_at) >= now() - interval '2 hours'",
                                u=int(user_id), v=str(visitor_hash))).rowcount or 0

    async def support_attachments(self, request_id):
        """Admin-only callers: resolve screenshots through the ticket, never a client-provided path."""
        async with self.engine.connect() as conn:
            rows = (await query(conn, "SELECT id, attachment_key, created_at FROM support_messages WHERE request_id=:r AND attachment_key IS NOT NULL ORDER BY id",
                                r=int(request_id))).mappings().all()
        return [dict(row) for row in rows]

    async def request_support_operator(self, request_id, user_id=None, *, reopen=False):
        """A human is required; the AI must not answer after this flag is set."""
        async with self.engine.begin() as conn:
            return (await query(conn, """
                UPDATE support_requests SET ai_needs_human=TRUE,
                    status=CASE WHEN :reopen AND status IN ('auto','answered') THEN 'new' ELSE status END,
                    resolved_at=CASE WHEN :reopen THEN NULL ELSE resolved_at END
                WHERE id=:rid AND status NOT IN ('done','rejected')
                  AND (CAST(:uid AS BIGINT) IS NULL OR user_id=:uid)
                RETURNING id
                """, rid=int(request_id), uid=user_id, reopen=bool(reopen))).scalar_one_or_none() is not None

    async def support_routing_context(self, request_id, *, financial=False, job_context=False):
        """Server-derived context for an operator. Never return credentials, provider IDs or prompts."""
        async with self.engine.connect() as conn:
            row = (await query(conn, """
                SELECT r.id, r.user_id, r.kind, r.status, r.ai_needs_human, r.ai_category, r.job_id, r.contact_hint,
                       u.username, u.telegram_id, m.id AS user_message_id, m.text,
                       (m.attachment_key IS NOT NULL) AS has_attachment
                FROM support_requests r LEFT JOIN users u ON u.user_id=r.user_id
                JOIN LATERAL (SELECT id, text, attachment_key FROM support_messages
                              WHERE request_id=r.id AND author='user' ORDER BY id DESC LIMIT 1) m ON TRUE
                WHERE r.id=:rid
                """, rid=int(request_id))).mappings().one_or_none()
            if row is None:
                return None
            result = dict(row)
            uid = result["user_id"]
            if uid is None:
                return result
            if financial:
                payment = (await query(conn, """
                    SELECT status, credits, amount_minor, currency, created_at FROM payment_intents
                    WHERE user_id=:uid ORDER BY created_at DESC LIMIT 1
                    """, uid=uid)).mappings().one_or_none()
                result["payment"] = dict(payment) if payment else None
            if job_context:
                job = (await query(conn, """
                    SELECT status, model_slot, created_at FROM generation_jobs WHERE user_id=:uid
                    ORDER BY CASE WHEN id=CAST(:job AS UUID) THEN 0 ELSE 1 END, created_at DESC LIMIT 1
                    """, uid=uid, job=str(result["job_id"]) if result["job_id"] else None)).mappings().one_or_none()
                result["job"] = dict(job) if job else None
        result["balance"] = await self.balances(uid) if uid is not None else None   # a pre-login chat visitor has no account
        return result

    async def claim_support_card(self, rid, mid, chat_id):
        """Claim one notification per ticket/user message/destination; stale failed sends can be retried."""
        async with self.engine.begin() as conn:
            return (await query(conn, """
                INSERT INTO support_group_cards(request_id,user_message_id,chat_id)
                SELECT :rid, :mid, :chat FROM support_messages m JOIN support_requests r ON r.id=m.request_id
                WHERE m.id=:mid AND m.request_id=:rid AND m.author='user'
                  AND r.status NOT IN ('done','rejected')
                ON CONFLICT (request_id,user_message_id,chat_id) DO UPDATE SET claimed_at=now()
                WHERE support_group_cards.sent_at IS NULL AND support_group_cards.claimed_at < now()-interval '5 minutes'
                RETURNING request_id
                """, rid=int(rid), mid=int(mid), chat=int(chat_id))).scalar_one_or_none() is not None

    async def finish_support_card(self, rid, mid, chat_id, message_id):
        async with self.engine.begin() as conn:
            await query(conn, """
                UPDATE support_group_cards SET message_id=:message, sent_at=now()
                WHERE request_id=:rid AND user_message_id=:mid AND chat_id=:chat AND sent_at IS NULL
                """, rid=int(rid), mid=int(mid), chat=int(chat_id), message=message_id)

    async def support_card_ticket(self, chat_id, message_id):
        async with self.engine.connect() as conn:
            return (await query(conn, """
                SELECT request_id FROM support_group_cards WHERE chat_id=:chat AND message_id=:message AND sent_at IS NOT NULL
                """, chat=int(chat_id), message=int(message_id))).scalar_one_or_none()

    async def close_support_group_ticket(self, chat_id, message_id):
        async with self.engine.begin() as conn:
            return (await query(conn, """
                UPDATE support_requests SET status='done', resolved_at=now()
                WHERE status='answered' AND id=(SELECT request_id FROM support_group_cards
                    WHERE chat_id=:chat AND message_id=:message AND sent_at IS NOT NULL)
                RETURNING id
                """, chat=int(chat_id), message=int(message_id))).scalar_one_or_none()

    async def support_chat_context(self, user_id, message_id, around=3):
        """The reported assistant message and its neighbours in the user's own dialog (admin ticket modal). [] when not found."""
        if not str(message_id or "").isdigit():
            return []
        async with self.engine.connect() as conn:
            hit = (await query(conn, "SELECT m.dialog_id, m.id FROM messages m JOIN dialogs d ON d.id=m.dialog_id WHERE m.id=:m AND d.user_id=:u",
                               m=int(message_id), u=user_id)).mappings().one_or_none()
            if hit is None:
                return []
            rows = (await query(conn, """
                (SELECT id, role, content, model_slot, created_at FROM messages WHERE dialog_id=:d AND id<=:m ORDER BY id DESC LIMIT :n)
                UNION ALL
                (SELECT id, role, content, model_slot, created_at FROM messages WHERE dialog_id=:d AND id>:m ORDER BY id LIMIT :n)
                ORDER BY id""", d=hit["dialog_id"], m=hit["id"], n=around + 1)).mappings().all()
        return [{"id": int(r["id"]), "role": r["role"], "text": (r["content"] or "")[:3000], "model": r["model_slot"] or "", "target": int(r["id"]) == int(hit["id"])} for r in rows]

    async def support_job(self, job_id):
        return await self.job_by_id(job_id) if job_id else None

    # ------------------------------------------------------------------ provider discount state (Tokenomics V2.1 promos)
    async def load_price_state(self):
        async with self.engine.connect() as conn:
            rows = (await query(conn, "SELECT model_key, base_api_usd, live_api_usd, discount_pct, promo_active FROM model_price_state")).mappings().all()
        return {r["model_key"]: dict(r) for r in rows}

    async def save_price_state(self, rows):
        """rows: [(key, base_usd, live_usd, discount_pct, promo_active)] — upsert."""
        async with self.engine.begin() as conn:
            for key, base, live, pct, active in rows:
                await query(conn, """INSERT INTO model_price_state(model_key, base_api_usd, live_api_usd, discount_pct, promo_active)
                                     VALUES (:k, :b, :l, :p, :a) ON CONFLICT (model_key) DO UPDATE
                                     SET base_api_usd=:b, live_api_usd=:l, discount_pct=:p, promo_active=:a, updated_at=now()""",
                            k=str(key)[:64], b=base, l=live, p=int(pct), a=bool(active))

    async def load_reasoning_caps(self):
        async with self.engine.connect() as conn:
            return [dict(r) for r in (await query(conn, "SELECT model_id, reasoning_supported, reasoning_off_supported FROM model_reasoning_caps")).mappings().all()]

    async def save_reasoning_caps(self, rows):
        """rows: [(model_id, reasoning_supported | None, reasoning_off_supported | None)]; a None keeps the stored verdict."""
        async with self.engine.begin() as conn:
            for model_id, supported, off in rows:
                await query(conn, """INSERT INTO model_reasoning_caps(model_id, reasoning_supported, reasoning_off_supported) VALUES (:m, :s, :o)
                                     ON CONFLICT (model_id) DO UPDATE SET reasoning_supported=COALESCE(:s, model_reasoning_caps.reasoning_supported),
                                     reasoning_off_supported=COALESCE(:o, model_reasoning_caps.reasoning_off_supported), updated_at=now()""",
                            m=str(model_id)[:120], s=supported, o=off)

    async def set_promo_active(self, model_key, active):
        async with self.engine.begin() as conn:
            return (await query(conn, "UPDATE model_price_state SET promo_active=:a, updated_at=now() WHERE model_key=:k AND discount_pct>0 RETURNING 1",
                                a=bool(active), k=str(model_key)[:64])).scalar_one_or_none() is not None

    # ------------------------------------------------------------------ admin settings + spend-limit exemptions
    async def get_settings(self, *keys):
        async with self.engine.connect() as conn:
            rows = (await query(conn, "SELECT key, value FROM app_settings WHERE key = ANY(:k)", k=list(keys))).all()
        return {k: v for k, v in rows}

    async def set_setting(self, key, value):
        async with self.engine.begin() as conn:
            await query(conn, "INSERT INTO app_settings(key, value) VALUES (:k, :v) ON CONFLICT (key) DO UPDATE SET value=:v, updated_at=now()",
                        k=str(key)[:64], v=str(value)[:20000])

    # ------------------------------------------------------------------ theme analytics (aggregated, anonymous)
    async def theme_event(self, visitor_hash, theme, event):
        """A view (once per visitor per day) or a manual switch of the colour theme. False for an unknown theme / event."""
        if theme not in THEMES or event not in ("view", "switch"):
            return False
        column = "views" if event == "view" else "switches"
        async with self.engine.begin() as conn:
            if event == "view":
                fresh = (await query(conn, "INSERT INTO theme_view_seen(day, visitor_hash, theme) VALUES (CURRENT_DATE, :v, :t) "
                                           "ON CONFLICT DO NOTHING RETURNING 1", v=visitor_hash, t=theme)).scalar_one_or_none()
                if fresh is None:
                    return True
            await query(conn, f"INSERT INTO theme_analytics(day, theme, {column}) VALUES (CURRENT_DATE, :t, 1) "
                              f"ON CONFLICT (day, theme) DO UPDATE SET {column}=theme_analytics.{column}+1", t=theme)
        return True

    async def theme_user_active(self, user_id, theme):
        """First time a signed-in account is seen under a theme: remember it; a brand-new account (< 2 days) counts as a registration."""
        if theme not in THEMES:
            return False
        async with self.engine.begin() as conn:
            fresh = (await query(conn, "INSERT INTO user_themes(user_id, theme) VALUES (:u, :t) ON CONFLICT DO NOTHING RETURNING 1",
                                 u=user_id, t=theme)).scalar_one_or_none()
            if fresh is None:
                return False
            recent = (await query(conn, "SELECT created_at > now() - interval '2 days' FROM users WHERE user_id=:u", u=user_id)).scalar_one_or_none()
            if recent:
                await query(conn, "INSERT INTO theme_analytics(day, theme, registrations) VALUES (CURRENT_DATE, :t, 1) "
                                  "ON CONFLICT (day, theme) DO UPDATE SET registrations=theme_analytics.registrations+1", t=theme)
        return True

    async def _theme_payment(self, conn, user_id, rub):
        """Attribute a successful payment to the account's theme: revenue every time, a paying user once. Never fails the payment."""
        try:
            async with conn.begin_nested():
                row = (await query(conn, "SELECT theme, paid_counted FROM user_themes WHERE user_id=:u FOR UPDATE", u=user_id)).one_or_none()
                if row is None:
                    return
                first = not row[1]
                if first:
                    await query(conn, "UPDATE user_themes SET paid_counted=TRUE WHERE user_id=:u", u=user_id)
                await query(conn, "INSERT INTO theme_analytics(day, theme, paid_users, revenue_rub) VALUES (CURRENT_DATE, :t, :p, :r) "
                                  "ON CONFLICT (day, theme) DO UPDATE SET paid_users=theme_analytics.paid_users+:p, "
                                  "revenue_rub=theme_analytics.revenue_rub+:r", t=row[0], p=1 if first else 0, r=round(float(rub), 2))
        except Exception:
            import logging
            logging.getLogger(__name__).warning("theme payment attribution failed")

    async def theme_stats(self, days=30):
        days = max(1, min(int(days), 365))
        async with self.engine.connect() as conn:
            rows = (await query(conn, "SELECT day, theme, views, switches, registrations, paid_users, revenue_rub FROM theme_analytics "
                                      "WHERE day > CURRENT_DATE - CAST(:d AS INTEGER) ORDER BY day, theme", d=days)).mappings().all()
        return [dict(r) for r in rows]

    # ------------------------------------------------------------------ free watermarked trial
    async def trial_identity(self, user_id):
        """'provider:subject' of the account's real identity (Telegram, Google or Yandex), or None for an e-mail-only account."""
        async with self.engine.connect() as conn:
            rows = (await query(conn, "SELECT provider, provider_subject FROM auth_identities WHERE user_id=:u AND provider = ANY(:p)",
                                u=user_id, p=list(TRIAL_PROVIDERS))).all()
        rows = sorted(rows, key=lambda r: TRIAL_PROVIDERS.index(r[0]))
        return f"{rows[0][0]}:{rows[0][1]}"[:200] if rows else None

    async def has_paid(self, user_id):
        """True once the account made any real payment (Stars or RUB): the watermark is off for such an account."""
        async with self.engine.connect() as conn:
            return bool((await query(conn, """
                SELECT EXISTS(SELECT 1 FROM ledger WHERE user_id=:u AND charge_id IS NOT NULL AND amount > 0)
                    OR EXISTS(SELECT 1 FROM payment_intents WHERE user_id=:u AND status='paid')
            """, u=user_id)).scalar_one())

    # ------------------------------------------------------------------ competitor price benchmarks (admin pricing advisor)
    async def competitor_rows(self, keys=None, days=180):
        """Newest-first benchmark rows of the last `days` days (optionally of some model keys)."""
        sql = ("SELECT id, source, model_key, tier, unit, price_rub, price_usd_equiv, observed_at, kind, promo_flag, anomaly_flag, note "
               "FROM competitor_prices WHERE observed_at > now() - make_interval(days => :d)")
        args = {"d": int(days)}
        if keys is not None:
            sql += " AND model_key = ANY(:k)"
            args["k"] = list(keys)
        async with self.engine.connect() as conn:
            rows = (await query(conn, sql + " ORDER BY observed_at DESC, id DESC", **args)).mappings().all()
        return [dict(r) for r in rows]

    async def competitor_upsert(self, item):
        """Insert one observation unless the latest row of the same (source, key, tier) has the same price and is under 24 h old."""
        async with self.engine.begin() as conn:
            last = (await query(conn, "SELECT price_rub, observed_at > now() - interval '24 hours' AS fresh FROM competitor_prices "
                                      "WHERE source=:s AND model_key=:k AND tier=:t ORDER BY observed_at DESC, id DESC LIMIT 1",
                                s=item["source"], k=item["model_key"], t=item["tier"])).first()
            if last and last[1] and Decimal(str(last[0])) == Decimal(str(item["price_rub"])) and item["kind"] == "scraped":
                return False
            await query(conn, "INSERT INTO competitor_prices(source, model_key, tier, unit, price_rub, price_usd_equiv, kind, promo_flag, anomaly_flag, raw_hash, note) "
                              "VALUES (:source, :model_key, :tier, :unit, :price_rub, :price_usd_equiv, :kind, :promo_flag, :anomaly_flag, :raw_hash, :note)",
                        **item)
        return True

    async def competitor_manual_set(self, source, model_key, unit, price_rub, note=""):
        return await self.competitor_upsert({"source": source, "model_key": model_key, "tier": "std", "unit": unit, "price_rub": price_rub,
                                             "price_usd_equiv": None, "kind": "manual", "promo_flag": False, "anomaly_flag": False,
                                             "raw_hash": "", "note": str(note)[:200]})

    async def competitor_prune(self, days=120):
        async with self.engine.begin() as conn:
            await query(conn, "DELETE FROM competitor_prices WHERE kind='scraped' AND observed_at < now() - make_interval(days => :d)", d=int(days))

    async def payer_stats(self):
        """Paid RUB top-ups: distinct paying users, paid orders and the mean order in RUB (refunded / failed intents excluded)."""
        async with self.engine.connect() as conn:
            row = (await query(conn, "SELECT COUNT(DISTINCT user_id), COUNT(*), COALESCE(AVG(amount_minor), 0) / 100.0 FROM payment_intents "
                                     "WHERE status='paid' AND currency='RUB'")).first()
        return {"payers": int(row[0]), "orders": int(row[1]), "avg_order_rub": float(row[2])}

    async def has_net_deposit(self, user_id):
        """True only with at least one confirmed external payment (Stars / RUB) that is not fully refunded. The gate for paid-only
        features such as a watermark-free export: bonus and admin grants carry no charge_id, so they never count."""
        async with self.engine.connect() as conn:
            rows = (await query(conn, """
                SELECT p.amount,
                       i.provider, i.note, i.refunded_at, i.refund_events, i.amount_minor,
                       EXISTS(SELECT 1 FROM ledger x WHERE x.refund_charge_id = 'refund:' || p.charge_id) AS marked,
                       (SELECT COALESCE(-SUM(r.amount), 0) FROM ledger r WHERE r.refund_charge_id IS NOT NULL AND r.amount < 0
                          AND strpos(r.reason, '(charge ' || p.charge_id || ')') > 0) AS taken
                FROM ledger p
                LEFT JOIN payment_intents i ON (i.provider = 'telegram_stars' AND i.external_id = p.charge_id)
                                            OR (i.provider = 'yookassa' AND 'yk:' || i.external_id = p.charge_id)
                WHERE p.charge_id IS NOT NULL AND p.amount > 0
                  AND p.user_id IN (SELECT user_id FROM users WHERE user_id = :u OR merged_into = :u)
            """, u=user_id)).mappings().all()
        return any(not _fully_refunded(r) for r in rows)

    TREND_PASS_HOURS = 24

    async def has_trend_pass(self, user_id, label, conn=None):
        if conn is None:
            async with self.engine.connect() as conn:
                return await self.has_trend_pass(user_id, label, conn)
        return bool((await query(conn, """
            SELECT EXISTS(SELECT 1 FROM ledger WHERE user_id=:u AND model='local/trend' AND reason=:r AND settle_state='captured'
                          AND created_at > now() - make_interval(hours => :h))
        """, u=user_id, r=label, h=self.TREND_PASS_HOURS)).scalar_one())

    async def buy_trend_pass(self, user_id, price, label):
        """Watermark-free export of one trend template for TREND_PASS_HOURS. Reserve + capture in ONE transaction (nothing to leave
        dangling, the video is rendered on the device). -> 'charged' | 'owned' (already paid, not charged again) | 'funds'."""
        async with self.engine.begin() as conn:
            await query(conn, "SELECT pg_advisory_xact_lock(CAST(:ns AS INTEGER), hashtext(:key))", ns=AI_USER_LOCK_NS + 4, key=str(user_id))
            if await self.has_trend_pass(user_id, label, conn):
                return "owned"
            split = await self._spend(conn, user_id, price, True)
            if split is None:
                return "funds"
            ledger_id = await self._reserve_row(conn, user_id, price, f"Резерв: {label}", split, 0)
            await self._capture(conn, user_id, Reservation(ledger_id, *split), price, label, 0, "local/trend", True, False)
            return "charged"

    TRIAL_TABLES = {"image": "web_trials", "music": "music_trials"}   # fixed whitelist: the table name is never built from input

    def _trial_table(self, kind):
        return self.TRIAL_TABLES["music" if kind == "music" else "image"]

    async def trial_available(self, user_id, kind="image"):
        """The account may still take the free trial of this kind: real identity, nothing claimed for it, never paid (the IP cap is checked on claim)."""
        key = await self.trial_identity(user_id)
        if key is None or await self.has_paid(user_id):
            return False
        async with self.engine.connect() as conn:
            return (await query(conn, f"""
                SELECT NOT EXISTS(SELECT 1 FROM {self._trial_table(kind)} WHERE (user_id=:u OR identity_key=:k) AND status IN ('claimed','used')
                                  AND (job_id IS NOT NULL OR updated_at > now() - interval '10 minutes'))
            """, u=user_id, k=key)).scalar_one()

    async def claim_trial(self, user_id, identity_key, ip_hash, kind="image"):
        """Atomically take the one free trial of this kind. 'ok' | 'used' (this account / identity already used it) | 'ip' (too many on this IP)."""
        table = self._trial_table(kind)
        async with self.engine.begin() as conn:
            await query(conn, "SELECT pg_advisory_xact_lock(CAST(:ns AS INTEGER), hashtext(:key))", ns=AI_USER_LOCK_NS + 5, key=f"{kind}:{identity_key}")
            blocked = (await query(conn, f"""
                SELECT 1 FROM {table} WHERE (user_id=:u OR identity_key=:k) AND status IN ('claimed','used')
                  AND (job_id IS NOT NULL OR updated_at > now() - interval '10 minutes') LIMIT 1
            """, u=user_id, k=identity_key)).scalar_one_or_none()
            if blocked:
                return "used"
            if ip_hash:
                taken = (await query(conn, f"""
                    SELECT COUNT(*) FROM {table} WHERE ip_hash=:ip AND status IN ('claimed','used')
                      AND created_at > now() - make_interval(days => :d)
                """, ip=ip_hash, d=TRIAL_IP_DAYS)).scalar_one()
                if taken >= TRIAL_IP_LIMIT:
                    return "ip"
            await query(conn, f"DELETE FROM {table} WHERE user_id=:u OR identity_key=:k", u=user_id, k=identity_key)  # only released / stale rows are left here
            await query(conn, f"INSERT INTO {table}(user_id, identity_key, ip_hash) VALUES (:u, :k, :ip)", u=user_id, k=identity_key, ip=ip_hash)
            return "ok"

    async def release_trial(self, user_id, kind="image"):
        async with self.engine.begin() as conn:
            await query(conn, f"UPDATE {self._trial_table(kind)} SET status='released', updated_at=now() WHERE user_id=:u AND status='claimed' AND job_id IS NULL", u=user_id)

    async def watermark_job(self, user_id):
        """Id (str) of the account's free-trial job whose result carries the watermark, or None (no trial, the account has paid, or it holds coins)."""
        async with self.engine.connect() as conn:
            job = (await query(conn, "SELECT job_id FROM web_trials WHERE user_id=:u AND job_id IS NOT NULL AND status IN ('claimed','used')", u=user_id)).scalar_one_or_none()
        if job is None or await self.has_paid(user_id):
            return None
        wallet = await self.balances(user_id)
        return None if wallet and int(wallet.get("balance") or 0) > 0 else str(job)   # coins on the balance also lift the owner's own watermark (free)

    async def trial_work_marked(self, job_id):
        """The job is a free-trial result whose author has not paid yet: its public / shared copy keeps the watermark."""
        async with self.engine.connect() as conn:
            owner = (await query(conn, "SELECT user_id FROM web_trials WHERE job_id=CAST(:j AS UUID) AND status IN ('claimed','used')", j=str(job_id))).scalar_one_or_none()
        return owner is not None and not await self.has_paid(owner)

    # ------------------------------------------------------------------ Telegram-link bonus (once per telegram id, ever)
    async def grant_link_bonus(self, user_id, telegram_id):
        """Pay TELEGRAM_LINK_BONUS (the welcome-bonus sum) for linking Telegram, exactly once per telegram_id. Returns the amount paid now, else 0."""
        async with self.engine.begin() as conn:
            fresh = (await query(conn, "INSERT INTO telegram_link_bonus(telegram_id, user_id, amount) VALUES (:t, :u, :a) ON CONFLICT DO NOTHING RETURNING 1",
                                 t=int(telegram_id), u=user_id, a=TELEGRAM_LINK_BONUS)).scalar_one_or_none()
            if fresh is None:
                return 0
            await self._grant_bonus(conn, user_id, TELEGRAM_LINK_BONUS, "Бонус за привязку Telegram", permanent=True)
            return TELEGRAM_LINK_BONUS

    async def link_bonus_taken(self, telegram_id):
        async with self.engine.connect() as conn:
            return (await query(conn, "SELECT 1 FROM telegram_link_bonus WHERE telegram_id=:t", t=int(telegram_id))).scalar_one_or_none() is not None

    async def exempt_user(self, user_id, admin_id=None, on=True):
        async with self.engine.begin() as conn:
            if on:
                await query(conn, "INSERT INTO spend_limit_exempt(user_id, created_by) VALUES (:u, :a) ON CONFLICT DO NOTHING", u=user_id, a=admin_id)
            else:
                await query(conn, "DELETE FROM spend_limit_exempt WHERE user_id=:u", u=user_id)

    async def user_topup_rub(self, user_id, star_rub=None):
        """Net successful top-ups in roubles: paid RUB invoices plus Telegram Stars (x star_rub; default 0.013 x CBR, the same rate
        as every other report). Refunded Stars carry a negative `stars` ledger row and are subtracted: a refunded top-up counts for nothing."""
        star_rub = pricing.star_rub_rate(cbr_rate.last_known()) if star_rub is None else star_rub
        async with self.engine.connect() as conn:
            rub = (await query(conn, "SELECT COALESCE(SUM(amount_minor), 0) FROM payment_intents WHERE user_id=:u AND status='paid' AND currency='RUB'", u=user_id)).scalar_one()
            stars = (await query(conn, "SELECT COALESCE(SUM(stars), 0) FROM ledger WHERE user_id=:u AND stars IS NOT NULL AND stars != 0 "
                                       "AND (charge_id IS NOT NULL OR refund_charge_id IS NOT NULL)", u=user_id)).scalar_one()
        return max(0.0, float(rub) / 100 + float(stars) * float(star_rub))

    async def limit_exempt(self, user_id, threshold_rub=499, star_rub=None):
        """True when the hourly spend cap does not apply: an explicit exemption or a total of successful top-ups >= threshold."""
        async with self.engine.connect() as conn:
            if (await query(conn, "SELECT 1 FROM spend_limit_exempt WHERE user_id=:u", u=user_id)).scalar_one_or_none():
                return True
        return threshold_rub > 0 and await self.user_topup_rub(user_id, star_rub) >= threshold_rub

    # ------------------------------------------------------------------ provider cost / daily report / alert latches
    async def fallback_stats(self, hours=24):
        """Jobs served by a fallback link in the last `hours`: {total, by_provider: {provider: n}}."""
        async with self.engine.begin() as conn:
            rows = (await query(conn, "SELECT COALESCE(provider_used, '?') AS p, COUNT(*) AS n FROM generation_jobs "
                                      "WHERE provider_fallback AND updated_at > now() - make_interval(hours => :h) GROUP BY 1", h=int(hours))).all()
        by = {r[0]: int(r[1]) for r in rows}
        return {"total": sum(by.values()), "by_provider": by}

    async def day_totals(self, start, end):
        """Between two timestamps: top-ups (credits, stars), coins spent, provider USD (real and estimated) split by model."""
        async with self.engine.connect() as conn:
            top = (await query(conn, "SELECT COALESCE(SUM(amount),0), COALESCE(SUM(stars),0) FROM ledger WHERE amount>0 AND stars>0 AND created_at>=:a AND created_at<:b", a=start, b=end)).one()
            spent = (await query(conn, "SELECT COALESCE(-SUM(amount),0) FROM ledger WHERE amount<0 AND settle_state IS DISTINCT FROM 'refunded' AND settle_state IS DISTINCT FROM 'reserved' "
                                       "AND reason NOT LIKE 'Сгорание%' AND reason NOT LIKE 'Отзыв%' AND created_at>=:a AND created_at<:b", a=start, b=end)).scalar_one()
            models = (await query(conn, "SELECT COALESCE(model,'—'), COALESCE(SUM(api_usd),0), COALESCE(SUM(api_usd) FILTER (WHERE api_usd_estimated),0) FROM ledger "
                                        "WHERE api_usd IS NOT NULL AND created_at>=:a AND created_at<:b GROUP BY 1", a=start, b=end)).all()
        return {"topup_credits": int(top[0]), "topup_stars": int(top[1]), "spent_credits": int(spent), **await self.yookassa_day_sums(start, end),
                "models": [(m, float(u), float(e)) for m, u, e in models]}

    async def margin_audit(self, start, end, usd_rub, *, only_anomalies=False):
        """Read-only snapshot: successful settled web jobs + standalone captures.
        Jobs use completion/last-update time; standalone entries have only the
        reservation timestamp. The ledger row already contains the final charge.
        Free trials have no ledger entry; their provider costs stay on the job.
        Do not join by user_id: an account merge moves jobs, not their ledger.
        """
        from margin_watchdog import MarginAudit

        audit = MarginAudit(usd_rub, only_anomalies=only_anomalies)
        stmt = text("""
            WITH job_captures AS (
                SELECT DISTINCT ON (l.id)
                       j.id AS job_id, l.id AS ledger_id, j.user_id, j.source,
                       COALESCE(l.model, j.actual_model, j.model_slot) AS model,
                       COALESCE(l.provider_used, j.provider_used) AS provider_used,
                       -l.amount AS credits_charged,
                       COALESCE(l.api_usd, j.api_usd) AS api_usd,
                       CASE WHEN l.api_usd IS NOT NULL THEN l.api_usd_estimated
                            ELSE j.api_usd_estimated END AS api_usd_estimated,
                       j.created_at, j.updated_at AS observed_at,
                       (j.charged_credits IS DISTINCT FROM -l.amount) AS settlement_mismatch
                FROM generation_jobs j JOIN ledger l ON l.id=j.reservation_ledger_id
                WHERE j.status='succeeded' AND NOT j.refunded AND j.charged_credits IS NOT NULL
                  AND l.settle_state='captured' AND l.amount<0
                  AND j.updated_at>=:start AND j.updated_at<:end
                ORDER BY l.id, j.updated_at DESC, j.id DESC
            ), settled AS (
                SELECT * FROM job_captures
                UNION ALL
                SELECT j.id, NULL::bigint, j.user_id, j.source,
                       COALESCE(j.actual_model, j.model_slot), j.provider_used,
                       j.charged_credits, j.api_usd, j.api_usd_estimated,
                       j.created_at, j.updated_at, FALSE
                FROM generation_jobs j
                WHERE j.status='succeeded' AND NOT j.refunded
                  AND j.reservation_ledger_id IS NULL AND j.charged_credits=0
                  AND j.updated_at>=:start AND j.updated_at<:end
                UNION ALL
                SELECT NULL::uuid, l.id, l.user_id, 'ledger',
                       l.model, l.provider_used, -l.amount, l.api_usd, l.api_usd_estimated,
                       l.created_at, l.created_at, FALSE
                FROM ledger l
                WHERE l.settle_state='captured' AND l.amount<0
                  AND l.created_at>=:start AND l.created_at<:end
                  AND NOT EXISTS (
                      SELECT 1 FROM generation_jobs j WHERE j.reservation_ledger_id=l.id
                  )
            )
            SELECT * FROM settled
            ORDER BY observed_at DESC, job_id DESC NULLS LAST, ledger_id DESC NULLS LAST
        """)
        async with self.engine.connect() as conn:
            async with conn.stream(stmt, {"start": start, "end": end}) as result:
                async for row in result.mappings():
                    audit.add(row)
        return audit.payload()

    async def finance_rows(self, start, end):
        """Per Moscow day and provider model: provider USD (real + estimated) and coins spent, for the admin charts."""
        async with self.engine.connect() as conn:
            rows = (await query(conn, """
                SELECT (created_at AT TIME ZONE 'Europe/Moscow')::date AS d, COALESCE(model, '—') AS model,
                       COALESCE(SUM(api_usd), 0) AS usd,
                       COALESCE(-SUM(amount) FILTER (WHERE amount < 0 AND settle_state IS DISTINCT FROM 'refunded' AND settle_state IS DISTINCT FROM 'reserved'
                                                       AND reason NOT LIKE 'Сгорание%' AND reason NOT LIKE 'Отзыв%'), 0) AS credits
                FROM ledger WHERE created_at >= :a AND created_at < :b AND (api_usd IS NOT NULL OR amount < 0)
                GROUP BY 1, 2 ORDER BY 1
            """, a=start, b=end)).all()
        return [(r[0], r[1], float(r[2]), int(r[3])) for r in rows]

    async def claim_daily_alert(self, day, kind):
        """True exactly once per (day, kind): the latch that stops repeated alerts / summaries within the same day."""
        async with self.engine.begin() as conn:
            return (await query(conn, "INSERT INTO daily_alerts(day, kind) VALUES (:d, :k) ON CONFLICT DO NOTHING RETURNING 1", d=day, k=kind)).scalar_one_or_none() is not None

    async def release_daily_alert(self, day, kind):
        """Undo claim_daily_alert when the message could not be delivered, so the next cycle tries again instead of staying silent for the day."""
        async with self.engine.begin() as conn:
            await query(conn, "DELETE FROM daily_alerts WHERE day=:d AND kind=:k", d=day, k=kind)

    async def effective_cap(self, user_id, default):
        """Hourly spend cap of this user in coins (0 = unlimited): the admin-set base limit, lifted for admins, exempted users,
        everybody when the switch is off, and accounts whose successful top-ups reached the threshold (499 RUB by default)."""
        if default <= 0:
            return 0
        conf = await self.get_settings("limit_disabled", "hourly_limit", "limit_topup_rub")
        if conf.get("limit_disabled") == "1":
            return 0
        try:
            base = int(conf.get("hourly_limit") or default)
        except ValueError:
            base = default
        try:
            threshold = float(conf.get("limit_topup_rub") or 499)
        except ValueError:
            threshold = 499.0
        ids = {int(x) for x in os.getenv("ADMIN_IDS", os.getenv("ADMIN_ID", "")).replace(";", ",").split(",") if x.strip().lstrip("-").isdigit()}
        if user_id in ids:
            return 0
        try:
            tid = await self.account_telegram_id(user_id)
        except Exception:
            tid = None
        if tid is not None and int(tid) in ids:
            return 0
        return 0 if await self.limit_exempt(user_id, threshold, float(pricing.star_rub_rate(await cbr_rate.get_usd_rub()))) else base

    # ------------------------------------------------------------------ user publications in Trends
    async def list_user_publications(self, limit=200):
        """Approved user works (with the author) for the unified Trends feed and the admin tab."""
        async with self.engine.connect() as conn:
            rows = (await query(conn, f"SELECT {self.SHARE_COLUMNS}, user_id FROM generation_jobs WHERE trend_status='approved' AND hidden_at IS NULL "
                                      f"AND {self.MEDIA_ACTIONS_SQL} ORDER BY created_at DESC, id DESC LIMIT :lim", lim=max(1, min(int(limit), 500)))).mappings().all()
        return [dict(r) for r in rows]

    async def unpublish_trend(self, generation_id, user_id=None, reject=False):
        """approved -> none (the author takes the work down) or -> rejected (an admin removes it for good). True when something changed."""
        import uuid
        try:
            uuid.UUID(str(generation_id))
        except ValueError:
            return False
        async with self.engine.begin() as conn:
            row = (await query(conn, "UPDATE generation_jobs SET trend_status=:s WHERE id=CAST(:i AS UUID) AND trend_status='approved' AND (CAST(:u AS BIGINT) IS NULL OR user_id=:u) RETURNING id",
                               s="rejected" if reject else "none", i=str(generation_id), u=user_id)).scalar_one_or_none()
        return row is not None

    async def scrub_job_inputs(self, job_id):
        """The input photos of a finished job are deleted from storage: forget their keys in the job row too."""
        async with self.engine.begin() as conn:
            await query(conn, "UPDATE generation_jobs SET params = params - 'inputs' - 'refs' WHERE id=CAST(:i AS UUID) AND (params ? 'inputs' OR params ? 'refs') AND status IN ('succeeded','failed')", i=str(job_id))

    async def telegram_challenge_pending(self, code_hmac):
        """Is there a live, unconfirmed website challenge for this code? (lets the bot recognise a bare 6-digit message)"""
        async with self.engine.connect() as conn:
            return (await query(conn, "SELECT 1 FROM auth_challenges WHERE code_hmac=:c AND kind IN ('telegram_login','telegram_link') AND consumed_at IS NULL "
                                      "AND telegram_id IS NULL AND expires_at > now() LIMIT 1", c=code_hmac)).scalar_one_or_none() is not None
