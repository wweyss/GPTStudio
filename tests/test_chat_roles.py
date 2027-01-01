"""«Роли» чата: лимиты, схема формы, серверная подстановка промпта, цена (без сети)."""
import unittest
from types import SimpleNamespace

import ai_provider
import chat_roles
import mini_app
import models_catalog as mc

CFG = SimpleNamespace(providers=())
FORM = {"action": "text_request", "request_id": "r" * 16, "prompt": "hi", "model": next(iter(mc.TEXT_BY_KEY))}


class RoleDataTests(unittest.TestCase):
    def test_eight_builtin_roles_with_unique_ids(self):
        self.assertEqual(len(chat_roles.BUILTIN), 10)
        self.assertEqual(len({r["id"] for r in chat_roles.BUILTIN}), 10)
        for r in chat_roles.BUILTIN:
            self.assertTrue(chat_roles.ROLE_ID.fullmatch(r["id"]))
            self.assertLessEqual(len(r["prompt"]), chat_roles.PROMPT_MAX)

    def test_limits_are_enforced_on_the_server(self):
        ok = {"name": " Редактор ", "icon": "✍", "desc": "d", "prompt": "p"}
        self.assertEqual(chat_roles.clean(ok), ("Редактор", "✍", "d", "p"))
        for bad in ({**ok, "name": ""}, {**ok, "prompt": " "}, {**ok, "name": "x" * 41}, {**ok, "desc": "x" * 121},
                    {**ok, "prompt": "x" * 2001}, {**ok, "icon": "x" * 9}, {**ok, "name": 5}, [], None):
            with self.assertRaises(chat_roles.RoleError):
                chat_roles.clean(bad)

    def test_role_id_shape(self):
        for good in ("b:copywriter", "c:12"):
            self.assertTrue(chat_roles.ROLE_ID.fullmatch(good))
        for bad in ("", "c:", "c:1;2", "x:1", "b:../x", "c:1234567890123", "B:copywriter"):
            self.assertIsNone(chat_roles.ROLE_ID.fullmatch(bad), bad)


class RoleFormTests(unittest.TestCase):
    def test_role_is_accepted_only_for_browser_text_requests(self):
        self.assertEqual(mini_app.validate_form({**FORM, "role": "b:marketer"}, [], browser=True)["role"], "b:marketer")
        with self.assertRaises(mini_app.FormError):
            mini_app.validate_form({**FORM, "role": "b:marketer"}, [], browser=False)
        with self.assertRaises(mini_app.FormError):
            mini_app.validate_form({**FORM, "role": "c:1; DROP"}, [], browser=True)
        with self.assertRaises(mini_app.FormError):
            mini_app.validate_form({"action": "generate", "request_id": "r" * 16, "prompt": "cat", "model": "banana3", "role": "b:marketer"}, [], browser=True)


class RolePromptTests(unittest.TestCase):
    def test_role_prompt_is_added_to_the_system_message_only_when_given(self):
        plain = ai_provider.request_body(CFG, "a/b", "fast", [], "hi")["messages"][0]["content"]
        roled = ai_provider.request_body(CFG, "a/b", "fast", [], "hi", role_prompt="Ты маркетолог.")["messages"][0]["content"]
        self.assertTrue(roled.startswith(plain.split(" Отвечай")[0]))
        self.assertIn("Ты маркетолог.", roled)
        self.assertNotIn("Ты маркетолог.", plain)


class GuestRolesTests(unittest.IsolatedAsyncioTestCase):
    async def test_guest_gets_builtin_roles_and_no_custom_ones(self):
        """A visitor without an account used to get 401 and an empty «Готовые роли» list; the presets are public, own roles are not."""
        import json
        import web_platform as wp

        class Db:
            async def list_chat_roles(self, uid):
                raise AssertionError("a guest has no own roles to load")

        async def session(request):
            return None, None
        out = await wp.WebPlatform.roles_list(SimpleNamespace(session=session, db=Db()), SimpleNamespace())
        body = json.loads(out.body)
        self.assertEqual(out.status, 200)
        self.assertEqual([r["id"] for r in body["builtin"]], [r["id"] for r in chat_roles.BUILTIN])
        self.assertEqual(body["custom"], [])


if __name__ == "__main__":
    unittest.main()
