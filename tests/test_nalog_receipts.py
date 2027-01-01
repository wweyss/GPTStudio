"""Self-employed (422-FZ) receipts: FNS client contract, issue/retry/mail/cancel state machine, webhook wiring, history link, daily report.
Everything is mocked: no network, no database (the SQL itself is covered by the PostgreSQL suite on a disposable DB)."""
import datetime as dt
import unittest
from unittest import mock

import daily_reports
import nalog_receipts as nr
import web_platform as wp
from test_checkout import CheckoutTests, Gateway


class ReceiptDB:
    """In-memory twin of the Database.receipt_* methods (same state machine)."""

    def __init__(self, *, email="buyer@example.com"):
        self.row = {"id": "i1", "user_id": 7, "credits": 5000, "amount_minor": 50000, "paid_at": dt.datetime(2026, 12, 24, 9, tzinfo=dt.timezone.utc),
                    "provider": "yookassa", "currency": "RUB", "status": "paid", "external_id": "pay-1", "receipt_status": None, "receipt_uuid": None,
                    "receipt_url": None, "receipt_attempts": 0, "receipt_next_at": None, "receipt_emailed_at": None, "receipt_email": None, "refunded": 0}
        self.now, self.email = 0, email

    async def user_email(self, uid):
        return self.email

    async def receipt_enqueue(self, iid):
        r = self.row
        if r["status"] == "paid" and r["receipt_status"] is None:
            r["receipt_status"] = "pending"
            return True
        return False

    def _due(self):
        r = self.row
        free = r["receipt_next_at"] is None or r["receipt_next_at"] <= self.now
        late = r["receipt_email"] is not None and r["receipt_attempts"] < 8
        return free and (r["receipt_status"] == "pending" or (r["receipt_status"] == "issued" and r["receipt_emailed_at"] is None and (r["receipt_next_at"] is not None or late)))

    async def receipt_claim(self, iid, lease):
        r = self.row
        if r["receipt_status"] == "pending" and r["receipt_uuid"] is None and r["refunded"] >= r["amount_minor"]:
            r["receipt_status"] = "cancelled"
        if not self._due():
            return None
        self.row["receipt_attempts"] += 1
        self.row["receipt_next_at"] = self.now + lease
        return dict(self.row)

    async def receipt_due(self, limit=20):
        return [self.row["id"]] if self._due() else []

    async def receipt_issued(self, iid, rid, url):
        self.row.update(receipt_status="issued", receipt_uuid=rid, receipt_url=url, receipt_next_at=self.now + 120)

    async def receipt_retry(self, iid, delay, max_attempts):
        if self.row["receipt_attempts"] >= max_attempts:
            self.row.update(receipt_status="failed", receipt_next_at=None)
            return True
        self.row["receipt_next_at"] = self.now + delay
        return False

    async def receipt_fail(self, iid):
        self.row.update(receipt_status="failed", receipt_next_at=None)

    async def receipt_mail_done(self, iid, sent):
        self.row["receipt_next_at"] = None
        if sent:
            self.row["receipt_emailed_at"] = self.now

    async def receipt_mail_retry(self, iid, delay, max_attempts):
        self.row["receipt_next_at"] = None if self.row["receipt_attempts"] >= max_attempts else self.now + delay

    async def receipt_cancel_target(self, payment_id):
        r = self.row
        if r["external_id"] == payment_id and r["refunded"] >= r["amount_minor"] and r["receipt_status"] == "issued":
            return {"id": r["id"], "receipt_uuid": r["receipt_uuid"], "paid_at": r["paid_at"]}
        return None

    async def receipt_cancelled(self, iid):
        self.row["receipt_status"] = "cancelled"


class FakeClient:
    inn, configured = "123456789012", True

    def __init__(self, *errors):
        self.errors, self.created, self.cancelled = list(errors), [], []

    async def create_receipt(self, amount, name, when=None):
        if self.errors:
            raise self.errors.pop(0)
        self.created.append((amount, name))
        return "uuid-1", f"https://lknpd.nalog.ru/api/v1/receipt/{self.inn}/uuid-1/print"

    async def cancel_receipt(self, rid, reason, when=None):
        if self.errors:
            raise self.errors.pop(0)
        self.cancelled.append((rid, reason))


def make(client=None, **kw):
    db, mails, alerts = ReceiptDB(**kw), [], []

    async def mail(to, url, rub):
        assert db.row["receipt_uuid"] and db.row["receipt_url"] == url   # the receipt id is persisted before the e-mail goes out
        mails.append((to, url, rub))

    async def alert(text):
        alerts.append(text)
    return db, nr.Receipts(db, client or FakeClient(), mail, alert), mails, alerts


class ReceiptFlowTests(unittest.IsolatedAsyncioTestCase):
    async def test_issue_saves_then_emails_the_official_link(self):
        db, rc, mails, alerts = make()
        self.assertTrue(await db.receipt_enqueue("i1"))
        self.assertEqual(await rc.process("i1"), "emailed")
        self.assertEqual(db.row["receipt_status"], "issued")
        self.assertEqual(rc.client.created, [(500.0, "Предоставление доступа к онлайн-сервису GPT Studio (5000 монет)")])
        self.assertEqual(mails, [("buyer@example.com", "https://lknpd.nalog.ru/api/v1/receipt/123456789012/uuid-1/print", 500.0)])
        self.assertIsNotNone(db.row["receipt_emailed_at"])
        self.assertEqual(alerts, [])

    async def test_a_second_run_never_issues_twice(self):
        db, rc, mails, _ = make()
        await db.receipt_enqueue("i1")
        await rc.process("i1")
        self.assertIsNone(await rc.process("i1"))
        self.assertEqual(await rc.run_due(), 0)
        self.assertEqual(len(rc.client.created), 1)
        self.assertEqual(len(mails), 1)

    async def test_enqueue_is_once_only_and_needs_credentials(self):
        db, rc, _, _ = make()
        self.assertTrue(await rc.enqueue("i1"))
        self.assertFalse(await rc.enqueue("i1"))   # a repeated webhook
        await rc._safe("i1")
        rc.client.configured = False
        db2, rc2, _, _ = make(FakeClient())
        rc2.client.configured = False
        self.assertFalse(await rc2.enqueue("i1"))
        self.assertIsNone(db2.row["receipt_status"])

    async def test_transient_error_backs_off_then_succeeds(self):
        db, rc, mails, _ = make(FakeClient(nr.NalogTransient("503")))
        await db.receipt_enqueue("i1")
        self.assertEqual(await rc.process("i1"), "retry")
        self.assertEqual(db.row["receipt_status"], "pending")
        self.assertEqual(db.row["receipt_next_at"], nr.BACKOFF[0])
        self.assertEqual(await rc.run_due(), 0)   # not before the backoff elapsed
        db.now = nr.BACKOFF[0] + 1
        self.assertEqual(await rc.run_due(), 1)
        self.assertEqual(db.row["receipt_status"], "issued")
        self.assertEqual(len(mails), 1)

    async def test_gives_up_after_max_attempts_and_alerts_the_admins(self):
        db, rc, _, alerts = make(FakeClient(*[nr.NalogTransient("down")] * nr.MAX_ATTEMPTS))
        await db.receipt_enqueue("i1")
        for _ in range(nr.MAX_ATTEMPTS):
            db.now += 10 ** 6
            await rc.run_due()
        self.assertEqual(db.row["receipt_status"], "failed")
        self.assertEqual(len(alerts), 1)
        self.assertIn("500.00", alerts[0])
        db.now += 10 ** 6
        self.assertEqual(await rc.run_due(), 0)

    async def test_permanent_rejection_fails_at_once(self):
        db, rc, mails, alerts = make(FakeClient(nr.NalogError("income: HTTP 400")))
        await db.receipt_enqueue("i1")
        self.assertEqual(await rc.process("i1"), "failed")
        self.assertEqual((db.row["receipt_status"], len(alerts), mails), ("failed", 1, []))

    async def test_checkout_email_is_used_and_old_issued_receipt_is_picked_up(self):
        db, rc, mails, _ = make(email=None)   # Telegram login: the account has no e-mail
        db.row.update(receipt_status="issued", receipt_uuid="u", receipt_url="https://lknpd.nalog.ru/x", receipt_attempts=1, receipt_email="typed@example.com")
        self.assertEqual(await rc.run_due(), 1)
        self.assertEqual(mails[0][0], "typed@example.com")
        self.assertIsNotNone(db.row["receipt_emailed_at"])
        self.assertEqual(await rc.run_due(), 0)

    async def test_no_email_keeps_the_link_for_the_history_only(self):
        db, rc, mails, _ = make(email=None)
        await db.receipt_enqueue("i1")
        self.assertEqual(await rc.process("i1"), "issued")
        self.assertEqual(mails, [])
        self.assertIsNone(db.row["receipt_emailed_at"])
        db.now += 10 ** 6
        self.assertEqual(await rc.run_due(), 0)
        self.assertTrue(db.row["receipt_url"])

    async def test_smtp_failure_is_retried_without_a_new_receipt(self):
        db, rc, _, _ = make()
        calls = []

        async def flaky(to, url, rub):
            calls.append(url)
            if len(calls) == 1:
                raise OSError("smtp down")
        rc.mail = flaky
        await db.receipt_enqueue("i1")
        await rc.process("i1")
        self.assertIsNone(db.row["receipt_emailed_at"])
        db.now += 10 ** 6
        await rc.run_due()
        self.assertEqual(len(rc.client.created), 1)
        self.assertEqual(len(calls), 2)
        self.assertIsNotNone(db.row["receipt_emailed_at"])

    async def test_full_refund_cancels_the_receipt_once(self):
        db, rc, _, _ = make()
        await db.receipt_enqueue("i1")
        await rc.process("i1")
        self.assertIsNone(await rc.cancel_for_payment("pay-1"))   # not refunded yet
        db.row["refunded"] = 50000
        self.assertEqual(await rc.cancel_for_payment("pay-1"), "cancelled")
        self.assertIsNone(await rc.cancel_for_payment("pay-1"))
        self.assertEqual(rc.client.cancelled, [("uuid-1", "Возврат средств")])
        self.assertEqual(db.row["receipt_status"], "cancelled")

    async def test_reconciliation_status_still_cancels_a_fully_refunded_receipt(self):
        db, rc, _, _ = make()
        await db.receipt_enqueue("i1")
        await rc.process("i1")
        db.row.update(status="reconciliation", refunded=50000)
        self.assertEqual(await rc.cancel_for_payment("pay-1"), "cancelled")

    async def test_partial_refund_keeps_the_receipt(self):
        db, rc, _, _ = make()
        await db.receipt_enqueue("i1")
        await rc.process("i1")
        db.row["refunded"] = 20000
        self.assertIsNone(await rc.cancel_for_payment("pay-1"))

    async def test_pending_receipt_is_never_issued_after_a_full_refund(self):
        db, rc, _, _ = make()
        await db.receipt_enqueue("i1")
        db.row["refunded"] = 50000
        self.assertIsNone(await rc.process("i1"))
        self.assertEqual(rc.client.created, [])
        self.assertEqual(db.row["receipt_status"], "cancelled")

    async def test_refund_during_issuing_cancels_the_new_receipt(self):
        db, rc, _, _ = make()
        await db.receipt_enqueue("i1")
        orig = rc.client.create_receipt

        async def create(*a, **k):
            out = await orig(*a, **k)
            db.row["refunded"] = 50000   # the refund webhook landed while FNS was working
            return out
        rc.client.create_receipt = create
        await rc.process("i1")
        self.assertEqual(rc.client.cancelled, [("uuid-1", "Возврат средств")])
        self.assertEqual(db.row["receipt_status"], "cancelled")

    async def test_cancel_error_propagates_so_yookassa_retries(self):
        db, rc, _, _ = make()
        await db.receipt_enqueue("i1")
        await rc.process("i1")
        db.row["refunded"] = 50000
        rc.client.errors = [nr.NalogTransient("503")]
        with self.assertRaises(nr.NalogTransient):
            await rc.cancel_for_payment("pay-1")
        self.assertEqual(db.row["receipt_status"], "issued")
        self.assertEqual(await rc.cancel_for_payment("pay-1"), "cancelled")


class ClientContractTests(unittest.IsolatedAsyncioTestCase):
    async def test_create_receipt_payload_and_print_link(self):
        c = nr.NalogClient("123456789012", "secret")
        sent = []

        async def post(path, body, *, auth=True):
            sent.append((path, body))
            if path == "/auth/lkfl":
                return 200, {"token": "T1", "refreshToken": "R1"}
            return 200, {"approvedReceiptUuid": "abc123"}
        with mock.patch.object(c, "_post", post):
            rid, url = await c.create_receipt(500, "Услуга", dt.datetime(2026, 12, 24, 9, tzinfo=dt.timezone.utc))
        self.assertEqual((rid, url), ("abc123", "https://lknpd.nalog.ru/api/v1/receipt/123456789012/abc123/print"))
        body = sent[-1][1]
        self.assertEqual(sent[0][0], "/auth/lkfl")
        self.assertEqual((body["paymentType"], body["totalAmount"], body["operationTime"]), ("WIRE", "500.00", "2026-12-24T12:00:00+03:00"))
        self.assertEqual(body["services"], [{"name": "Услуга", "amount": "500.00", "quantity": 1}])

    async def test_expired_token_is_refreshed_once(self):
        c = nr.NalogClient("123456789012", "secret")
        c._token, c._refresh = "OLD", "R1"
        seen = []

        async def post(path, body, *, auth=True):
            seen.append(path)
            if path == "/auth/token":
                c_token = {"token": "NEW", "refreshToken": "R2"}
                return 200, c_token
            return (401, {}) if c._token == "OLD" else (200, {"approvedReceiptUuid": "u1"})
        with mock.patch.object(c, "_post", post):
            rid, _ = await c.create_receipt(10, "x")
        self.assertEqual((rid, seen), ("u1", ["/income", "/auth/token", "/income"]))

    async def test_missing_credentials_and_bad_answers_are_permanent_errors(self):
        with self.assertRaises(nr.NalogError):
            await nr.NalogClient("", "").create_receipt(10, "x")
        c = nr.NalogClient("123456789012", "p")
        c._token = "T"

        async def post(path, body, *, auth=True):
            return 200, {}
        with mock.patch.object(c, "_post", post), self.assertRaises(nr.NalogError):
            await c.create_receipt(10, "x")

    def test_only_official_receipt_links_are_accepted(self):
        self.assertFalse(nr.receipt_url_ok("https://evil.example/https://lknpd.nalog.ru/"))
        self.assertFalse(nr.receipt_url_ok("http://lknpd.nalog.ru/x"))
        self.assertFalse(nr.receipt_url_ok(None))
        self.assertTrue(nr.receipt_url_ok("https://lknpd.nalog.ru/api/v1/receipt/1/2/print"))


class HistoryAndReportTests(unittest.TestCase):
    OP = {"amount": 5000, "reason": "Пополнение ЮKassa", "created_at": dt.datetime(2026, 12, 24, tzinfo=dt.timezone.utc)}

    def test_only_official_fns_links_reach_the_history(self):
        url = "https://lknpd.nalog.ru/api/v1/receipt/1/2/print"
        self.assertEqual(wp.public_operation({**self.OP, "receipt_url": url})["receipt"], url)
        for bad in (None, "", "javascript:alert(1)", "https://evil.example/x", "http://lknpd.nalog.ru/x"):
            self.assertIsNone(wp.public_operation({**self.OP, "receipt_url": bad})["receipt"])
        self.assertIsNone(wp.public_operation(self.OP)["receipt"])

    def test_daily_summary_shows_yookassa_rubles(self):
        d = {"day": "2026-12-24", "topup_stars": 0, "topup_rub": 0, "spent_credits": 10, "total_usd": 0, "openrouter_usd": 0, "fal_usd": 0,
             "estimated_usd": 0, "margin_usd": 0, "yk_rub": 1500.0, "yk_count": 3, "yk_refund_rub": 500.0}
        text = daily_reports.summary_text(d)
        self.assertIn("🏦 ЮKassa: 1500.00 ₽ (3 платежей), возвраты 500.00 ₽", text)
        self.assertNotIn("возвраты", daily_reports.summary_text({**d, "yk_refund_rub": 0}))
        self.assertIn("ЮKassa: 0.00 ₽", daily_reports.summary_text({k: v for k, v in d.items() if not k.startswith("yk_")}))


class WebhookWiringTests(CheckoutTests):
    """Reuses the checkout fixtures: the webhook asks the receipt service once per credited / repeated delivery and never for a mismatch."""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.enqueued = []

        async def enqueue(iid):
            self.enqueued.append(iid)
            return True
        self.platform.receipts = mock.Mock(enqueue=enqueue)

    async def test_succeeded_payment_queues_a_receipt_and_still_answers_fast(self):
        resp = await self.webhook()
        self.assertEqual((await resp.json())["result"], "credited")
        self.assertEqual(self.enqueued, [next(iter(self.db.intents))])

    async def test_mismatch_and_pending_never_queue_a_receipt(self):
        await self.webhook(value="1.00")
        await self.webhook(status="pending")
        self.assertEqual(self.enqueued, [])

    async def test_enqueue_failure_asks_yookassa_to_retry(self):
        async def boom(iid):
            raise RuntimeError("db")
        self.platform.receipts = mock.Mock(enqueue=boom)
        resp = await self.webhook()
        self.assertEqual(resp.status, 503)
        self.assertEqual(len(self.db.credited), 1)   # credited once; the retry re-enters via the duplicate path

    async def test_transient_cancel_error_asks_yookassa_to_retry_the_refund_webhook(self):
        async def cancel(pid):
            raise nr.NalogTransient("503")
        self.platform.receipts = mock.Mock(cancel_for_payment=cancel)

        async def get_refund(self_, rid):
            return {"id": "r1", "status": "succeeded", "payment_id": "p1", "amount": {"value": "500.00", "currency": "RUB"}}

        async def refund(payment_id, refund_id, minor):
            return {"done": True, "debited": 5000, "deficit": 0}
        self.db.refund_yookassa_payment = refund
        with mock.patch.object(wp.pg.YooKassa, "get_refund", get_refund):
            resp = await self.client.post("/api/webhooks/yookassa", json={"event": "refund.succeeded", "object": {"id": "r1"}})
        self.assertEqual(resp.status, 503)


# the inherited CheckoutTests would run twice under this module: only the wiring tests belong here
for _name in [n for n in dir(CheckoutTests) if n.startswith("test_") and n not in WebhookWiringTests.__dict__]:
    setattr(WebhookWiringTests, _name, None)
del CheckoutTests, Gateway


class ReceiptSqlShapeTests(unittest.TestCase):
    def test_mail_todo_parentheses_are_balanced(self):
        """A stray ")" made receipt_due a syntax error on PostgreSQL, so no receipt was ever issued (the loop failed every tick)."""
        from database import Database
        depth = 0
        for ch in Database._MAIL_TODO:
            depth += (ch == "(") - (ch == ")")
            self.assertGreaterEqual(depth, 0, Database._MAIL_TODO)
        self.assertEqual(depth, 0, Database._MAIL_TODO)


if __name__ == "__main__":
    unittest.main()
