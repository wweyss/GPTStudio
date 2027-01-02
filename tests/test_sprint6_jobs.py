"""Browser generations, private storage / Range and the bot-confirmed Telegram link. In-memory DB + mocked providers."""
import asyncio
import os
import tempfile
import unittest
from unittest.mock import patch
from unittest import mock
import uuid
from decimal import Decimal
from types import SimpleNamespace

import models_catalog as mc
import web_auth as wa
import web_jobs
import web_platform
import web_storage
from ai_provider import AIError
from database import Database, Reservation
from test_sprint6 import BASE, ENV, ORIGIN, FakeDB, PlatformCase, ROOT  # noqa: F401

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 64
REAL_PNG = bytes.fromhex("89504e470d0a1a0a0000000d4948445200000002000000020802000000fdd49a730000001249444154789c633cc1c5c5c0c0c0c40006000b3800e03193e22f0000000049454e44ae426082")  # uploads are decoded for real
MP4 = b"\x00\x00\x00\x18ftypmp42" + b"v" * 200


class JobDB(FakeDB):
    """In-memory model of the generation_jobs + wallet semantics (the SQL itself needs PostgreSQL)."""

    def __init__(self):
        super().__init__()
        self.wallet, self.ledger, self.by_id, self.fail_capture = {"paid": 100, "bonus": 0}, [], {}, False
        self.tg = {}            # challenge id -> dict
        self.tg_accounts, self.linked = {777: 777}, {}

    async def create_job(self, uid, job, amount, label, *, paid_only, budget=None):
        for old in self.by_id.values():
            if old["user_id"] == uid and old["request_id"] == job["request_id"]:
                return ("existing", old) if old["fingerprint"] == job["fingerprint"] else ("conflict", None)
        if sum(j["status"] in ("queued", "running", "reconciliation") for j in self.by_id.values() if j["user_id"] == uid) >= Database.MAX_ACTIVE_JOBS:
            return "busy", None
        if self.wallet["paid"] < amount:
            return "funds", None
        self.wallet["paid"] -= amount
        self.ledger.append(-amount)
        row = {**job, "user_id": uid, "status": "queued", "reservation_ledger_id": len(self.ledger), "reserved_paid": amount,
               "reserved_bonus": 0, "charged_credits": None, "refunded": False, "result": None, "error": None,
               "progress": [], "provider_task_id": None,
               "created_at": __import__("datetime").datetime.now(__import__("datetime").timezone.utc), "id": uuid.UUID(job["id"])}
        self.by_id[job["id"]] = row
        self.jobs.append(row)
        return "created", row

    async def balances(self, user_id):
        return {"paid_credits": self.wallet["paid"], "bonus_credits": self.wallet["bonus"], "balance": self.wallet["paid"] + self.wallet["bonus"]}

    async def record_funds_refusal(self, user_id, action, model_slot, need, have, prompt):
        if getattr(self, "refusal_log_fails", False):
            raise RuntimeError("log table is down")
        self.refusals = getattr(self, "refusals", []) + [dict(user_id=user_id, action=action, model_slot=model_slot, need=need, have=have, prompt=prompt)]

    async def scrub_job_inputs(self, jid):
        row = self.by_id[str(jid)]
        if row["status"] in ("failed", "succeeded"):
            for key in ("inputs", "refs"):
                row["params"].pop(key, None)

    async def claim_job(self, jid):
        row = self.by_id[str(jid)]
        if row["status"] != "queued":
            return None
        row["status"] = "running"
        return row

    async def claim_next_job(self, lane="fast"):
        for row in self.by_id.values():
            if row["status"] == "queued" and (row["params"] or {}).get("lane", "fast") == lane:
                row["status"] = "running"
                return row
        return None

    async def resume_job(self, jid):
        row = self.by_id[str(jid)]
        if row["status"] in ("running", "reconciliation") and row["charged_credits"] is None and not row["refunded"]:
            row["status"] = "queued"
            return True
        return False

    async def set_provider_task(self, jid, task_id):
        self.by_id[str(jid)]["provider_task_id"] = task_id

    async def save_progress(self, jid, progress):
        self.by_id[str(jid)]["progress"] = [dict(p) for p in progress]

    # ---- durable photo-batch subjobs (in-memory model of generation_subjobs)
    async def subjobs_init(self, jid, count):
        rows = self.__dict__.setdefault("sub", {}).setdefault(str(jid), {})
        for i in range(count):
            rows.setdefault(i, {"idx": i, "status": "pending", "storage_key": None, "mime": None, "filename": None, "api_usd": None,
                                "usd_estimated": False, "provider_request_id": None, "error": None})
        return await self.subjobs(jid)

    async def subjobs(self, jid):
        return [dict(r) for _, r in sorted(self.__dict__.setdefault("sub", {}).get(str(jid), {}).items())]

    async def subjob_start(self, jid, idx):
        row = self.sub[str(jid)][idx]
        if row["status"] != "pending":
            return False
        row["status"] = "started"
        return True

    async def subjob_done(self, jid, idx, *, key, mime, filename, api_usd=None, estimated=False, request_id=None):
        self.sub[str(jid)][idx].update(status="done", storage_key=key, mime=mime, filename=filename, api_usd=api_usd,
                                        usd_estimated=bool(estimated), provider_request_id=request_id)

    async def subjob_failed(self, jid, idx, error):
        row = self.sub[str(jid)][idx]
        if row["status"] != "done":
            row.update(status="failed", error=error)

    async def subjobs_abandon_started(self, jid):
        n = 0
        for row in self.__dict__.setdefault("sub", {}).get(str(jid), {}).values():
            if row["status"] == "started":
                row.update(status="lost", error="interrupted by restart")
                n += 1
        return n

    async def save_job_result(self, jid, result, **kw):
        self.by_id[str(jid)]["result"] = result

    async def save_user_message(self, uid, job_id, prompt, *, model_slot=None):
        self.chat = getattr(self, "chat", {})
        if (job_id, "user") in self.chat:
            return None
        self.chat[(job_id, "user")] = prompt
        return len(self.chat)

    async def save_assistant_message(self, uid, job_id, prompt, answer, *, model_slot=None, reasoning=None):
        self.chat = getattr(self, "chat", {})
        self.chat.setdefault((job_id, "user"), prompt)
        self.chat.setdefault((job_id, "assistant"), answer)

    async def finalize_job_success(self, job, final, label, *, paid_only):
        row = self.by_id[str(job["id"])]
        if self.fail_capture:
            raise RuntimeError("permission denied for table ledger")
        if row["status"] not in ("running", "reconciliation") or row["charged_credits"] is not None:
            return None
        self.wallet["paid"] += row["reserved_paid"] - final
        row["status"], row["charged_credits"] = "succeeded", final
        return final

    async def finalize_job_failure(self, job, error, label):
        row = self.by_id[str(job["id"])]
        if row["status"] in ("succeeded", "failed") or row["refunded"]:
            return False
        self.wallet["paid"] += row["reserved_paid"]
        row.update(status="failed", refunded=True, error=error)
        return True

    async def mark_reconciliation(self, jid, error=""):
        row = self.by_id[str(jid)]
        if row["status"] in ("queued", "running"):
            row["status"], row["error"] = "reconciliation", error

    async def unfinished_jobs(self):
        return [j for j in self.by_id.values() if j["status"] in ("queued", "running", "reconciliation")]

    async def account_profile(self, uid):
        return {**await super().account_profile(uid), "paid": self.wallet["paid"]}

    # ---- telegram challenges
    async def issue_telegram_challenge(self, kind, code_hmac, ip, user_id=None, **kw):
        ident = len(self.tg) + 1
        self.tg[ident] = {"kind": kind, "code": code_hmac, "user_id": user_id, "telegram_id": None, "used": False}
        return ident

    async def confirm_telegram_challenge(self, code_hmac, telegram_id):
        for row in self.tg.values():
            if row["code"] == code_hmac and not row["used"] and row["telegram_id"] is None:
                row["telegram_id"] = telegram_id
                return True
        return False

    async def take_telegram_challenge(self, ident, kind, user_id=None):
        row = self.tg.get(ident)
        if not row or row["used"] or row["kind"] != kind or (kind == "telegram_link" and row["user_id"] != user_id):
            return None
        if row["telegram_id"] is None:
            return "pending"
        row["used"] = True
        return row["telegram_id"]

    async def telegram_account(self, tid):
        return self.tg_accounts.get(tid)

    async def link_telegram(self, uid, tid):
        if tid in self.tg_accounts:
            return "conflict"
        self.tg_accounts[tid] = uid
        return "linked"

    async def merge_empty_web_account(self, uid, tid):
        return "merged" if self.wallet["paid"] == 0 and self.tg_accounts.get(tid) else "conflict"

    async def revoke_user_sessions(self, uid):
        for h, owner in list(self.sessions.items()):
            if owner == uid:
                self.revoked.add(h)


class Backend:
    def __init__(self):
        self.calls, self.error, self.data = 0, None, PNG

    def available(self):
        return True

    async def quote(self, spec):
        return SimpleNamespace(available=True, credits=7, model=spec.model, api_usd=Decimal("0.01"), live_rates=False)

    async def _out(self):
        self.calls += 1
        if self.error:
            raise self.error
        return SimpleNamespace(data=self.data, filename="x.bin", api_usd=None)

    async def image(self, *a, audio=None):
        self.image_args = a
        return await self._out()

    video = edit = image

    async def text(self, uid, spec, q, prompt):
        self.calls += 1
        return "Ответ", Decimal("0.002"), True, 3


class JobCase(PlatformCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.db = self.platform.db = JobDB()
        self.backend = Backend()
        self.storage = web_storage.ResultStorage(self.tmp.name, 1)
        self.jobs = self.platform.jobs = web_jobs.WebJobs(self.db, self.storage, self.backend)
        self.workers = [asyncio.create_task(self.jobs._worker()), asyncio.create_task(self.jobs._worker(heavy=True))]
        await self.login()
        self.csrf_value = await self.csrf()

    async def asyncTearDown(self):
        for task in self.workers:
            task.cancel()
        await super().asyncTearDown()

    def form(self, **over):
        import aiohttp
        data = {"action": "generate", "model": "flux", "prompt": "кот", "request_id": "req-" + uuid.uuid4().hex[:10], **over}
        fd = aiohttp.FormData(default_to_multipart=True)
        for k, v in data.items():
            if v is not None:
                fd.add_field(k, v)
        return fd

    async def post(self, fd, csrf=True, headers=None):
        h = {**ORIGIN, **({"X-CSRF-Token": self.csrf_value} if csrf else {}), **(headers or {})}
        return await self.client.post("/api/miniapp/generate", data=fd, headers=h)

    async def settle(self):
        await self.jobs.queue.join()
        await self.jobs.heavy_queue.join()


class GenerateTests(JobCase):
    async def test_image_ratio_is_validated_and_reaches_provider(self):
        r = await self.post(self.form(ratio="9:16"))
        self.assertEqual(r.status, 202)
        await self.settle()
        self.assertEqual(self.backend.image_args[-1], "9:16")
        for bad in ("7:3", "1:0", "9:16 ", "Auto"):
            self.assertEqual((await self.post(self.form(ratio=bad))).status, 400, bad)
        self.assertEqual((await self.post(self.form(model="wan", ratio="4:5"))).status, 400)  # video takes only 16:9 / 9:16 / 1:1
        self.assertEqual((await self.post(self.form(model="wan", ratio="auto"))).status, 400)
        self.assertEqual(self.db.wallet["paid"], 93)

    async def test_default_ratio_is_auto(self):
        await self.post(self.form())
        await self.settle()
        self.assertEqual(self.backend.image_args[-1], "auto")

    async def test_image_job_succeeds_stores_privately_and_captures_once(self):
        r = await self.post(self.form())
        self.assertEqual(r.status, 202)
        gid = (await r.json())["generation_id"]
        await self.settle()
        row = (await (await self.client.get(f"/api/miniapp/history/{gid}")).json())["item"]
        self.assertEqual((row["status"], row["credits"]), ("succeeded", 7))
        self.assertEqual(self.db.wallet["paid"], 93)
        dl = await self.client.get(f"/api/miniapp/history/{gid}/download?i=0&preview=1")
        self.assertEqual((dl.status, dl.headers["Content-Type"], await dl.read()), (200, "image/png", PNG))
        self.assertNotIn("key", str(row))
        self.assertEqual(self.db.by_id[gid]["result"]["files"][0]["key"][2], "/")

    async def test_auth_csrf_and_telegram_credentials_are_not_bypassed(self):
        self.assertEqual((await self.post(self.form(), csrf=False)).status, 403)
        self.assertEqual((await self.post(self.form(), headers={"Origin": "https://evil.io"})).status, 403)
        r = await self.post(self.form(initData="user=%7B%22id%22%3A1%7D&hash=bad"))  # bad initData must not fall back to the cookie
        self.assertEqual(r.status, 401)
        self.assertEqual(self.backend.calls, 0)
        self.assertEqual(self.db.wallet["paid"], 100)

    async def test_guest_gets_401_and_no_provider_call(self):
        self.db.sessions.clear()
        self.assertEqual((await self.post(self.form())).status, 401)
        self.assertEqual(self.backend.calls, 0)

    async def test_duplicate_request_same_job_and_changed_payload_conflicts(self):
        fd = lambda **o: self.form(request_id="same-request-1", **o)
        first = await (await self.post(fd())).json()
        again = await (await self.post(fd())).json()
        self.assertEqual(first["generation_id"], again["generation_id"])
        self.assertEqual((await self.post(fd(prompt="другое"))).status, 409)
        await self.settle()
        self.assertEqual((self.backend.calls, self.db.wallet["paid"]), (1, 93))

    async def test_insufficient_funds_402_nothing_reserved(self):
        self.db.wallet["paid"] = 3
        self.assertEqual((await self.post(self.form())).status, 402)
        self.assertEqual((self.db.wallet["paid"], self.backend.calls), (3, 0))

    async def test_funds_refusal_is_logged_with_model_prompt_and_shortfall(self):
        self.db.wallet["paid"] = 3
        self.assertEqual((await self.post(self.form(prompt="нарисуй кота"))).status, 402)
        (row,) = self.db.refusals
        self.assertEqual((row["action"], row["model_slot"], row["have"], row["prompt"]), ("generate", "flux", 3, "нарисуй кота"))
        self.assertGreater(row["need"], 3)

    async def test_a_broken_refusal_log_never_changes_the_402(self):
        self.db.wallet["paid"] = 3
        self.db.refusal_log_fails = True
        r = await self.post(self.form())
        self.assertEqual(r.status, 402)
        self.assertIn("Недостаточно монеток", (await r.json())["error"])

    async def test_refused_prompt_is_422_without_reserve_or_provider_call(self):
        r = await self.post(self.form(prompt="детское порно"))
        self.assertEqual(r.status, 422)
        self.assertIn("Кредиты не списаны", (await r.json())["error"])
        self.assertEqual((self.db.wallet["paid"], self.db.ledger, self.backend.calls), (100, [], 0))

    async def test_provider_error_refunds_exactly_once(self):
        self.backend.error = AIError("boom secret-detail")
        gid = (await (await self.post(self.form())).json())["generation_id"]
        await self.settle()
        row = self.db.by_id[gid]
        self.assertEqual((row["status"], row["refunded"], self.db.wallet["paid"]), ("failed", True, 100))
        self.assertFalse(await self.db.finalize_job_failure(row, "x", "l"))  # idempotent
        shown = (await (await self.client.get(f"/api/miniapp/history/{gid}")).json())["item"]
        self.assertNotIn("secret-detail", str(shown))

    async def test_provider_error_shows_human_reason_and_complaint_carries_the_raw_one(self):
        sent = []

        async def notify(text):
            sent.append(text)
        self.platform.support_notify = notify
        err = AIError("Не удалось выполнить генерацию.")
        err.raw = "fal FAILED: content_policy_violation secret-detail"
        self.backend.error = err
        gid = (await (await self.post(self.form(prompt="кот в шляпе"))).json())["generation_id"]
        await self.settle()
        shown = (await (await self.client.get(f"/api/miniapp/history/{gid}")).json())["item"]
        self.assertIn("правилам безопасности", shown["error"])
        self.assertIn("монетки", shown["error"])
        self.assertNotIn("Кредит", shown["error"])
        self.assertNotIn("secret-detail", str(shown))
        url = "/api/web/support"
        self.assertEqual((await self.client.post(url, headers=ORIGIN, json={"kind": "job_error", "job_id": "nope"})).status, 400)
        self.assertEqual((await self.client.post(url, headers=ORIGIN, json={"kind": "job_error", "job_id": "0" * 8 + "-0000-0000-0000-" + "0" * 12})).status, 404)
        self.assertEqual((await self.client.post(url, headers=ORIGIN, json={"kind": "job_error", "job_id": gid})).status, 200)
        self.assertEqual(sent, [])  # complaints no longer go to Telegram: they are stored for the admin panel
        report = self.db.reports[0]
        self.assertEqual(report["job_id"], gid)
        self.assertIn("secret-detail", report["raw_error"])
        self.assertIn("кот в шляпе", report["prompt"])
        self.assertEqual((await self.client.post(url, headers=ORIGIN, json={"kind": "job_error", "job_id": gid})).status, 200)
        self.assertEqual(len(self.db.reports), 1)  # a repeat click is idempotent
        await self.client.post("/api/auth/logout", headers={**ORIGIN, "X-CSRF-Token": self.csrf_value}, json={})
        await self.login("b@example.com")  # somebody else's job is invisible
        self.assertEqual((await self.client.post(url, headers=ORIGIN, json={"kind": "job_error", "job_id": gid})).status, 404)

    async def test_capture_failure_goes_to_reconciliation_and_recovers_without_provider_call(self):
        self.db.fail_capture = True
        gid = (await (await self.post(self.form())).json())["generation_id"]
        await self.settle()
        row = self.db.by_id[gid]
        self.assertEqual(row["status"], "reconciliation")
        self.assertEqual(self.backend.calls, 1)
        self.db.fail_capture = False
        await self.jobs.recover(row)
        self.assertEqual((row["status"], row["charged_credits"], self.backend.calls), ("succeeded", 7, 1))

    async def test_restart_with_running_job_without_result_is_not_resent_or_refunded(self):
        gid = (await (await self.post(self.form())).json())["generation_id"]
        await self.settle()
        row = self.db.by_id[gid]
        row.update(status="running", result=None, charged_credits=None)
        await self.jobs.recover(row)
        self.assertEqual((row["status"], row["refunded"], self.backend.calls), ("reconciliation", False, 1))

    async def test_edit_with_two_photos_and_video_and_text(self):
        fd = self.form(action="photo_edit", model=None, edit_tier="speed", edit_preset="custom", prompt="замени фон")
        fd.add_field("images[]", REAL_PNG, filename="a.png", content_type="image/png")
        fd.add_field("images[]", REAL_PNG, filename="b.png", content_type="image/png")
        self.assertEqual((await self.post(fd)).status, 202)
        self.assertEqual((await self.post(self.form(model="wan"))).status, 202)
        self.assertEqual((await self.post(self.form(action="text_request", model="primary"))).status, 202)
        await self.settle()
        self.assertTrue(all(j["status"] == "succeeded" for j in self.db.by_id.values()))
        text_job = [j for j in self.db.by_id.values() if j["action"] == "text_request"][0]
        self.assertEqual(text_job["result"]["text"], "Ответ")
        inputs = os.listdir(self.tmp.name)  # input photos were removed after the run
        self.assertEqual(sum(len(f) for _, _, f in os.walk(self.tmp.name)), 4)  # the edit + video results + one small private copy per input photo (2+ references: the picker for the «Референс стиля»)
        self.assertTrue(inputs)

    async def test_text_job_keeps_reasoning_truncation_and_continue_flag(self):
        seen = []

        async def text(uid, spec, q, prompt, continue_last=False):
            seen.append(continue_last)
            return "Ответ", Decimal("0.002"), True, 3, {"reasoning": "Сначала подумаю.", "truncated": True}
        self.backend.text = text
        first = (await (await self.post(self.form(action="text_request", model="primary"))).json())["generation_id"]
        await self.settle()
        cont = (await (await self.post(self.form(action="text_request", model="primary", **{"continue": "1"}))).json())["generation_id"]
        await self.settle()
        self.assertEqual(seen, [False, True])
        self.assertEqual(self.db.by_id[first]["result"]["reasoning"], "Сначала подумаю.")
        item = (await (await self.client.get(f"/api/miniapp/history/{first}")).json())["item"]
        self.assertEqual((item["reasoning"], item["truncated"], item["text"]), ("Сначала подумаю.", True, "Ответ"))
        self.assertEqual(self.db.by_id[cont]["params"]["continue"], True)

    async def test_continue_flag_is_text_only_and_strict(self):
        bad = self.form(model="flux", **{"continue": "1"})
        self.assertEqual((await self.post(bad)).status, 400)
        self.assertEqual((await self.post(self.form(action="text_request", model="primary", **{"continue": "yes"}))).status, 400)

    async def test_support_model_request_is_validated_limited_and_forwarded(self):
        sent = self.db.support_notes = []
        url, body = "/api/web/support", {"kind": "model_request", "text": "Grok 4"}
        self.assertEqual((await self.client.post(url, headers={"Origin": "https://evil.example"}, json=body)).status, 403)
        for bad in ({"kind": "other", "text": "Grok"}, {"kind": "model_request", "text": "x"}, {"kind": "model_request", "text": "я" * 201}, {"kind": "model_request"}):
            self.assertEqual((await self.client.post(url, headers=ORIGIN, json=bad)).status, 400)
        for _ in range(3):
            self.assertEqual((await self.client.post(url, headers=ORIGIN, json=body)).status, 200)
        self.assertEqual((await self.client.post(url, headers=ORIGIN, json=body)).status, 429)
        self.assertEqual(len(sent), 3)  # kept in support_requests, never sent to Telegram
        self.assertEqual((sent[0][1], sent[0][2]), ("model_request", "Grok 4"))

    async def test_browser_rejects_assistant_and_bad_edit(self):
        bad = self.form(action="enhance_prompt", model="primary", target_model="flux")
        self.assertEqual((await self.post(bad)).status, 400)
        self.assertEqual((await self.post(self.form(action="photo_edit", model=None, edit_tier="speed", edit_preset="bg"))).status, 400)
        self.assertEqual((await self.post(self.form(model="nope"))).status, 400)

    async def test_video_download_supports_range(self):
        self.backend.data = MP4
        gid = (await (await self.post(self.form(model="wan"))).json())["generation_id"]
        await self.settle()
        r = await self.client.get(f"/api/miniapp/history/{gid}/download?i=0&preview=1", headers={"Range": "bytes=0-9"})
        self.assertEqual((r.status, len(await r.read()), r.headers["Content-Type"]), (206, 10, "video/mp4"))

    async def test_other_user_cannot_read_result(self):
        gid = (await (await self.post(self.form())).json())["generation_id"]
        await self.settle()
        await self.client.post("/api/auth/logout", headers={**ORIGIN, "X-CSRF-Token": self.csrf_value}, json={})
        await self.login("b@example.com")
        self.assertEqual((await self.client.get(f"/api/miniapp/history/{gid}/download")).status, 404)


class BonusMediaTests(JobCase):
    """Only Nano Banana Lite (the trial model) may spend bonus coins, and only within the 250-coin pack; every other media model stays paid-only."""

    async def spent_with(self, **form):
        seen, original = [], self.db.create_job

        async def spy(uid, job, amount, label, *, paid_only, budget=None, **kw):
            seen.append((paid_only, job["params"].get("bonus_media")))
            return await original(uid, job, amount, label, paid_only=paid_only, budget=budget)
        self.db.create_job = spy
        r = await self.post(self.form(**form))
        self.assertEqual(r.status, 202)
        await self.settle()
        return seen[-1]

    async def test_nano_banana_lite_may_use_bonus_coins_and_the_choice_is_frozen_with_the_job(self):
        self.assertEqual(await self.spent_with(), (False, True))

    async def test_other_image_models_stay_paid_only(self):
        for model in ("banana_pro", "seedream", "gemini_image"):
            self.assertEqual(await self.spent_with(model=model), (True, None), model)

    async def test_video_is_always_paid_only(self):
        self.assertEqual(await self.spent_with(model="wan"), (True, None))

    async def test_a_job_above_the_pack_is_paid_only(self):
        with patch.object(web_jobs.mc, "BONUS_MEDIA_MAX", 6):   # flux costs 7 coins
            self.assertEqual(await self.spent_with(), (True, None))


class StorageTests(unittest.TestCase):
    def test_save_read_traversal_and_retention(self):
        with tempfile.TemporaryDirectory() as root:
            st = web_storage.ResultStorage(root, 1)
            key = st.save(PNG, "image/png")
            self.assertEqual(st.read(key), PNG)
            self.assertIsNone(st.read("../../etc/passwd"))
            with self.assertRaises(ValueError):
                st.save(b"x", "text/html")
            self.assertEqual(st.sweep(), 0)
            self.assertEqual(st.sweep(now=__import__("time").time() + 3 * 86400), 1)
            self.assertIsNone(st.read(key))

    def test_sweep_never_removes_published_trend_files(self):
        with tempfile.TemporaryDirectory() as root:
            st = web_storage.ResultStorage(root, 1)
            result, before, other = st.save(PNG, "image/png"), st.save(PNG, "image/png"), st.save(PNG, "image/png")
            future = __import__("time").time() + 400 * 86400
            self.assertEqual(st.sweep(now=future, keep={result, before}), 1)   # only the unpublished file goes
            self.assertEqual(st.read(result), PNG)
            self.assertEqual(st.read(before), PNG)
            self.assertIsNone(st.read(other))
            self.assertEqual(web_storage.ResultStorage(root).retention, 90)


class TelegramLinkTests(JobCase):
    async def start(self, path):
        r = await self.client.post(path, headers={**ORIGIN, "X-CSRF-Token": self.csrf_value}, json={})
        self.assertEqual(r.status, 200, await r.text())
        return (await r.json())["link"].rsplit("start=web_", 1)[1]

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.platform.config.bot_username = "gptstudio_bot"

    def confirm(self, code, tid):
        return self.db.confirm_telegram_challenge(wa.challenge_hmac(code, self.platform.config.session_secret), tid)

    async def verify(self, path):
        return await self.client.post(path, headers={**ORIGIN, "X-CSRF-Token": self.csrf_value}, json={})

    async def test_login_via_bot_is_one_time_and_needs_confirmation(self):
        self.db.sessions.clear()
        code = await self.start("/api/auth/telegram/start")
        self.assertTrue((await (await self.verify("/api/auth/telegram/verify")).json())["pending"])
        self.assertTrue(await self.confirm(code, 777))
        self.assertFalse(await self.confirm(code, 888))        # second sender cannot hijack the challenge
        done = await self.verify("/api/auth/telegram/verify")
        self.assertEqual((await done.json())["pending"], False)
        self.assertEqual(await self.platform.session(SimpleNamespace(cookies={wa.COOKIE: done.cookies[wa.COOKIE].value}))
                         and 1, 1)
        self.assertEqual((await self.verify("/api/auth/telegram/verify")).status, 400)  # replay

    async def test_unknown_or_foreign_cookie_is_rejected(self):
        self.client.session.cookie_jar.clear()
        self.assertEqual((await self.verify("/api/auth/telegram/verify")).status, 400)

    async def test_link_new_telegram_and_conflict_with_data(self):
        code = await self.start("/api/auth/link/telegram/start")
        await self.confirm(code, 555)
        r = await self.verify("/api/auth/link/telegram/verify")
        self.assertEqual((await r.json())["state"], "linked")
        self.csrf_value = await self.csrf()
        code = await self.start("/api/auth/link/telegram/start")
        await self.confirm(code, 777)                      # Telegram that already owns a wallet; this web account has balance
        r = await self.verify("/api/auth/link/telegram/verify")
        self.assertEqual(r.status, 409)

    async def test_methods_expose_telegram_only_with_bot_username(self):
        self.platform.config.bot_username = ""
        self.assertFalse((await (await self.client.get("/api/auth/methods")).json())["methods"]["telegram"])
        self.assertEqual((await self.client.post("/api/auth/telegram/start", headers=ORIGIN, json={})).status, 503)


    async def test_telegram_login_works_without_email_and_yandex(self):
        cfg = wa.WebConfig({"WEB_PLATFORM_ENABLED": "1", "WEB_SESSION_SECRET": "s" * 40, "BOT_USERNAME": "@gptstudio_bot"})
        self.assertEqual(cfg.methods(), {"email": False, "yandex": False, "google": False, "telegram": True})
        self.assertFalse(wa.WebConfig({"WEB_PLATFORM_ENABLED": "1", "BOT_USERNAME": "gptstudio_bot"}).methods()["telegram"])


class LegalTests(JobCase):
    async def test_legal_pages_are_drafts_until_approved(self):
        for name in ("offer", "privacy", "terms", "tariffs", "requisites", "paysupport"):
            r = await self.client.get("/paysupport" if name == "paysupport" else f"/legal/{name}")
            text = await r.text()
            self.assertEqual(r.status, 200)
            self.assertIn("Проект документа", text)
            self.assertIn('content="noindex"', text)
        self.assertEqual((await self.client.get("/legal/../x")).status, 404)

    async def test_legal_pages_render_from_env_and_publish_the_tariffs(self):
        env = {"LEGAL_APPROVED": "1", "LEGAL_SELLER_NAME": "Иванов И. И.", "LEGAL_TAX_ID": "123456789012", "LEGAL_LOCATION": "г. Москва",
               "LEGAL_SUPPORT_EMAIL": "s@example.test", "LEGAL_EFFECTIVE_DATE": "2026-12-20", "LEGAL_SUPPORT_BOT": "@my_support_bot"}
        with mock.patch.dict("os.environ", env):
            offer = await (await self.client.get("/legal/offer")).text()
            tariffs = await (await self.client.get("/legal/tariffs")).text()
        self.assertNotIn("Проект документа", offer)
        self.assertIn("Иванов И. И.", offer)
        self.assertIn("https://t.me/my_support_bot", offer)
        self.assertNotIn("{{", offer + tariffs)
        for credits, rub in (("1 000", "100"), ("2 500", "250"), ("5 000", "500"), ("10 000", "1 000"), ("25 000", "2 500")):
            self.assertIn(f"{rub} ₽", tariffs)
            self.assertIn(credits, tariffs)
        self.assertIn("неиспользованные оплаченные 🪙 / исходное число оплаченных 🪙", tariffs)


class LocalCutoutJobTests(JobCase):
    """«Быстро» background removal: reserve -> capture of the flat fee without a provider call; a bad upload refunds in full."""

    async def run_job(self, alpha):
        import io
        from PIL import Image
        im = Image.new("RGBA", (4, 4), (255, 0, 0, 255))
        im.putpixel((0, 0), (0, 0, 0, alpha))
        out = io.BytesIO()
        im.save(out, "PNG")
        self.backend.quote = lambda spec: mc.quote(spec, {}, Decimal(90))
        fd = self.form(action="photo_edit", model=None, prompt="", edit_tier="local", edit_preset="rmbg")
        fd.add_field("images[]", out.getvalue(), filename="cutout.png", content_type="image/png")
        response = await self.post(fd)
        self.assertEqual(response.status, 202, await response.text())
        await self.settle()
        return self.db.by_id[(await response.json())["generation_id"]]

    async def test_transparent_png_is_stored_and_charged_once(self):
        row = await self.run_job(0)
        self.assertEqual((row["status"], row["charged_credits"], self.db.wallet["paid"], self.backend.calls), ("succeeded", 15, 85, 0))

    async def test_opaque_png_is_refunded(self):
        row = await self.run_job(255)
        self.assertEqual((row["status"], self.db.wallet["paid"], self.backend.calls), ("failed", 100, 0))


if __name__ == "__main__":
    unittest.main()


class ReconcileHardeningTests(unittest.TestCase):
    def test_label_unknown_slot(self):
        import web_jobs as wj
        self.assertEqual(wj.WebJobs.label(None, {"action": "generate"}), "AI")

    def test_stale_running_goes_to_review_not_refund(self):
        import asyncio, datetime, web_jobs as wj
        now = datetime.datetime.now(datetime.timezone.utc)
        calls = []

        class Db:
            async def unfinished_jobs(self):
                return [{"id": "j1", "status": "running", "created_at": now - datetime.timedelta(hours=9), "updated_at": now - datetime.timedelta(hours=8)},
                        {"id": "j2", "status": "running", "created_at": now, "updated_at": now}]

            async def mark_reconciliation(self, jid, err):
                calls.append((jid, err))

        jobs = wj.WebJobs.__new__(wj.WebJobs)
        jobs.db = Db()
        self.assertEqual(asyncio.run(jobs.reconcile(now)), 1)
        self.assertEqual(calls[0][0], "j1")
        self.assertTrue(calls[0][1].startswith(wj.NEEDS_REVIEW))

    def test_final_result_retries_settlement(self):
        import asyncio, datetime, web_jobs as wj
        now = datetime.datetime.now(datetime.timezone.utc)
        seen = []
        jobs = wj.WebJobs.__new__(wj.WebJobs)

        class Db:
            async def unfinished_jobs(self):
                return [{"id": "j", "status": "reconciliation", "result": {"final": 5}, "created_at": now, "updated_at": now}]

        async def settle(job, stored, api=None):
            seen.append(stored)
            return True
        jobs.db, jobs._settle = Db(), settle
        self.assertEqual(asyncio.run(jobs.reconcile(now)), 1)
        self.assertEqual(seen, [{"final": 5}])

    def test_trial_without_ip_is_refused(self):
        import asyncio, web_jobs as wj

        class Db:
            async def trial_identity(self, uid): return "k"
            async def has_paid(self, uid): return False
            async def claim_trial(self, *a): raise AssertionError("must not claim")
        jobs = wj.WebJobs.__new__(wj.WebJobs)
        jobs.db = Db()
        self.assertIsNone(asyncio.run(jobs._claim_trial(1, {})))
