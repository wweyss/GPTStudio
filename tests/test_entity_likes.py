import json
import unittest
from types import SimpleNamespace

from web_platform import WebPlatform


class FakeDb:
    def __init__(self):
        self.calls = []

    async def toggle_entity_like(self, uid, kind, eid):
        self.calls.append(("user", uid, kind, eid))
        return (True, 3) if eid == "ok" else None

    async def toggle_site_trend_like(self, uid, eid):
        self.calls.append(("site", uid, eid))
        return (False, 1)


class Req:
    def __init__(self, body):
        self._body = body

    async def json(self):
        return self._body


def platform(uid, writes=True):
    async def session(request):
        return uid, "tok"
    return SimpleNamespace(session=session, writes_ok=lambda r, t: writes, db=FakeDb())


async def call(plat, body):
    resp = await WebPlatform.likes_toggle(plat, Req(body))
    return resp.status, json.loads(resp.body)


class LikesToggleTests(unittest.IsolatedAsyncioTestCase):
    async def test_guest_gets_401_and_nothing_is_written(self):
        p = platform(None)
        status, _ = await call(p, {"entity_type": "user_trend", "entity_id": "ok"})
        self.assertEqual(status, 401)
        self.assertEqual(p.db.calls, [])

    async def test_csrf_failure_is_403(self):
        status, _ = await call(platform(5, writes=False), {"entity_type": "user_trend", "entity_id": "ok"})
        self.assertEqual(status, 403)

    async def test_returns_liked_and_global_count(self):
        status, data = await call(platform(5), {"entity_type": "user_trend", "entity_id": "ok"})
        self.assertEqual((status, data["liked"], data["likes_count"]), (200, True, 3))

    async def test_site_trend_and_bad_input(self):
        p = platform(5)
        self.assertEqual((await call(p, {"entity_type": "site_trend", "entity_id": "12"}))[0], 200)
        for body in ({"entity_type": "site_trend", "entity_id": "x"}, {"entity_type": "other", "entity_id": "1"},
                     {"entity_type": "user_trend", "entity_id": "missing"}, [], None):
            self.assertEqual((await call(p, body))[0], 404)


if __name__ == "__main__":
    unittest.main()
