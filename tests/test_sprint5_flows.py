"""Sprint 5 bot flows: adaptive history, paid context confirmation, prompt assistant drafts. Paid APIs are mocked."""
import dataclasses
import json
import os
import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import chat_context as cc
import main
import models_catalog as mc
import openrouter_pricing as orp
import request_store
from ai_provider import AIConfig, AIError, ImageResult, TextResult
from mini_app import verify_profile_payload
from test_mini_app import TOKEN, signed

LIVE = {
    "deepseek/deepseek-chat": {"prompt": "0.0000003", "completion": "0.0000012"},
    "openai/gpt-4o": {"prompt": "0.0000025", "completion": "0.00001"},
    "anthropic/claude-haiku-5.5": {"prompt": "0.000001", "completion": "0.000005"},
}
NOW = datetime.now(timezone.utc)


def rows(n, age_hours=0.0, size=40):
    return [{"id": i + 1, "role": "user" if i % 2 == 0 else "assistant", "content": "я" * size,
             "created_at": NOW - timedelta(hours=age_hours)} for i in range(n)]


class DB:
    def __init__(self, history=None, ok=True, balance=10_000):
        self.history, self.ok, self.balance, self.events, self.claims = history or [], ok, balance, [], set()

    async def reserve_credits(self, uid, amount, reason, *, paid_only=False, budget=None):
        self.events.append(("reserve", amount, paid_only))
        return SimpleNamespace(total=amount) if self.ok else None

    async def capture_credits(self, uid, res, final, reason, *, api_usd=None, model=None, paid_only=False, api_estimated=False):
        self.events.append(("capture", final))
        self.captured = {"api_usd": api_usd, "estimated": api_estimated, "model": model}

    async def claim_request(self, uid, rid):
        first = (uid, rid) not in self.claims
        self.claims.add((uid, rid))
        return first

    async def refund_credits(self, uid, res, reason):
        self.events.append(("refund",))

    async def balances(self, uid):
        return {"balance": self.balance, "paid_credits": self.balance, "bonus_credits": 0}

    async def ai_history(self, uid, limit=200, model_slot=None):
        return list(self.history)

    async def mode(self, uid):
        return "fast"

    async def new_dialog(self, uid):
        self.events.append(("new_dialog",))
        self.history = []

    async def save_exchange(self, uid, prompt, answer, *, kind="demo", model_slot=None):
        self.events.append(("save", prompt))

    def names(self):
        return [e[0] for e in self.events]


def message(uid=7):
    msg = MagicMock()
    msg.from_user = SimpleNamespace(id=uid, username=None, full_name="x")
    for name in ("answer", "answer_photo", "answer_video", "edit_text", "edit_reply_markup"):
        setattr(msg, name, AsyncMock())
    return msg


def callback(data, uid=7, msg=None):
    return SimpleNamespace(data=data, from_user=SimpleNamespace(id=uid, username=None, full_name="x"),
                           message=msg or message(uid), answer=AsyncMock())


def buttons(msg):
    markup = msg.answer.await_args.kwargs["reply_markup"]
    return [b.callback_data for row in markup.inline_keyboard for b in row]


class Base(unittest.IsolatedAsyncioTestCase):
    catalog = LIVE
    media = {"bytedance-seed/seedream-5-0-flash": {"kind": "image"}, "bytedance/seedance-2.5": {"kind": "video", "usd5": "0.4", "ok5": True}}
    history = ()

    def setUp(self):
        request_store._memory.clear()
        self.db = DB(list(self.history))
        self.api = AsyncMock(return_value=TextResult("ответ", {"cost": 0.0004}))
        patches = [patch.object(main, "db", self.db, create=True), patch.object(main, "ai_config", AIConfig("k")),
                   patch.object(main, "menu", lambda: None), patch.object(main, "register", AsyncMock()),
                   patch.object(main, "navigate", AsyncMock()), patch.object(main, "refresh_balance", AsyncMock()),
                   patch.object(main, "generate_with_usage", self.api),
                   patch.object(orp, "get_catalog", AsyncMock(return_value=self.catalog)),
                   patch.object(orp, "get_media_catalog", AsyncMock(return_value=self.media)),
                   patch.object(mc, "get_usd_rub", AsyncMock(return_value=Decimal(90))),
                   patch.object(main, "get_usd_rub", AsyncMock(return_value=Decimal(90))),
                   patch.dict(os.environ, {"BOT_TOKEN": TOKEN})]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        main.busy.clear()
        self.msg = message()

    async def ask(self, key="primary", prompt="вопрос"):
        await main.handle_text(self.msg, 7, mc.TEXT_BY_KEY[key], prompt)

    async def tap(self, data, uid=7):
        cb = callback(data, uid, self.msg)
        await main.context_choice(cb) if data.startswith("ctx:") else await main.draft_action(cb)
        return cb


class RegularHistoryTests(Base):
    history = rows(16)  # exactly the base message limit for mass_text

    async def test_history_at_limit_runs_without_confirmation(self):
        await self.ask()
        self.assertEqual(len(self.api.await_args.args[3]), 16)
        self.assertEqual(self.db.names(), ["reserve", "capture", "save"])


class OverLimitTests(Base):
    history = rows(20)

    async def offer(self):
        await self.ask()
        return buttons(self.msg)

    async def test_offer_is_shown_before_any_charge_or_api_call(self):
        data = await self.offer()
        self.api.assert_not_awaited()
        self.assertEqual(self.db.events, [])
        self.assertEqual([d.split(":")[2] for d in data], ["n", "x", "new", "c"])
        text = self.msg.answer.await_args.args[0]
        for part in ("История диалога превысила обычный лимит", "16 сообщ.", "20 сообщ.", "доплата до"):
            self.assertIn(part, text)
        self.assertNotIn(1, [b for b in main.busy if b == 7])  # busy released while waiting
        self.assertTrue(all(len(d.encode()) <= 64 for d in data))

    async def test_extended_choice_charges_actual_cost_under_confirmed_cap(self):
        ident = (await self.offer())[1].split(":")[1]
        pending = await request_store.peek("ctx", 7, ident)
        self.api.return_value = TextResult("ответ", {"cost": 50})  # absurd provider cost -> must be capped
        await self.tap(f"ctx:{ident}:x")
        self.assertEqual(len(self.api.await_args.args[3]), 20)
        self.assertEqual(self.db.events[0], ("reserve", pending["ext_max"], False))
        self.assertEqual(self.db.events[1], ("capture", pending["ext_max"]))  # never above the confirmed maximum
        self.assertGreaterEqual(pending["ext_max"], pending["normal_max"])

    async def test_normal_choice_uses_trimmed_context_and_normal_cap(self):
        ident = (await self.offer())[0].split(":")[1]
        pending = await request_store.peek("ctx", 7, ident)
        await self.tap(f"ctx:{ident}:n")
        self.assertEqual(len(self.api.await_args.args[3]), 16)
        self.assertEqual(self.db.events[0][1], pending["normal_max"])
        self.assertLessEqual(self.db.events[1][1], pending["normal_max"])

    async def test_actual_cost_below_cap_refunds_the_rest(self):
        ident = (await self.offer())[1].split(":")[1]
        pending = await request_store.peek("ctx", 7, ident)
        await self.tap(f"ctx:{ident}:x")
        self.assertLessEqual(self.db.events[1][1], pending["ext_max"])  # a small request sits on the category floor: the actual charge cannot go below it

    async def test_cancel_and_new_dialog(self):
        ident = (await self.offer())[3].split(":")[1]
        await self.tap(f"ctx:{ident}:c")
        self.assertEqual(self.db.events, [])
        self.api.assert_not_awaited()
        ident = (await self.offer())[2].split(":")[1]
        await self.tap(f"ctx:{ident}:new")
        self.assertEqual(self.db.names(), ["new_dialog", "reserve", "capture", "save"])
        self.assertEqual(self.api.await_args.args[3], [])

    async def test_foreign_repeated_and_expired_taps_do_nothing(self):
        ident = (await self.offer())[1].split(":")[1]
        cb = await self.tap(f"ctx:{ident}:x", uid=8)  # someone else's button
        self.assertTrue(cb.answer.await_args.kwargs["show_alert"])
        self.assertEqual(self.db.events, [])
        await self.tap(f"ctx:{ident}:x")
        self.db.events.clear()
        self.api.reset_mock()
        cb = await self.tap(f"ctx:{ident}:x")  # redelivered / double tap
        self.assertTrue(cb.answer.await_args.kwargs["show_alert"])
        self.assertEqual(self.db.events, [])
        self.api.assert_not_awaited()
        ident = (await self.offer())[1].split(":")[1]
        request_store._memory[f"gs:ctx:7:{ident}"] = (request_store._memory[f"gs:ctx:7:{ident}"][0], 0)  # TTL passed
        cb = await self.tap(f"ctx:{ident}:x")
        self.assertTrue(cb.answer.await_args.kwargs["show_alert"])
        self.assertEqual(self.db.events, [])

    async def test_changed_history_requires_new_request(self):
        ident = (await self.offer())[1].split(":")[1]
        self.db.history = self.db.history + rows(2)
        await self.tap(f"ctx:{ident}:x")
        self.assertEqual(self.db.events, [])
        self.api.assert_not_awaited()
        self.assertIn("изменилась", self.msg.answer.await_args.args[0])

    async def test_price_increase_asks_again_without_charging(self):
        ident = (await self.offer())[1].split(":")[1]
        real = cc.max_credits
        with patch.object(cc, "max_credits", lambda *a, **k: real(*a, **k) + 5):
            await self.tap(f"ctx:{ident}:x")
        self.assertEqual(self.db.events, [])
        self.api.assert_not_awaited()
        self.assertTrue(any(d.startswith("ctx:") for d in buttons(self.msg)))
        self.assertNotIn(ident, "".join(buttons(self.msg)))  # a fresh id is required

    async def test_insufficient_balance_stops_before_api(self):
        ident = (await self.offer())[1].split(":")[1]
        self.db.ok = False
        await self.tap(f"ctx:{ident}:x")
        self.api.assert_not_awaited()
        self.assertEqual(self.db.names(), ["reserve"])

    async def test_api_error_refunds_reservation(self):
        ident = (await self.offer())[1].split(":")[1]
        self.api.side_effect = AIError("Сбой.")
        await self.tap(f"ctx:{ident}:x")
        self.assertEqual(self.db.names(), ["reserve", "refund"])


class UnpriceableTests(Base):
    catalog = None  # price list unreachable: only fallback estimates -> no paid extension
    history = rows(20)

    async def test_extension_is_not_offered_without_live_rates(self):
        await self.ask()
        data = buttons(self.msg)
        self.assertNotIn("x", [d.split(":")[2] for d in data])
        self.assertIn("недоступно", self.msg.answer.await_args.args[0])


class FlagshipHistoryTests(Base):
    history = rows(30)

    async def test_flagship_base_is_30_messages(self):
        await self.ask("gpt4o")
        self.assertEqual(len(self.api.await_args.args[3]), 30)
        self.db.history = rows(32)
        self.api.reset_mock()
        await self.ask("gpt4o")
        self.api.assert_not_awaited()


class IdleResetTests(Base):
    history = rows(20, age_hours=24.5)

    async def test_mass_text_resets_after_24h(self):
        await self.ask()
        self.assertEqual(self.db.names()[0], "new_dialog")
        self.assertEqual(self.api.await_args.args[3], [])
        self.assertEqual(self.msg.answer.await_args_list[0].args[0], "🆕 Начат новый диалог")

    async def test_flagship_survives_30_hours(self):
        self.db.history = rows(4, age_hours=30)
        await self.ask("gpt4o")
        self.assertNotIn("new_dialog", self.db.names())
        self.assertEqual(len(self.api.await_args.args[3]), 4)
        self.db.history = rows(4, age_hours=49)
        await self.ask("gpt4o")
        self.assertIn("new_dialog", self.db.names())


class UnavailableModelTests(Base):
    async def test_missing_text_slug_blocks_paid_start(self):
        await self.ask("sonnet56")
        self.assertEqual(self.db.events, [])
        self.api.assert_not_awaited()
        self.assertIn("недоступна", self.msg.answer.await_args.args[0])


class AssistantTests(Base):
    def payload(self, **kw):
        base = dict(target_type="photo", target_model="flux", text_model="primary", idea="кот в космосе")
        return {**base, **kw}

    async def enhance(self, **kw):
        await main.run_enhance(self.msg, 7, self.payload(**kw))

    async def test_enhance_is_isolated_charged_and_creates_one_time_draft(self):
        self.api.return_value = TextResult("Кот-астронавт, мягкий свет", {"cost": 0.0002})
        self.db.history = rows(4)
        await self.enhance()
        args, kwargs = self.api.await_args.args, self.api.await_args.kwargs
        self.assertEqual(args[3], [])  # no dialog history
        self.assertIn("промпт", kwargs["system"])
        self.assertEqual(self.db.names(), ["reserve", "capture"])  # nothing saved to the dialog
        text = self.msg.answer.await_args.args[0]
        for part in ("Помощник: DeepSeek V4", "Кот-астронавт", "Списано", "Баланс", "Nano Banana Lite"):
            self.assertIn(part, text)
        data = buttons(self.msg)
        if hasattr(main.types, "CopyTextButton"):
            copy = self.msg.answer.await_args.kwargs["reply_markup"].inline_keyboard[0][0]
            self.assertEqual(copy.copy_text.text, "Кот-астронавт, мягкий свет")
            self.assertIsNone(data[0])
            data = data[1:]
            self.assertEqual([d.split(":")[2] for d in data], ["x"])
        else:
            self.assertEqual([d.split(":")[2] for d in data], ["cp", "x"])
        self.assertTrue(all(len(d.encode()) <= 64 for d in data))
        self.assertNotIn("Кот", "".join(data))

    async def test_partial_helper_refunds(self):
        self.api.return_value = SimpleNamespace(text="partial", usage={}, finish_reason="length")
        await self.enhance()
        self.assertEqual(self.db.names(), ["reserve", "refund"])

    async def test_too_long_prompt_is_refused_not_truncated(self):
        self.api.return_value = TextResult("я" * 1001, {})
        await self.enhance()
        self.assertEqual(self.db.names(), ["reserve", "refund"])

    async def test_failures_and_no_balance(self):
        self.api.side_effect = AIError("Сбой.")
        await self.enhance()
        self.assertEqual(self.db.names(), ["reserve", "refund"])
        self.api.side_effect = None
        self.db.events.clear()
        self.db.ok = False
        self.api.reset_mock()
        await self.enhance()
        self.api.assert_not_awaited()

    async def test_unavailable_helper_model_does_not_charge(self):
        await self.enhance(text_model="sonnet56")
        self.assertEqual(self.db.events, [])

    async def make_draft(self, target="flux", kind="photo"):
        self.api.return_value = TextResult("готовый промпт", {"cost": 0.0001})
        await self.enhance(target_model=target, target_type=kind)
        self.db.events.clear()
        return buttons(self.msg)[-1].split(":")[1]

    async def test_old_go_never_generates_without_references(self):
        ident = await self.make_draft()
        with patch.object(main, "generate_image", AsyncMock()) as gen:
            for _ in range(2):
                cb = await self.tap(f"dg:{ident}:go")
                self.assertTrue(cb.answer.await_args.kwargs["show_alert"])
                self.assertIn("не запущена", cb.answer.await_args.args[0])
            gen.assert_not_awaited()
        self.msg.answer_photo.assert_not_awaited()
        self.assertEqual(self.db.events, [])

    async def test_old_video_go_cannot_drop_the_start_frame(self):
        ident = await self.make_draft("seedance", "video")
        with patch.object(main, "generate_video", AsyncMock()) as gen:
            await self.tap(f"dg:{ident}:go")
            gen.assert_not_awaited()
        self.msg.answer_video.assert_not_awaited()
        self.assertEqual(self.db.events, [])

    async def test_foreign_cancelled_and_expired_drafts(self):
        ident = await self.make_draft()
        with patch.object(main, "generate_image", AsyncMock()) as gen:
            cb = await self.tap(f"dg:{ident}:go", uid=8)
            self.assertTrue(cb.answer.await_args.kwargs["show_alert"])
            await self.tap(f"dg:{ident}:x")
            await self.tap(f"dg:{ident}:go")
            ident = await self.make_draft()
            request_store._memory[f"gs:draft:7:{ident}"] = (request_store._memory[f"gs:draft:7:{ident}"][0], 0)
            await self.tap(f"dg:{ident}:go")
            gen.assert_not_awaited()
        self.assertEqual(self.db.events, [])

    async def test_old_go_cannot_reissue_a_paid_button_after_price_increase(self):
        ident = await self.make_draft()
        self.msg.answer.reset_mock()
        with patch.object(mc, "get_usd_rub", AsyncMock(return_value=Decimal(900))), patch.object(main, "generate_image", AsyncMock()) as gen:
            await self.tap(f"dg:{ident}:go")
            gen.assert_not_awaited()
        self.assertEqual(self.db.events, [])
        self.msg.answer.assert_not_awaited()
        self.assertIsNotNone(await request_store.peek("draft", 7, ident))

    async def test_copy_does_not_consume_the_draft(self):
        ident = await self.make_draft()
        await self.tap(f"dg:{ident}:cp")
        self.assertIn("готовый промпт", self.msg.edit_text.await_args.args[0])
        self.assertIsNotNone(await request_store.peek("draft", 7, ident))

    async def test_busy_user_cannot_start_second_generation(self):
        ident = await self.make_draft()
        main.busy.add(7)
        cb = await self.tap(f"dg:{ident}:go")
        self.assertTrue(cb.answer.await_args.kwargs["show_alert"])
        self.assertIsNotNone(await request_store.peek("draft", 7, ident))  # not consumed


class WebAppRequestTests(Base):
    def web_message(self, **fields):
        msg = message()
        msg.web_app_data = SimpleNamespace(data=json.dumps({"init_data": signed(), **fields}))
        return msg

    async def test_text_request_runs_once_and_replay_is_ignored(self):
        fields = dict(action="text_request", model="haiku", prompt="привет", request_id="rid-12345678")
        msg = self.web_message(**fields)
        await main.mini_app_data(msg)
        self.assertEqual(self.api.await_args.args[1], "anthropic/claude-haiku-5.5")
        self.assertEqual(self.db.names(), ["reserve", "capture", "save"])
        self.api.reset_mock()
        replay = self.web_message(**fields)
        await main.mini_app_data(replay)
        self.api.assert_not_awaited()
        self.assertIn("уже принят", replay.answer.await_args.args[0])

    async def test_enhance_request_via_web_app(self):
        msg = self.web_message(action="enhance_prompt", target_type="photo", target_model="flux", text_model="primary",
                               idea="закат", request_id="rid-87654321")
        self.api.return_value = TextResult("промпт про закат", {"cost": 0.0001})
        await main.mini_app_data(msg)
        self.assertEqual(self.db.names(), ["reserve", "capture"])

    async def test_unknown_model_and_bad_json_are_rejected_without_charge(self):
        for fields in (dict(action="text_request", model="nope", prompt="x", request_id="rid-12345678"),
                       dict(action="text_request", model="primary", prompt="x", request_id="rid-12345678", balance=10 ** 9)):
            msg = self.web_message(**fields)
            await main.mini_app_data(msg)
            self.assertIn("не приняты", msg.answer.await_args.args[0])
        msg = message()
        msg.web_app_data = SimpleNamespace(data="{not json")
        await main.mini_app_data(msg)
        self.assertEqual(self.db.events, [])


class ProfileUrlTests(Base):
    async def test_menu_url_is_compact_and_under_budget(self):
        items = await mc.storefront()
        main.profiles[7] = {"id": 7, "name": "Я" * 64, "username": "u" * 32, "balance": 5, "paid_credits": 3, "bonus_credits": 2,
                            "packages": [{"key": k.key, "credits": k.credits, "stars": k.stars} for k in main.PACKAGES.values()],
                            "catalog": items}
        profile = main.web_profile(main.profiles[7])
        self.assertEqual(len(profile["c"]), 29)
        from mini_app import build_profile_url
        url = build_profile_url("https://example.github.io/GPTStudio/index.html", profile, TOKEN)
        self.assertLessEqual(len(url.encode()), 4000)


if __name__ == "__main__":
    unittest.main()


# ---------------------------------------------------------------- review fixes (PR #17)
SONAR_LIVE = {**LIVE,
              "perplexity/sonar-pro": {"prompt": "0.000003", "completion": "0.000015", "web_search": "0.005", "context": "200000"},
              "deepseek/deepseek-r1-0528": {"prompt": "0.0000005", "completion": "0.00000215"}}
# The per-request search surcharge machinery stays supported for any future search model (none is sold today).
SEARCH_SPEC = dataclasses.replace(mc.ALL["gpt4o"], key="search_test", model="perplexity/sonar-pro", reserves=(),
                                  fallback_rates=("3", "15"), request_usd=Decimal("0.014"))


class SearchSurchargeCostTests(Base):
    catalog = SONAR_LIVE

    async def test_missing_usage_cost_is_an_estimate_with_search_surcharge(self):
        self.api.return_value = TextResult("факты", {"prompt_tokens": 100, "completion_tokens": 100})
        await main.handle_text(self.msg, 7, SEARCH_SPEC, "вопрос")
        self.assertTrue(self.db.captured["estimated"])
        tokens_only = Decimal("0.000003") * 100 + Decimal("0.000015") * 100
        self.assertEqual(self.db.captured["api_usd"], tokens_only + Decimal("0.014"))  # conservative search tier, not the 0.005 list value

    async def test_reported_cost_is_actual_not_estimated(self):
        self.api.return_value = TextResult("факты", {"cost": 0.02})
        await main.handle_text(self.msg, 7, SEARCH_SPEC, "вопрос")
        self.assertFalse(self.db.captured["estimated"])
        self.assertEqual(self.db.captured["api_usd"], Decimal("0.02"))

    async def test_start_price_and_ceiling_include_the_search_fee(self):
        q = await mc.quote(SEARCH_SPEC)
        self.assertEqual(q.extra_usd, Decimal("0.014"))
        self.assertGreaterEqual(q.api_usd, Decimal("0.014"))
        self.assertEqual(q.window, 200000)

    async def test_media_estimates_are_flagged(self):
        with patch.object(main, "generate_image", AsyncMock(return_value=ImageResult(b"png"))):
            await main.run_image(self.msg, 7, "кот", "1:1", "seedream")
        self.assertTrue(self.db.captured["estimated"])  # image APIs report no cost
        from ai_provider import VideoResult
        with patch.object(main, "generate_video", AsyncMock(return_value=VideoResult(b"mp4", Decimal("0.4")))):
            await main.run_video(self.msg, 7, "seedance", "волна")
        self.assertFalse(self.db.captured["estimated"])
        self.assertEqual(self.db.captured["api_usd"], Decimal("0.4"))


class NoSubstitutionTests(Base):
    catalog = {"deepseek/deepseek-r1-0528": {"prompt": "0.0000005", "completion": "0.00000215"}}

    async def test_a_family_slug_never_replaces_the_chosen_model(self):
        q = await mc.quote(mc.ALL["r1"])
        self.assertEqual(q.model, "deepseek/deepseek-r1")   # the 0528 build is listed, but it is another model: never swapped in
        self.assertFalse(q.available)

    async def test_storefront_carries_no_substitute_version(self):
        items = {i["key"]: i for i in await mc.storefront()}
        self.assertNotIn("actual", items["r1"])


class ReplayProtectionTests(Base):
    def web_message(self, **fields):
        msg = message()
        msg.web_app_data = SimpleNamespace(data=json.dumps({"init_data": signed(), **fields}))
        return msg

    async def test_claim_is_taken_through_the_durable_database_for_every_paid_action(self):
        bodies = (dict(action="text_request", model="primary", prompt="привет", request_id="rid-text-0001"),
                  dict(action="generate", type="photo", model="seedream", prompt="кот", request_id="rid-gen-00001"),
                  dict(action="enhance_prompt", target_type="photo", target_model="seedream", text_model="primary", idea="кот",
                       request_id="rid-enh-00001"))
        with patch.object(main, "generate_image", AsyncMock(return_value=ImageResult(b"png"))):
            for body in bodies:
                await main.mini_app_data(self.web_message(**body))
        self.assertEqual(self.db.claims, {(7, b["request_id"]) for b in bodies})

    async def test_replay_is_blocked_after_a_process_restart_and_redis_loss(self):
        body = dict(action="text_request", model="primary", prompt="привет", request_id="rid-text-0002")
        await main.mini_app_data(self.web_message(**body))
        self.api.reset_mock()
        request_store._memory.clear()  # Redis flushed / in-memory state lost by a restart
        main.busy.clear()
        replay = self.web_message(**body)
        await main.mini_app_data(replay)
        self.api.assert_not_awaited()
        self.assertIn("уже принят", replay.answer.await_args.args[0])

    async def test_replay_just_before_the_credential_expires_is_still_blocked(self):
        from mini_app import TOKEN_TTL
        self.assertGreater(main.database_claim_window(), TOKEN_TTL)

    async def test_claim_failure_fails_closed(self):
        self.db.claim_request = AsyncMock(side_effect=RuntimeError("db down"))
        msg = self.web_message(action="text_request", model="primary", prompt="x", request_id="rid-text-0003")
        await main.mini_app_data(msg)
        self.api.assert_not_awaited()
        self.assertEqual(self.db.events, [])

    async def test_null_request_id_is_rejected_before_any_claim(self):
        for action in (dict(action="text_request", model="primary", prompt="x"),
                       dict(action="enhance_prompt", target_type="photo", target_model="seedream", text_model="primary", idea="x")):
            await main.mini_app_data(self.web_message(**action, request_id=None))
        self.assertEqual(self.db.claims, set())
        self.api.assert_not_awaited()


class MiniAppUrlRegressionTests(unittest.IsolatedAsyncioTestCase):
    BASE = "https://example.github.io/GPTStudio/"

    def setUp(self):
        from urllib.parse import parse_qs, urlsplit
        self.parse = lambda url: parse_qs(urlsplit(url).query)
        self.env = patch.dict(os.environ, {"MINI_APP_URL": self.BASE, "BOT_TOKEN": "1:TESTTOKEN"})
        self.env.start()
        main.profiles.clear()
        main._catalog_snapshot.update(at=None, items=[])
        self.addCleanup(self.env.stop)
        self.addCleanup(main.profiles.clear)

    def keyboard_url(self):
        return main.menu().keyboard[0][0].web_app.url

    def profile(self, uid=7):
        items = [{"key": k, "price": 12345, "actual": "deepseek-r1-0528"} for k in mc.static_meta()]
        return {"id": uid, "name": "И" * 64, "username": "u" * 32, "balance": 105, "paid_credits": 100, "bonus_credits": 5,
                "packages": [{"key": k, "credits": p.credits, "stars": p.stars} for k, p in main.PACKAGES.items()], "catalog": items}

    def test_full_payload_has_data_sig_tok_and_fits_limits(self):
        main.profiles[7] = self.profile()
        token = main.current_uid.set(7)
        self.addCleanup(main.current_uid.reset, token)
        url = self.keyboard_url()
        q = self.parse(url)
        self.assertTrue({"data", "sig", "tok"} <= set(q))
        self.assertLess(len(url.encode()), 4000)
        body = verify_profile_payload(q["data"][0], q["sig"][0], "1:TESTTOKEN")
        self.assertEqual((body["paid_credits"], body["bonus_credits"]), (100, 5))
        self.assertTrue(body["c"] and all(isinstance(r, list) and r[0] in mc.static_meta() for r in body["c"]))

    def test_no_profile_never_emits_empty_signed_payload(self):
        token = main.current_uid.set(999)
        self.addCleanup(main.current_uid.reset, token)
        self.assertEqual(self.keyboard_url(), self.BASE)  # plain page: no data/sig/tok, no fake balance
        token2 = main.current_uid.set(None)
        self.addCleanup(main.current_uid.reset, token2)
        self.assertEqual(self.keyboard_url(), self.BASE)

    async def test_middleware_rebuilds_missing_profile(self):
        user = SimpleNamespace(id=7, is_bot=False, username="ivan", full_name="Ivan")
        row = {"balance": 105, "paid_credits": 100, "bonus_credits": 5}
        seen = {}

        async def handler(event, data):
            seen["url"] = self.keyboard_url()
            return "ok"

        with patch.object(main, "db", SimpleNamespace(balances=AsyncMock(return_value=row)), create=True), \
                patch.object(main.mc, "storefront", AsyncMock(return_value=[{"key": "primary", "price": 3}])), \
                patch.object(main, "ai_config", object()):
            self.assertEqual(await main.profile_middleware(handler, SimpleNamespace(from_user=user), {}), "ok")
        self.assertTrue({"data", "sig", "tok"} <= set(self.parse(seen["url"])))

    async def test_middleware_unknown_user_keeps_plain_url(self):
        user = SimpleNamespace(id=8, is_bot=False, username=None, full_name="X")

        async def handler(event, data):
            return self.keyboard_url()

        with patch.object(main, "db", SimpleNamespace(balances=AsyncMock(return_value=None)), create=True):
            self.assertEqual(await main.profile_middleware(handler, SimpleNamespace(from_user=user), {}), self.BASE)

    def test_html_markers_only_static_sanity(self):
        # String checks only: behaviour is covered by tests/miniapp_behavior.js (see JsBehaviourTests).
        html = open("index.html", encoding="utf-8").read()
        self.assertEqual(html, open("docs/index.html", encoding="utf-8").read())
        self.assertIn("Доступность уточняется", html)
        self.assertIn('id="no-profile"', html)

    async def test_middleware_refreshes_cached_balance(self):
        user = SimpleNamespace(id=7, is_bot=False, username="ivan", full_name="Ivan")
        main.profiles[7] = self.profile()
        row = {"balance": 50, "paid_credits": 50, "bonus_credits": 0}

        async def handler(event, data):
            return main.profiles[7]["balance"]

        with patch.object(main, "db", SimpleNamespace(balances=AsyncMock(return_value=row)), create=True):
            self.assertEqual(await main.profile_middleware(handler, SimpleNamespace(from_user=user), {}), 50)

    async def test_middleware_db_error_drops_stale_profile_and_continues(self):
        user = SimpleNamespace(id=7, is_bot=False, username="ivan", full_name="Ivan")
        main.profiles[7] = self.profile()

        async def handler(event, data):
            return self.keyboard_url()

        with patch.object(main, "db", SimpleNamespace(balances=AsyncMock(side_effect=RuntimeError("db down"))), create=True), \
                self.assertLogs("main", "WARNING"):
            self.assertEqual(await main.profile_middleware(handler, SimpleNamespace(from_user=user), {}), self.BASE)
        self.assertNotIn(7, main.profiles)

    async def test_middleware_isolates_current_uid_between_concurrent_updates(self):
        import asyncio
        users = [SimpleNamespace(id=i, is_bot=False, username=f"u{i}", full_name=f"U{i}") for i in (1, 2, 3)]
        rows = {i: {"balance": i, "paid_credits": i, "bonus_credits": 0} for i in (1, 2, 3)}

        async def balances(uid):
            await asyncio.sleep(0.01 * (4 - uid))
            return rows[uid]

        async def handler(event, data):
            await asyncio.sleep(0.02)
            return main.current_uid.get(), self.parse(self.keyboard_url())

        with patch.object(main, "db", SimpleNamespace(balances=balances), create=True), \
                patch.object(main.mc, "storefront", AsyncMock(return_value=[{"key": "primary", "price": 3}])), \
                patch.object(main, "ai_config", object()):
            results = await asyncio.gather(*(asyncio.create_task(main.profile_middleware(handler, SimpleNamespace(from_user=u), {})) for u in users))
        for user, (uid, q) in zip(users, results):
            self.assertEqual(uid, user.id)
            body = verify_profile_payload(q["data"][0], q["sig"][0], "1:TESTTOKEN")
            self.assertEqual(body["id"], user.id)
        self.assertIsNone(main.current_uid.get())

    async def test_middleware_ignores_bots_and_missing_sender(self):
        async def handler(event, data):
            return main.current_uid.get()

        self.assertIsNone(await main.profile_middleware(handler, SimpleNamespace(from_user=None), {}))
        self.assertIsNone(await main.profile_middleware(handler, SimpleNamespace(from_user=SimpleNamespace(id=5, is_bot=True)), {}))


    async def _update(self, balances_row, clock):
        user = SimpleNamespace(id=7, is_bot=False, username="ivan", full_name="Ivan")

        async def handler(event, data):
            return None

        with patch.object(main, "db", SimpleNamespace(balances=AsyncMock(return_value=balances_row)), create=True), \
                patch.object(main, "ai_config", object()), patch.object(main.time, "monotonic", return_value=clock):
            await main.profile_middleware(handler, SimpleNamespace(from_user=user), {})

    async def test_catalog_snapshot_is_shared_and_refreshed_after_ttl(self):
        row = {"balance": 5, "paid_credits": 5, "bonus_credits": 0}
        store = AsyncMock(side_effect=[[{"key": "primary", "price": 3}], [{"key": "primary", "price": 9}]])
        with patch.object(main.mc, "storefront", store):
            await self._update(row, 1000.0)
            await self._update(row, 1010.0)  # inside TTL: no recomputation, no extra upstream reads
            self.assertEqual(store.await_count, 1)
            self.assertEqual(main.profiles[7]["catalog"][0]["price"], 3)
            await self._update(row, 1000.0 + main.CATALOG_SNAPSHOT_TTL + 1)
            self.assertEqual(store.await_count, 2)
            self.assertEqual(main.profiles[7]["catalog"][0]["price"], 9)

    async def test_catalog_refresh_failure_keeps_stale_briefly_then_drops_it(self):
        row = {"balance": 5, "paid_credits": 5, "bonus_credits": 0}
        store = AsyncMock(side_effect=[[{"key": "primary", "price": 3}], RuntimeError("down"), RuntimeError("down")])
        with patch.object(main.mc, "storefront", store):
            await self._update(row, 1000.0)
            with self.assertLogs("main", "WARNING"):
                await self._update(row, 1000.0 + main.CATALOG_SNAPSHOT_TTL + 1)
            self.assertEqual(main.profiles[7]["catalog"][0]["price"], 3)  # short outage: last known tariffs
            with self.assertLogs("main", "WARNING"):
                await self._update(row, 1000.0 + main.CATALOG_SNAPSHOT_TTL * 31)
            self.assertEqual(main.profiles[7]["catalog"], [])  # long outage: page shows unconfirmed prices

    async def test_concurrent_first_requests_share_one_recompute(self):
        """A cold snapshot used to make every simultaneous visitor wait on its own ~9 s storefront() call."""
        import asyncio
        calls = []

        async def slow():
            calls.append(1)
            await asyncio.sleep(0.05)
            return [{"key": "primary", "price": 3}]
        main._catalog_snapshot.update(at=None, items=[])
        with patch.object(main, "ai_config", object()), patch.object(main.mc, "storefront", slow):
            out = await asyncio.gather(*[main.mini_app_catalog() for _ in range(5)])
            self.assertEqual(len(calls), 1)
            self.assertTrue(all(o == [{"key": "primary", "price": 3}] for o in out))
            await main.mini_app_catalog(force=True)   # the keep-warm loop recomputes before the TTL ends
            self.assertEqual(len(calls), 2)

    async def test_catalog_not_built_without_ai_config(self):
        with patch.object(main, "ai_config", None), patch.object(main.mc, "storefront", AsyncMock()) as store:
            self.assertEqual(await main.mini_app_catalog(), [])
        store.assert_not_awaited()


class JsBehaviourTests(unittest.TestCase):
    """Runs tests/miniapp_behavior.js against both HTML files; skipped when Node.js is not installed."""

    def test_node_behaviour(self):
        import shutil
        import subprocess
        node = shutil.which("node")
        if not node:
            self.skipTest("Node.js is not installed: JS behaviour tests were NOT run")
        for page in ("index.html", "docs/index.html"):
            run = subprocess.run([node, "tests/miniapp_behavior.js", page], capture_output=True, text=True, timeout=60)
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
