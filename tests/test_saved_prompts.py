"""Personal prompt library: migration 0014 shape, soft-delete SQL, endpoint auth/CSRF/validation/moderation."""
import unittest
from pathlib import Path

import database
from test_sprint6 import ORIGIN, FakeDB, PlatformCase

ROOT = Path(__file__).resolve().parent.parent


class PromptDB(FakeDB):
    def __init__(self):
        super().__init__()
        self.rows, self.nid = [], 1

    async def list_saved_prompts(self, uid, category=None):
        return [r for r in self.rows if r["uid"] == uid and not r["deleted"] and category in (None, r["category"])]

    async def create_saved_prompt(self, uid, title, category, text):
        if len([r for r in self.rows if r["uid"] == uid and not r["deleted"]]) >= 200:
            return None
        self.rows.append({"id": self.nid, "uid": uid, "title": title, "category": category, "prompt_text": text, "deleted": False})
        self.nid += 1
        return self.nid - 1

    async def archive_saved_prompt(self, uid, pid):
        for r in self.rows:
            if r["id"] == pid and r["uid"] == uid and not r["deleted"]:
                r["deleted"] = True
                return True
        return False


class MigrationAndSql(unittest.TestCase):
    def test_migration(self):
        text = (ROOT / "migrations/versions/0014_saved_prompts.py").read_text(encoding="utf-8")
        self.assertIn('down_revision = "0013_grant_hidden_at_privileges"', text)
        self.assertNotRegex(text, r"(?i)\bDELETE\b|\bTRUNCATE\b|DROP TABLE")
        for needle in ("pg_roles WHERE rolname = 'gptstudio_app'", "GRANT SELECT, INSERT, UPDATE ON saved_prompts TO gptstudio_app",
                       "GRANT USAGE, SELECT ON SEQUENCE saved_prompts_id_seq TO gptstudio_app", "VARCHAR(120)", "VARCHAR(24)",
                       "'chat','image','video','photo_editor'", "(user_id, deleted_at, created_at DESC)"):
            self.assertIn(needle, text)

    def test_schema_revision_and_soft_delete(self):
        self.assertEqual(database.SCHEMA_REVISION, "0053_payment_receipt_email")
        src = (ROOT / "database.py").read_text(encoding="utf-8")
        body = src.split("async def archive_saved_prompt", 1)[1].split("    async def ", 1)[0]
        self.assertIn("SET deleted_at=now()", body)
        self.assertIn("user_id=:uid", body)
        self.assertNotIn("DELETE FROM", body)


class SavedPromptsApi(PlatformCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.db.__class__ = PromptDB
        self.db.rows, self.db.nid = [], 1

    async def post(self, path, body):
        return await self.client.post(path, json=body, headers={**ORIGIN, "X-CSRF-Token": await self.csrf()})

    async def test_requires_login(self):
        self.assertEqual((await self.client.get("/api/prompts/saved")).status, 401)
        self.assertEqual((await self.client.post("/api/prompts/saved", json={}, headers=ORIGIN)).status, 401)
        self.assertEqual((await self.client.post("/api/prompts/saved/1/delete", json={}, headers=ORIGIN)).status, 401)

    async def test_writes_need_csrf(self):
        await self.login()
        body = {"prompt_text": "cat", "category": "image"}
        self.assertEqual((await self.client.post("/api/prompts/saved", json=body, headers=ORIGIN)).status, 403)
        self.assertEqual((await self.client.post("/api/prompts/saved/1/delete", json={}, headers=ORIGIN)).status, 403)
        self.assertEqual(self.db.rows, [])

    async def test_create_list_filter_delete(self):
        await self.login()
        r = await self.post("/api/prompts/saved", {"prompt_text": "  A red fox in snow  ", "category": "image"})
        self.assertEqual(r.status, 200)
        pid = (await r.json())["id"]
        await self.post("/api/prompts/saved", {"title": "Hi", "prompt_text": "Hello", "category": "chat"})
        self.assertEqual(self.db.rows[0]["title"], "A red fox in snow")
        listed = (await (await self.client.get("/api/prompts/saved")).json())["prompts"]
        self.assertEqual(len(listed), 2)
        only = (await (await self.client.get("/api/prompts/saved?category=chat")).json())["prompts"]
        self.assertEqual([p["title"] for p in only], ["Hi"])
        self.assertEqual((await self.client.get("/api/prompts/saved?category=bad")).status, 400)
        self.assertEqual((await self.post(f"/api/prompts/saved/{pid}/delete", {})).status, 200)
        self.assertEqual((await self.post(f"/api/prompts/saved/{pid}/delete", {})).status, 404)
        self.assertEqual(len((await (await self.client.get("/api/prompts/saved")).json())["prompts"]), 1)
        self.assertTrue(self.db.rows[0]["deleted"])  # archived, not removed

    async def test_validation_and_limit(self):
        await self.login()
        for bad in ({"prompt_text": "", "category": "chat"}, {"prompt_text": "x", "category": "music"},
                    {"prompt_text": "x" * 4001, "category": "chat"}, {"prompt_text": 5, "category": "chat"},
                    {"prompt_text": "x", "category": "chat", "title": 7}):
            self.assertEqual((await self.post("/api/prompts/saved", bad)).status, 400, bad)
        self.assertEqual((await self.client.post("/api/prompts/saved/abc/delete", json={}, headers={**ORIGIN, "X-CSRF-Token": await self.csrf()})).status, 400)
        self.db.rows = [{"id": i, "uid": 0, "title": "t", "category": "chat", "prompt_text": "p", "deleted": False} for i in range(200)]
        uid = (await (await self.client.get("/api/auth/me")).json())["user"]
        self.assertIsNotNone(uid)
        for r in self.db.rows:
            r["uid"] = next(iter(self.db.sessions.values()))
        self.assertEqual((await self.post("/api/prompts/saved", {"prompt_text": "one more", "category": "chat"})).status, 409)

    async def test_moderation_blocks(self):
        await self.login()
        import moderation
        from unittest import mock
        with mock.patch.object(moderation, "is_allowed", mock.AsyncMock(return_value=False)):
            self.assertEqual((await self.post("/api/prompts/saved", {"prompt_text": "bad", "category": "image"})).status, 422)
        self.assertEqual(self.db.rows, [])

    async def test_cannot_delete_foreign_prompt(self):
        await self.login()
        self.db.rows.append({"id": 99, "uid": -1, "title": "t", "category": "chat", "prompt_text": "p", "deleted": False})
        self.assertEqual((await self.post("/api/prompts/saved/99/delete", {})).status, 404)
        self.assertFalse(self.db.rows[0]["deleted"])


if __name__ == "__main__":
    unittest.main()
