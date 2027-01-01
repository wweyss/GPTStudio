"""Sprint 4 without a database: bonus claim flow, referrals, OpenRouter monitor, /stats, Mini App catalog sync."""
import base64
import json
import os
import re
import unittest
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from urllib.parse import parse_qs, urlsplit

import main
import models_catalog as mc
import openrouter_monitor as om
from ai_provider import AIConfig
from database import PaymentResult
from mini_app import build_profile_url, verify_profile_payload
from pricing import bonus_risk_usd

ROOT = Path(__file__).resolve().parent.parent


def user(uid=7):
    return SimpleNamespace(id=uid, username="u", full_name="User")


def callback(uid=7):
    return SimpleNamespace(from_user=user(uid), data="bonus:claim", answer=AsyncMock(), bot=MagicMock(),
                           message=SimpleNamespace(answer=AsyncMock()))


class BonusClaimTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        main.db = MagicMock()
        main.db.ensure_user = AsyncMock(return_value=0)
        main.db.balances = AsyncMock(return_value={"paid_credits": 0, "bonus_credits": 50, "balance": 50})
        main.db.claim_welcome_bonus = AsyncMock(return_value=True)
        main.db.welcome_bonus_claimed = AsyncMock(return_value=False)
        main.profiles.clear()
        patcher = patch.object(main, "menu", lambda: None)
        patcher.start()
        self.addCleanup(patcher.stop)

    async def test_start_gives_no_credits_and_offers_claim_button(self):
        msg = SimpleNamespace(from_user=user(), answer=AsyncMock())
        with patch.object(main, "navigate", AsyncMock()):
            await main.welcome(msg)
        main.db.claim_welcome_bonus.assert_not_awaited()
        msg.answer.assert_awaited_once()
        first = msg.answer.await_args_list[0]
        button = first.kwargs["reply_markup"].inline_keyboard[0][0]
        self.assertEqual((button.text, button.callback_data), ("🎁 Забрать 250 монеток", "bonus:claim"))

    async def test_claimed_user_sees_no_claim_button(self):
        main.db.welcome_bonus_claimed.return_value = True
        msg = SimpleNamespace(from_user=user(), answer=AsyncMock())
        with patch.object(main, "navigate", AsyncMock()):
            await main.welcome(msg)
        self.assertEqual(len(msg.answer.await_args_list), 1)

    async def test_without_required_channel_bonus_is_granted_at_once(self):
        cb = callback()
        with patch.dict(os.environ, {}, clear=True):
            await main.claim_bonus(cb)
        main.db.claim_welcome_bonus.assert_awaited_once_with(7)
        self.assertIn("Зачислено", cb.message.answer.await_args.args[0])

    async def test_unsubscribed_user_gets_subscribe_button_and_no_bonus(self):
        cb = callback()
        cb.bot.get_chat_member = AsyncMock(return_value=SimpleNamespace(status="left"))
        env = {"REQUIRED_CHANNEL_ID": "-100123", "REQUIRED_CHANNEL_URL": "https://t.me/+invite"}
        with patch.dict(os.environ, env, clear=True):
            await main.claim_bonus(cb)
        cb.bot.get_chat_member.assert_awaited_once_with(-100123, 7)
        main.db.claim_welcome_bonus.assert_not_awaited()
        rows = cb.message.answer.await_args.kwargs["reply_markup"].inline_keyboard
        self.assertEqual(rows[0][0].url, "https://t.me/+invite")
        self.assertEqual(rows[1][0].callback_data, "bonus:claim")

    async def test_subscribed_member_gets_bonus(self):
        cb = callback()
        cb.bot.get_chat_member = AsyncMock(return_value=SimpleNamespace(status="member"))
        with patch.dict(os.environ, {"REQUIRED_CHANNEL_ID": "@studio_chat"}, clear=True):
            await main.claim_bonus(cb)
        cb.bot.get_chat_member.assert_awaited_once_with("@studio_chat", 7)
        main.db.claim_welcome_bonus.assert_awaited_once_with(7)

    async def test_membership_check_failure_does_not_grant(self):
        cb = callback()
        cb.bot.get_chat_member = AsyncMock(side_effect=main.TelegramAPIError(method=MagicMock(), message="no chat"))
        with patch.dict(os.environ, {"REQUIRED_CHANNEL_ID": "-100123"}, clear=True):
            await main.claim_bonus(cb)
        main.db.claim_welcome_bonus.assert_not_awaited()
        self.assertTrue(cb.answer.await_args.kwargs["show_alert"])

    async def test_second_claim_is_refused(self):
        main.db.claim_welcome_bonus.return_value = False
        cb = callback()
        with patch.dict(os.environ, {}, clear=True):
            await main.claim_bonus(cb)
        self.assertIn("уже получен", cb.message.answer.await_args.args[0])


class ReferralHandlerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        main.db = MagicMock()
        main.db.ensure_user = AsyncMock(return_value=0)
        main.db.balances = AsyncMock(return_value={"paid_credits": 100, "bonus_credits": 20, "balance": 120})
        main.db.welcome_bonus_claimed = AsyncMock(return_value=True)
        main.db.bonus_expiry = AsyncMock(return_value=None)
        main.db.wallet_overview = AsyncMock(return_value={"bonus_permanent": 0, "bonus_expiring": 0, "bonus_expires_at": None, "reserved": 0, "reconciling": 0})
        main.db.ledger = AsyncMock(return_value=[])
        main.profiles.clear()
        patcher = patch.object(main, "menu", lambda: None)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_start_argument_parsing(self):
        self.assertEqual(main.referrer_from_args("ref_12345"), 12345)
        for bad in (None, "", "ref_", "ref_abc", "ref_-5", "x_12", "ref_0", f"ref_{2**63}"):
            self.assertIsNone(main.referrer_from_args(bad))

    async def test_start_passes_referrer_to_registration(self):
        msg = SimpleNamespace(from_user=user(), answer=AsyncMock(), text="/start ref_99")
        with patch.object(main, "navigate", AsyncMock()):
            await main.start(msg, SimpleNamespace(args="ref_99"))
        main.db.ensure_user.assert_awaited_once_with(7, "u", 99)

    async def test_wallet_has_invite_button(self):
        msg = SimpleNamespace(from_user=user(), answer=AsyncMock())
        with patch.object(main, "navigate", AsyncMock()):
            await main.wallet(msg)
        rows = msg.answer.await_args.kwargs["reply_markup"].inline_keyboard
        self.assertIn(("👥 Пригласить друга (+🪙 20)", "ref:invite"), [(b.text, b.callback_data) for r in rows for b in r])

    async def test_invite_link_format(self):
        main._bot_username.clear()
        cb = callback(55)
        cb.bot.get_me = AsyncMock(return_value=SimpleNamespace(username="gpt_studio_bot"))
        await main.invite_friend(cb)
        self.assertIn("https://t.me/gpt_studio_bot?start=ref_55", cb.message.answer.await_args.args[0])

    async def test_payment_reward_notifies_referrer(self):
        main.db.credit_stars_payment = AsyncMock(return_value=PaymentResult(True, 99))
        pay = SimpleNamespace(invoice_payload="topup:p1000:7", currency="XTR", total_amount=main.PACKAGES["p1000"].stars, telegram_payment_charge_id="c1")
        msg = SimpleNamespace(from_user=user(), successful_payment=pay, answer=AsyncMock(),
                              bot=SimpleNamespace(send_message=AsyncMock()))
        await main.successful_payment(msg)
        self.assertEqual(msg.bot.send_message.await_args.args[0], 99)
        self.assertIn("Бонус за приглашение", msg.answer.await_args.args[0])

    async def test_payment_without_referrer_sends_no_notice(self):
        main.db.credit_stars_payment = AsyncMock(return_value=PaymentResult(True))
        pay = SimpleNamespace(invoice_payload="topup:p1000:7", currency="XTR", total_amount=75, telegram_payment_charge_id="c1")
        msg = SimpleNamespace(from_user=user(), successful_payment=pay, answer=AsyncMock(),
                              bot=SimpleNamespace(send_message=AsyncMock()))
        await main.successful_payment(msg)
        msg.bot.send_message.assert_not_awaited()
        self.assertNotIn("Бонус за приглашение", msg.answer.await_args.args[0])

    def test_payment_result_truthiness(self):
        self.assertTrue(PaymentResult(True, 5))
        self.assertFalse(PaymentResult(False))


class OpenRouterMonitorTests(unittest.IsolatedAsyncioTestCase):
    def test_parse_balance(self):
        self.assertEqual(om.parse_balance(om.CREDITS_URL, {"data": {"total_credits": 25.5, "total_usage": "10.25"}}), Decimal("15.25"))
        self.assertEqual(om.parse_balance(om.KEY_URL, {"data": {"limit_remaining": 7}}), Decimal(7))
        for url, bad in ((om.CREDITS_URL, {"data": {"total_credits": 5}}), (om.KEY_URL, {"data": {"limit_remaining": None}}),
                         (om.CREDITS_URL, []), (om.KEY_URL, {"data": {"limit_remaining": True}})):
            self.assertIsNone(om.parse_balance(url, bad))

    def test_threshold_from_env(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(om.threshold_usd(), Decimal(10))
        with patch.dict(os.environ, {"OPENROUTER_LOW_BALANCE_USD": "25.5"}, clear=True):
            self.assertEqual(om.threshold_usd(), Decimal("25.5"))
        with patch.dict(os.environ, {"OPENROUTER_LOW_BALANCE_USD": "abc"}, clear=True):
            self.assertEqual(om.threshold_usd(), Decimal(10))

    def test_should_alert_rules(self):
        t = Decimal(10)
        self.assertTrue(om.should_alert(Decimal("9.99"), t, None, 0))
        self.assertFalse(om.should_alert(Decimal(10), t, None, 0))
        self.assertFalse(om.should_alert(None, t, None, 0))
        self.assertFalse(om.should_alert(Decimal(1), t, 100, 100 + 6 * 3600 - 1))
        self.assertTrue(om.should_alert(Decimal(1), t, 100, 100 + 6 * 3600))

    async def test_alert_sent_once_per_six_hours(self):
        state, sent, now = {}, [], [1000.0]
        notify = AsyncMock(side_effect=lambda text: sent.append(text))
        fetch = AsyncMock(return_value=Decimal("4.20"))
        with patch.dict(os.environ, {}, clear=True):
            self.assertTrue(await om.check_once("k", notify, state, fetch=fetch, clock=lambda: now[0]))
            now[0] += 3600
            self.assertFalse(await om.check_once("k", notify, state, fetch=fetch, clock=lambda: now[0]))
            now[0] += 6 * 3600
            self.assertTrue(await om.check_once("k", notify, state, fetch=fetch, clock=lambda: now[0]))
        self.assertEqual(len(sent), 2)
        self.assertIn("$4.20", sent[0])
        self.assertNotIn("openrouter", sent[0].lower())
        self.assertIn("AI-провайдера", sent[0])

    async def test_no_alert_when_balance_ok_or_unknown(self):
        notify = AsyncMock()
        with patch.dict(os.environ, {}, clear=True):
            for value in (Decimal(50), None):
                self.assertFalse(await om.check_once("k", notify, {}, fetch=AsyncMock(return_value=value)))
        notify.assert_not_awaited()

    async def test_fetch_falls_back_to_key_endpoint(self):
        async def fake_get(session, url, key):
            if url == om.CREDITS_URL:
                raise ValueError("OpenRouter HTTP 403")
            return {"data": {"limit_remaining": 12.5}}
        with patch.object(om, "_get", fake_get):
            self.assertEqual(await om.fetch_balance("k"), Decimal("12.5"))

    async def test_fetch_never_raises(self):
        with patch.object(om, "_get", AsyncMock(side_effect=OSError)):
            self.assertIsNone(await om.fetch_balance("k"))

    def test_monitor_starts_only_with_key_and_admins(self):
        with patch.dict(os.environ, {"ADMIN_IDS": "1"}, clear=True):
            self.assertIsNone(main.start_balance_monitor(MagicMock()))
        with patch.dict(os.environ, {}, clear=True):
            self.assertIsNone(main.start_balance_monitor(MagicMock()))


class AdminStatsTests(unittest.IsolatedAsyncioTestCase):
    STATS = {"users": 10, "stars_all": 750, "sold_all": 1000, "stars_24h": 75, "sold_24h": 100,
             "api_usd_all": Decimal("2.5"), "api_usd_24h": Decimal("0.5"), "bonus_credits": 400, "bonus_holders": 8}

    def test_bonus_risk_formula(self):
        # 400 credits * 0.10 RUB * (1 - 0.78) / (90 * 1.035 * 1.055 * 1.15)
        self.assertAlmostEqual(float(bonus_risk_usd(400, 90)), 400 * 0.10 * 0.22 / (90 * 1.035 * 1.055 * 1.15), places=6)
        self.assertEqual(bonus_risk_usd(0, 90), 0)

    def test_report_contents(self):
        text = main.format_stats(self.STATS, Decimal(90), Decimal("42.5"))
        for part in ("750 ⭐", "100.00 ₽", "$2.5000", "$0.5000", "$42.50", "🪙 400", "8 польз.", "$"):
            self.assertIn(part, text)
        self.assertNotIn("openrouter", text.lower())
        self.assertIn("Остаток на счёте AI-провайдера", text)
        # margin = 100 RUB - 2.5 USD * 90 * 1.035
        self.assertIn(f"{100 - 2.5 * 90 * 1.035:.2f} ₽", text)
        self.assertIn("н/д", main.format_stats(self.STATS, Decimal(90), None))

    async def test_only_admins_get_stats(self):
        main.db = MagicMock()
        main.db.admin_stats = AsyncMock(return_value=self.STATS)
        msg = SimpleNamespace(from_user=user(5), answer=AsyncMock())
        with patch.dict(os.environ, {"ADMIN_IDS": "1, 2"}, clear=True):
            await main.admin_stats(msg)
        main.db.admin_stats.assert_not_awaited()
        self.assertEqual(msg.answer.await_args.args[0], "Команда недоступна.")
        msg = SimpleNamespace(from_user=user(2), answer=AsyncMock())
        with patch.dict(os.environ, {"ADMIN_IDS": "1, 2"}, clear=True), patch.object(main, "ai_config", AIConfig("k")), \
             patch.object(main.openrouter_monitor, "fetch_balance", AsyncMock(return_value=Decimal("33"))), \
             patch.object(main, "get_usd_rub", AsyncMock(return_value=Decimal(90))):
            await main.admin_stats(msg)
        self.assertIn("$33.00", msg.answer.await_args.args[0])


class MiniAppCatalogSyncTests(unittest.IsolatedAsyncioTestCase):
    async def storefront(self):
        with patch.object(mc.openrouter_pricing, "get_catalog", AsyncMock(return_value=None)), \
             patch.object(mc.openrouter_pricing, "get_media_catalog", AsyncMock(return_value=None)), \
             patch.object(mc, "get_usd_rub", AsyncMock(return_value=Decimal(90))), patch.dict(os.environ, {}, clear=True):
            return await mc.storefront()

    async def test_storefront_mirrors_registry(self):
        items = {i["key"]: i for i in await self.storefront()}
        self.assertEqual(set(items), set(mc.ALL) - {mc.RMBG_LOCAL.key})   # the browser-side cutout is not a storefront model
        for key, spec in ((k, v) for k, v in mc.ALL.items() if v is not mc.RMBG_LOCAL):
            item = items[key]
            self.assertEqual((item["name"], item["desc"], item["glyph"], item["kind"], item["brand"]), (spec.title, spec.desc, spec.glyph, spec.kind, spec.brand))
            cheap = mc.bonus_media(spec, item["price"])   # photo / music / voice that fits the 250-coin welcome pack may use bonus coins
            self.assertEqual(item["paid_only"], spec.paid_only and not cheap)
            self.assertEqual(item["bonus_ok"], not spec.paid_only or cheap)
            self.assertIsInstance(item["price"], int)
        self.assertEqual([k for k, i in items.items() if i["bonus_ok"] and mc.ALL[k].bonus_ok], ["primary", "haiku", "qwen3", "deepseek_flash", "qwen4_fast", "sonar_web", "faceswap_photo", "bg_remove", "upscale_4k", "watermark_remove"])   # the static bonus models; the cheap media are added by price
        self.assertTrue(all(i["from"] for i in items.values() if i["kind"] == "text"))
        self.assertFalse(any(i["from"] for i in items.values() if i["kind"] != "text"))
        self.assertTrue(items["edit_speed"]["paid_only"] and items["edit_quality"]["paid_only"])
        self.assertEqual(items["edit_speed"]["hint"], "мгновенная правка для соцсетей")

    async def test_compact_payload_is_signed_and_small(self):
        items = await self.storefront()
        packages = [["p1000", 100, 75], ["p2600", 300, 199], ["p5300", 650, 399], ["p11000", 1400, 799], ["p28500", 2800, 1499]]
        profile = {"v": 2, "id": 7_000_000_000, "name": "Я" * 32, "username": "u" * 32, "paid_credits": 123456,
                   "bonus_credits": 654321, "pk": packages, "c": mc.compact_catalog(items)}
        url = build_profile_url("https://example.github.io/GPTStudio/index.html", profile, "1234567890:" + "A" * 35)
        q = parse_qs(urlsplit(url).query)
        body = verify_profile_payload(q["data"][0], q["sig"][0], "1234567890:" + "A" * 35)
        self.assertEqual(body["c"], json.loads(json.dumps(profile["c"])))
        self.assertEqual(len(body["c"]), 29)
        self.assertLessEqual(len(url.encode("utf-8")), 4000)
        print("measured Mini App URL bytes:", len(url.encode("utf-8")))

    def test_html_static_meta_matches_registry_and_pages_identical(self):
        html = (ROOT / "index.html").read_text(encoding="utf-8")
        self.assertEqual(html, (ROOT / "docs" / "index.html").read_text(encoding="utf-8"))
        meta = html[html.index("/*META*/") + 8:html.index("/*END*/")]
        self.assertEqual(json.loads(meta), mc.static_meta())

    def test_html_has_no_hardcoded_prices_cdn_or_aggregator(self):
        html = (ROOT / "index.html").read_text(encoding="utf-8")
        for stale in ("Mistral", "GPT-OSS", "demoModels", "plannedModels", "В разработке", "OpenRouter", "openrouter"):
            self.assertNotIn(stale, html)
        script = html[html.rindex("<script>\n"):]
        self.assertNotIn("🟡", html)  # the flat yellow circle is replaced by the gold SVG coin (selects keep the 🪙 emoji)
        self.assertNotIn("model:'", script)
        external = re.findall(r"""(?:src|href)=["'](https?://[^"']+)""", html)
        self.assertEqual([u for u in external if not u.startswith("https://gptstudioai.ru/legal/")], ["https://telegram.org/js/telegram-web-app.js"])   # legal pages are the only own-site links
        self.assertEqual({u.rsplit("/", 1)[1] for u in external if u.startswith("https://gptstudioai.ru/legal/")}, {"offer", "tariffs", "privacy", "terms", "requisites"})
        self.assertNotIn("innerHTML", html)
        for need in ("d?.c", "d.catalog", "Доступно с бонусного счёта", "genKeys", "TextEncoder", "enhance_prompt", "text_request", "request_id", "✨ Улучшить текст запроса"):
            self.assertIn(need, html)
        for brand in ("openai", "anthropic", "google", "deepseek", "qwen", "perplexity", "grok", "flux", "kling", "camera", "editor", "music"):
            self.assertIn(f'id="b-{brand}"', html)


if __name__ == "__main__":
    unittest.main()
