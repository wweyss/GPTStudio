import unittest
from unittest.mock import patch

from marketing import store as st


class _Res:
    def __init__(self, row=None, scalar=0):
        self._row, self._scalar = row, scalar

    def mappings(self):
        return self

    def one_or_none(self):
        return self._row

    def one(self):
        return self._row

    def scalar_one(self):
        return self._scalar


class DirectPlacementKeyTests(unittest.IsolatedAsyncioTestCase):
    """Yandex Direct fills utm_content / utm_term per ad and search query: they must not create a placement each."""

    async def run_visit(self, params, found):
        calls = []

        async def fake(conn, sql, **kw):
            calls.append((sql, kw))
            if "FROM marketing_campaigns" in sql:
                return _Res({"id": "c1"})
            if "FROM marketing_placements p" in sql:
                return _Res(found)
            if "count(*)" in sql:
                return _Res(scalar=1)
            return _Res({"id": "new"})
        with patch.object(st, "_query", fake):
            row = await st.MarketingStore().ensure_direct_placement(None, params)
        return row, calls

    def params(self, term):
        return {"utm_source": "yandex", "utm_medium": "cpc", "campaign": "718161297", "utm_content": "193", "utm_term": term}

    async def test_lookup_keys_on_ad_id_but_ignores_the_search_query(self):
        row, calls = await self.run_visit(self.params("редактор фото"), {"id": "existing"})
        self.assertEqual(row, {"id": "existing"})
        sql, kw = next(c for c in calls if "FROM marketing_placements p" in c[0])
        self.assertNotIn("utm_term", sql)
        self.assertIn("utm_content", sql)
        self.assertEqual(kw["content"], "193")
        self.assertNotIn("term", kw)
        self.assertEqual(kw["pname"], st.DIRECT_PLATFORM_NAME)
        self.assertFalse(any("INSERT INTO marketing_placements" in c[0] for c in calls))

    async def test_new_placement_keeps_ad_id_not_a_single_query(self):
        row, calls = await self.run_visit(self.params("редактор фото"), None)
        sql, kw = next(c for c in calls if "INSERT INTO marketing_placements" in c[0])
        self.assertNotIn("utm_term", sql)
        self.assertNotIn("term", kw)
        self.assertEqual(kw["content"], "193")


if __name__ == "__main__":
    unittest.main()
