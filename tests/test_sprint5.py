"""Sprint 5: compact auth, request schemas, one-time drafts, adaptive history."""
import json
import unittest
from datetime import datetime, timedelta, timezone

import chat_context as cc
import request_store
from mini_app import MAX_SENDDATA_BYTES, build_profile_url, build_token, parse_payload, verify_token, verify_webapp_sender
from test_mini_app import TOKEN, signed

RID = "abcdEFGH1234"


def raw(**fields):
    return json.dumps({"init_data": signed(), **fields})


class TokenAuthTests(unittest.TestCase):
    def test_token_roundtrip_and_size(self):
        token = build_token(7, TOKEN, now=1000)
        self.assertLess(len(token), 200)
        self.assertEqual(verify_token(token, TOKEN, now=1500), 7)

    def test_token_negative_cases(self):
        token = build_token(7, TOKEN, now=1000)
        version, body, sig = token.split(".")
        for bad in (f"{version}.{body}.{'0' * 32}", f"v2.{body}.{sig}", f"{version}.{body}x.{sig}", "", "garbage", token[:-1], f"{version}.{body}"):
            with self.assertRaises(ValueError):
                verify_token(bad, TOKEN, now=1500)
        with self.assertRaises(ValueError):
            verify_token(token, TOKEN, now=1000 + 3601)  # expired
        with self.assertRaises(ValueError):
            verify_token(token, TOKEN, now=1000 - 3600)  # issued in the future
        with self.assertRaises(ValueError):
            verify_token(token, "1:OTHER", now=1500)  # wrong bot secret
        with self.assertRaises(ValueError):
            verify_token(None, TOKEN)

    def test_sender_binding_with_token(self):
        payload = parse_payload(json.dumps({"action": "open_chat", "init_data": "", "token": build_token(7, TOKEN)}))
        self.assertEqual(verify_webapp_sender(payload, 7, TOKEN), 7)
        with self.assertRaises(ValueError):
            verify_webapp_sender(payload, 8, TOKEN)  # token of another user
        forged = dict(payload, token=build_token(8, "1:OTHER"))
        with self.assertRaises(ValueError):
            verify_webapp_sender(forged, 8, TOKEN)

    def test_invalid_init_data_is_not_bypassed_by_token(self):
        payload = parse_payload(json.dumps({"action": "open_chat", "init_data": "hash=bad&auth_date=1", "token": build_token(7, TOKEN)}))
        with self.assertRaises(ValueError):
            verify_webapp_sender(payload, 7, TOKEN)

    def test_token_is_in_url_and_url_is_compact(self):
        url = build_profile_url("https://example.com/app/", {"id": 7, "name": "x"}, TOKEN)
        self.assertIn("&tok=v1.", url)


class SchemaTests(unittest.TestCase):
    def test_text_request(self):
        out = parse_payload(raw(action="text_request", model="haiku", prompt=" hi ", request_id=RID))
        self.assertEqual((out["model"], out["prompt"], out["request_id"]), ("haiku", "hi", RID))

    def test_enhance_prompt(self):
        out = parse_payload(raw(action="enhance_prompt", target_type="video", target_model="seedance", text_model="primary", idea="cat", request_id=RID))
        self.assertEqual((out["target_model"], out["text_model"]), ("seedance", "primary"))

    def test_negative_schemas(self):
        bad = [
            dict(action="text_request", model="wan", prompt="x", request_id=RID),            # not a text model
            dict(action="text_request", model="primary", prompt="x"),                          # request_id required
            dict(action="text_request", model="primary", prompt="x", request_id="short"),
            dict(action="text_request", model="primary", prompt="x" * 3001, request_id=RID),
            dict(action="text_request", model="primary", prompt="  ", request_id=RID),
            dict(action="text_request", model="primary", prompt="x", request_id=RID, price=1),  # client price is never accepted
            dict(action="text_request", model=["primary"], prompt="x", request_id=RID),
            dict(action="enhance_prompt", target_type="photo", target_model="seedance", text_model="primary", idea="x", request_id=RID),
            dict(action="enhance_prompt", target_type="music", target_model="song", text_model="primary", idea="x", request_id=RID),
            dict(action="enhance_prompt", target_type="photo", target_model="flux", text_model="flux", idea="x", request_id=RID),
            dict(action="enhance_prompt", target_type="photo", target_model="flux", text_model="primary", idea="x" * 1001, request_id=RID),
            dict(action="enhance_prompt", target_type="photo", target_model="flux", text_model="primary", idea="x", request_id=RID, user_id=1),
            dict(action="enhance_prompt", target_type="photo", target_model="flux", text_model="primary", idea="x", request_id=RID, paid_only=False),
            dict(action="generate", type="photo", model="flux", prompt="x", request_id="bad id!"),
            dict(action="generate", type="photo", model="flux", prompt="x"),                    # replay key is mandatory
            dict(action="generate", type="photo", model="flux", prompt="x", request_id=None),
            dict(action="text_request", model="primary", prompt="x", request_id=None),         # null is not an id
            dict(action="enhance_prompt", target_type="photo", target_model="flux", text_model="primary", idea="x", request_id=None),
            dict(action="text_request", model="primary", prompt="x", request_id=12345678),
            dict(action="text_request", model="primary", prompt="x", request_id=""),
        ]
        for fields in bad:
            with self.assertRaises(ValueError, msg=fields):
                parse_payload(raw(**fields))

    def test_all_new_models_are_accepted_by_generate(self):
        for key in ("seedream", "gemini_image"):
            self.assertEqual(parse_payload(raw(action="generate", type="photo", model=key, prompt="x", request_id=RID))["model"], key)
        for key in ("seedance", "hailuo"):
            self.assertEqual(parse_payload(raw(action="generate", type="video", model=key, prompt="x", request_id=RID))["model"], key)

    def test_senddata_budget_enforced_on_server_in_utf8_bytes(self):
        ok = json.dumps({"action": "text_request", "model": "primary", "prompt": "я" * 900, "request_id": RID, "init_data": ""}, ensure_ascii=False)
        self.assertLessEqual(len(ok.encode()), MAX_SENDDATA_BYTES)
        parse_payload(ok)
        big = json.dumps({"action": "text_request", "model": "primary", "prompt": "я" * 2100, "request_id": RID, "init_data": ""}, ensure_ascii=False)
        self.assertGreater(len(big.encode()), MAX_SENDDATA_BYTES)
        self.assertLess(len(big), MAX_SENDDATA_BYTES)  # fewer characters than bytes: a char-count check would pass
        with self.assertRaises(ValueError):
            parse_payload(big)

    def test_max_realistic_payload_with_token_fits(self):
        body = json.dumps({"action": "enhance_prompt", "target_type": "video", "target_model": "seedance", "text_model": "primary",
                           "idea": "🎬" * 250, "request_id": "x" * 40, "init_data": "", "token": build_token(7, TOKEN)}, ensure_ascii=False)
        self.assertLessEqual(len(body.encode()), MAX_SENDDATA_BYTES)
        parse_payload(body)


class StoreTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        request_store._memory.clear()

    async def test_one_time_and_owner_bound(self):
        ident = await request_store.put("draft", 7, {"a": 1})
        self.assertIsNone(await request_store.take("draft", 8, ident))  # foreign user
        self.assertIsNone(await request_store.take("ctx", 7, ident))    # wrong namespace
        self.assertEqual(await request_store.peek("draft", 7, ident), {"a": 1})
        self.assertEqual(await request_store.take("draft", 7, ident), {"a": 1})
        self.assertIsNone(await request_store.take("draft", 7, ident))  # already used
        self.assertLessEqual(len(f"dg:{ident}:go".encode()), 64)

    async def test_ttl_expiry(self):
        ident = await request_store.put("draft", 7, {"a": 1})
        key = f"gs:draft:7:{ident}"
        request_store._memory[key] = (request_store._memory[key][0], 0)  # expired
        self.assertIsNone(await request_store.take("draft", 7, ident))
        self.assertEqual(request_store.TTL, 900)

    async def test_parallel_take_returns_data_once(self):
        import asyncio
        ident = await request_store.put("draft", 7, {"a": 1})
        results = await asyncio.gather(*(request_store.take("draft", 7, ident) for _ in range(5)))
        self.assertEqual(sum(r is not None for r in results), 1)


def turns(n, size=10):
    """n messages (n even), alternating user/assistant, each `size` chars."""
    return [{"id": i, "role": "user" if i % 2 == 0 else "assistant", "content": "x" * size} for i in range(n)]


class HistoryTests(unittest.TestCase):
    def test_limits_table(self):
        mass, flag = cc.POLICIES["mass_text"], cc.POLICIES["flagship_text"]
        self.assertEqual((mass.base.messages, mass.base.tokens, mass.idle_hours, mass.extended.messages, mass.extended.tokens), (16, 8000, 24, 32, 16000))
        self.assertEqual((flag.base.messages, flag.base.tokens, flag.idle_hours, flag.extended.messages, flag.extended.tokens), (30, 24000, 48, 60, 48000))

    def test_message_limit_boundaries(self):
        for category, limit in (("mass_text", 16), ("flagship_text", 30)):
            at = cc.plan(turns(limit), category, extension_priceable=True)
            self.assertFalse(at.over_base)
            self.assertEqual(len(at.base), limit)
            over = cc.plan(turns(limit + 2), category, extension_priceable=True)
            self.assertTrue(over.over_base)
            self.assertEqual(len(over.base), limit)
            self.assertEqual(over.base[0]["role"], "user")  # whole pairs only, oldest dropped
            self.assertEqual(len(over.extended), limit + 2)

    def test_token_limit_applies_together_with_message_limit(self):
        big = turns(10, size=1800)  # ~900 tokens per message -> exceeds 8000 tokens before 16 messages
        plan = cc.plan(big, "mass_text", extension_priceable=True)
        self.assertTrue(plan.over_base)
        self.assertLess(len(plan.base), 10)
        self.assertLessEqual(cc.history_tokens(plan.base), 8000)
        self.assertGreater(len(plan.extended), len(plan.base))
        self.assertLessEqual(cc.history_tokens(plan.extended), 16000)

    def test_never_exceeds_extended_limits_even_with_huge_history(self):
        plan = cc.plan(turns(400, size=500), "flagship_text", extension_priceable=True)
        self.assertLessEqual(len(plan.extended), 60)
        self.assertLessEqual(cc.history_tokens(plan.extended), 48000)

    def test_extension_not_offered_when_not_priceable_or_not_larger(self):
        self.assertIsNone(cc.plan(turns(20), "mass_text", extension_priceable=False).extended)
        self.assertTrue(cc.plan(turns(20), "mass_text", extension_priceable=False).over_base)

    def test_pairs_stay_whole_and_chronological(self):
        rows = turns(6)
        rows.append({"id": 99, "role": "user", "content": "orphan"})  # unanswered user turn is not context
        selected, dropped = cc.select(rows, cc.Limits(4, 10 ** 6))
        self.assertTrue(dropped)
        self.assertEqual([m["role"] for m in selected], ["user", "assistant", "user", "assistant"])

    def test_idle_reset_boundaries(self):
        now = datetime(2026, 1, 10, tzinfo=timezone.utc)
        self.assertFalse(cc.is_idle(now - timedelta(hours=24), now, "mass_text"))
        self.assertTrue(cc.is_idle(now - timedelta(hours=24, seconds=1), now, "mass_text"))
        self.assertFalse(cc.is_idle(now - timedelta(hours=48), now, "flagship_text"))
        self.assertTrue(cc.is_idle(now - timedelta(hours=48, seconds=1), now, "flagship_text"))
        self.assertFalse(cc.is_idle(now - timedelta(hours=30), now, "flagship_text"))
        self.assertFalse(cc.is_idle(None, now, "mass_text"))

    def test_max_cost_is_cache_miss_upper_bound_and_grows_with_context(self):
        rates = (Decimal_("0.000003"), Decimal_("0.000015"))
        small = cc.max_cost_usd(rates, turns(2), "q")
        large = cc.max_cost_usd(rates, turns(60, size=500), "q")
        self.assertGreater(large, small)
        self.assertGreaterEqual(small, rates[1] * cc.MAX_OUTPUT_TOKENS)


def Decimal_(value):
    from decimal import Decimal
    return Decimal(value)


if __name__ == "__main__":
    unittest.main()


# ---------------------------------------------------------------- review fixes (PR #17)
import importlib.util
from decimal import Decimal
from pathlib import Path

import database
import models_catalog as mc
import openrouter_pricing as orp
from pricing import api_cost

ROOT = Path(__file__).resolve().parent.parent


def load_migration(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "migrations" / "versions" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class MigrationTests(unittest.TestCase):
    def test_0006_keeps_claims_and_estimate_flag_and_chains_from_0005(self):
        migration = load_migration("0006_sprint5_slots_claims")
        self.assertEqual(migration.down_revision, "0005_antifraud_referrals")
        text = " ".join(migration.STATEMENTS)
        self.assertIn("request_claims", text)
        self.assertIn("api_usd_estimated", text)
        self.assertIn("PRIMARY KEY (user_id, request_id)", text)
        with self.assertRaises(RuntimeError):
            migration.downgrade()

    def test_0007_adds_haiku_slot_and_keeps_removed_slots_valid(self):
        migration = load_migration("0007_haiku_slot")
        self.assertEqual(migration.down_revision, "0006_sprint5_slots_claims")
        self.assertIn("haiku", migration.SLOTS)
        for old in ("gpt", "gemini", "qwen", "sonar", "o3mini", "gemini_pro", "grok"):
            self.assertIn(old, migration.SLOTS)  # stored rows must not violate the constraint; code falls back to primary
        check = next(x for x in migration.STATEMENTS if "ADD CONSTRAINT preferences_model_slot_check" in x)
        for slot in migration.SLOTS:
            self.assertIn(f"'{slot}'", check)
        with self.assertRaises(RuntimeError):
            migration.downgrade()

    def test_0010_adds_astra_slot_and_keeps_every_older_slot(self):
        migration = load_migration("0010_astra_slot")
        old = load_migration("0007_haiku_slot")
        self.assertEqual(migration.down_revision, "0009_telegram_challenges")
        self.assertTrue(set(old.SLOTS) < set(migration.SLOTS))
        self.assertTrue({"primary", "haiku", "r1", "gpt4o", "claude", "astra"} <= set(migration.SLOTS))
        check = next(x for x in migration.STATEMENTS if "ADD CONSTRAINT preferences_model_slot_check" in x)
        self.assertIn("'astra'", check)
        with self.assertRaises(RuntimeError):
            migration.downgrade()

    def test_0019_adds_qwen_slots_and_keeps_every_older_slot(self):
        migration = load_migration("0019_qwen_slots")
        old = load_migration("0010_astra_slot")
        self.assertEqual(migration.down_revision, "0018_finance_stage_b")
        self.assertTrue(set(old.SLOTS) < set(migration.SLOTS))
        with self.assertRaises(RuntimeError):
            migration.downgrade()

    def test_0021_adds_the_2026_12_text_slots(self):
        migration = load_migration("0021_more_text_slots")
        self.assertEqual(migration.down_revision, "0020_miniapp_intake")
        self.assertTrue(set(load_migration("0019_qwen_slots").SLOTS) < set(migration.SLOTS))
        with self.assertRaises(RuntimeError):
            migration.downgrade()

    def test_0023_covers_every_text_slot_of_the_catalog(self):
        migration = load_migration("0023_search_text_slots")
        self.assertEqual(migration.down_revision, "0022_trends_and_private_share")
        self.assertTrue(set(load_migration("0021_more_text_slots").SLOTS) < set(migration.SLOTS))
        self.assertTrue(set(mc.TEXT_BY_KEY) <= set(load_migration("0051_claude55_slots").SLOTS))
        self.assertTrue({"sonar_web", "sonar_pro_web"} <= set(migration.SLOTS))
        with self.assertRaises(RuntimeError):
            migration.downgrade()

    def test_alembic_has_single_head(self):
        revisions = {}
        for path in (ROOT / "migrations" / "versions").glob("0*.py"):
            module = load_migration(path.stem)
            revisions[module.revision] = module.down_revision
        heads = set(revisions) - set(revisions.values())
        self.assertEqual(heads, {database.SCHEMA_REVISION})

    def test_app_role_may_use_claims_table(self):
        import deploy_db
        self.assertEqual(set(deploy_db.TABLES["request_claims"]), {"SELECT", "INSERT", "UPDATE", "DELETE"})

    def test_claim_retention_outlives_every_credential(self):
        self.assertGreater(database.CLAIM_RETENTION_HOURS * 3600, 3600)  # initData / token / profile max age
        from mini_app import TOKEN_TTL
        self.assertGreater(database.CLAIM_RETENTION_HOURS * 3600, TOKEN_TTL)


class CostAndWindowTests(unittest.TestCase):
    def test_api_cost_separates_actual_from_estimate(self):
        rates = (Decimal("0.000003"), Decimal("0.000015"))
        self.assertEqual(api_cost({"cost": 0.002}, rates, Decimal("0.014")), (Decimal("0.002"), False))
        usd, estimated = api_cost({"prompt_tokens": 1000, "completion_tokens": 100}, rates, Decimal("0.014"))
        self.assertTrue(estimated)
        self.assertEqual(usd, Decimal("0.003") + Decimal("0.0015") + Decimal("0.014"))  # search surcharge included
        self.assertEqual(api_cost({"cost": -1, "prompt_tokens": 1}, rates)[1], True)
        self.assertEqual(api_cost(None, rates, 0), (Decimal(0), True))

    def test_ceiling_uses_cache_write_reasoning_and_context(self):
        cat = orp.parse_models({"data": [{"id": "a/b", "context_length": 200000, "pricing": {
            "prompt": "0.000003", "completion": "0.000015", "input_cache_write": "0.00000375",
            "internal_reasoning": "0.00002", "request": "0.001", "web_search": "0.005"}}]})
        inp, out, request, window, search = orp.ceiling(cat, "a/b")
        self.assertEqual((inp, out, request, window, search), (Decimal("0.00000375"), Decimal("0.00002"), Decimal("0.001"), 200000, Decimal("0.005")))
        self.assertIsNone(orp.ceiling(cat, "x/y"))
        self.assertIsNone(orp.ceiling({"a/b": {"prompt": "1"}}, "a/b"))

    def test_worst_case_tokens_never_below_bytes(self):
        for text in ("hello", "привет", "🎬" * 50, "漢字" * 40):
            self.assertGreaterEqual(cc.worst_tokens(text), len(text.encode()))
            self.assertGreaterEqual(cc.worst_tokens(text), cc.estimate_tokens(text) - 4)

    def test_max_cost_includes_request_fee_and_dominates_estimate(self):
        rates = (Decimal("0.000004"), Decimal("0.00002"))
        ctx = turns(20, size=400)
        plain = cc.max_cost_usd(rates, ctx, "q")
        with_fee = cc.max_cost_usd(rates, ctx, "q", request_usd=Decimal("0.014"))
        self.assertEqual(with_fee - plain, Decimal("0.014"))
        estimate = rates[0] * (cc.history_tokens(ctx) + cc.estimate_tokens("q")) + rates[1] * cc.MAX_OUTPUT_TOKENS
        self.assertGreater(plain, estimate)

    def test_window_trims_oldest_pairs_and_never_overflows(self):
        ctx = turns(40, size=2000)  # ~2 KB per message
        window = 20000
        fitted, trimmed = cc.fit_window(ctx, "вопрос", window)
        self.assertTrue(trimmed)
        self.assertEqual(len(fitted) % 2, 0)
        self.assertLessEqual(cc.SYSTEM_TOKENS + cc.worst_history_tokens(fitted) + cc.worst_tokens("вопрос") + cc.MAX_OUTPUT_TOKENS, window)
        self.assertEqual(cc.fit_window(ctx, "q", None), (ctx, False))
        self.assertEqual(cc.fit_window(ctx, "q", 100)[0], [])  # window too small even for one pair

    def test_small_window_forces_choice_and_blocks_pointless_extension(self):
        ctx = turns(10, size=1000)
        plan = cc.plan(ctx, "mass_text", extension_priceable=True, window=9000, prompt="q")
        self.assertTrue(plan.over_base)  # base limits alone would fit 10 messages, the window does not
        self.assertLess(len(plan.base), 10)
        self.assertIsNone(plan.extended)  # the extended selection cannot be larger than what the window allows
        roomy = cc.plan(ctx, "mass_text", extension_priceable=True, window=200000, prompt="q")
        self.assertFalse(roomy.over_base)
