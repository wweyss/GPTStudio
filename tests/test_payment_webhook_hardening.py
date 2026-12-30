import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import web_platform
from database import PaymentMismatch

IID = "11111111-1111-1111-1111-111111111111"


def platform(intent, credit=None):
    p = web_platform.WebPlatform.__new__(web_platform.WebPlatform)
    p.db = MagicMock()
    p.db.payment_intent = AsyncMock(return_value=intent)
    p.db.credit_stars_payment = credit or AsyncMock(return_value=True)
    p.db.intent_reconciliation = AsyncMock()
    p.user_notify = AsyncMock()
    return p


def intent(**kw):
    base = dict(id=IID, user_id=7, provider="yookassa", credits=1000, amount_minor=10000, currency="RUB",
                status="pending", external_id="pay-1")
    base.update(kw)
    return base


class CreditIntentTests(unittest.IsolatedAsyncioTestCase):
    async def test_matching_payment_credits(self):
        p = platform(intent())
        self.assertEqual(await p._credit_intent("yookassa", IID, "yk:pay-1", 10000, "RUB", "x", payment_id="pay-1"), "credited")

    async def test_other_payment_id_rejected(self):
        p = platform(intent())
        self.assertEqual(await p._credit_intent("yookassa", IID, "yk:pay-2", 10000, "RUB", "x", payment_id="pay-2"), "mismatch")
        p.db.credit_stars_payment.assert_not_called()

    async def test_amount_mismatch_rejected(self):
        p = platform(intent())
        self.assertEqual(await p._credit_intent("yookassa", IID, "yk:pay-1", 100, "RUB", "x", payment_id="pay-1"), "mismatch")

    async def test_closed_intent_without_binding_goes_to_reconciliation(self):
        p = platform(intent(status="failed", external_id=None), AsyncMock(side_effect=PaymentMismatch("x")))
        self.assertEqual(await p._credit_intent("yookassa", IID, "yk:pay-1", 10000, "RUB", "x", payment_id="pay-1"), "mismatch")
        p.db.intent_reconciliation.assert_awaited_once()
        p.user_notify.assert_not_called() if not web_platform.admin_ids() else None


class WebhookRateLimitTests(unittest.IsolatedAsyncioTestCase):
    async def test_foreign_ip_is_rate_limited_but_yookassa_net_is_not(self):
        p = platform(intent())
        p.guard = SimpleNamespace(ip_allowed=MagicMock(return_value=False))
        req = MagicMock()
        with patch.object(web_platform, "client_ip", return_value="203.0.113.5"), patch.dict("os.environ", {"YOOKASSA_VERIFY_IP": ""}):
            self.assertEqual((await p.yookassa_webhook(req)).status, 429)
        with patch.object(web_platform, "client_ip", return_value="185.71.76.1"), patch.dict("os.environ", {"YOOKASSA_VERIFY_IP": ""}), \
                patch.object(web_platform.pg.YooKassa, "from_env", return_value=SimpleNamespace(configured=False)):
            self.assertEqual((await p.yookassa_webhook(req)).status, 400)   # passed the limiter, stopped by config
        p.guard.ip_allowed.assert_called_once()


if __name__ == "__main__":
    unittest.main()
