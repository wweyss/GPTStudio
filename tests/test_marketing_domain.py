import os
import unittest
from unittest import mock
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from uuid import uuid4
from urllib.parse import parse_qs, urlsplit

from marketing.domain import (
    commander_ad_groups, direct_ad_params, EVENT_TYPES, PlacementInput, Touch, acquisition_touch, advertising_links,
    last_touch, parse_click_payload, placement_metrics, redirect_target,
    suspected_automation,
)


class MarketingDomainTests(unittest.TestCase):
    def setUp(self):
        self.campaign_id = uuid4()
        self.id = uuid4()
        self.click = uuid4()
        self.valid = {
            "campaign_id": str(self.campaign_id), "platform_name": "Канал",
            "utm_source": "telegram", "utm_medium": "paid_post",
            "spend_kopecks": 150000, "actual_views": 0,
            "published_at": "2026-12-18T12:00:00+03:00",
        }
        self.placement = dict(self.valid, id=self.id, campaign_name="Новый год")

    def test_validate_unknown_is_not_zero(self):
        parsed = PlacementInput.parse(self.valid)
        self.assertEqual(parsed.actual_views, 0)
        self.assertIsNone(parsed.planned_views)
        self.assertEqual(parsed.published_at.hour, 9)
        self.assertIsNone(PlacementInput.parse(dict(self.valid, spend_kopecks=None)).spend_kopecks)

    def test_reject_unsafe_and_invalid_values(self):
        for fields in ({"spend_kopecks": -1}, {"actual_views": True},
                       {"spend_kopecks": 0.1}, {"platform_url": "javascript:alert(1)"},
                       {"ad_url": "https://a:b@example.com"}, {"utm_source": " "},
                       {"published_at": "2026-12-18T12:00:00"}, {"unknown": "x"},
                       {"campaign_id": "not-uuid"}, {"platform_name": "a\nb"}):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                PlacementInput.parse(dict(self.valid, **fields))

    def test_three_instrumented_links(self):
        links = advertising_links("https://gptstudioai.ru", self.id)
        self.assertEqual(set(links), {"web", "bot", "miniapp"})
        for platform, url in links.items():
            self.assertEqual(url, f"https://gptstudioai.ru/r/{self.id.hex}/{platform}")

    def test_web_target_has_frozen_campaign_and_utm(self):
        url = redirect_target("https://gptstudioai.ru", "", "web", self.placement, self.click)
        p = urlsplit(url)
        self.assertEqual(p.hostname, "gptstudioai.ru")
        self.assertEqual(parse_qs(p.query)["utm_campaign"], ["Новый год"])
        self.assertEqual(parse_qs(p.query)["click_id"], [self.click.hex])

    def test_web_destination_is_allowlisted(self):
        url = redirect_target("https://gptstudioai.ru", "", "web", self.placement, self.click, "studio")
        self.assertEqual(urlsplit(url).path, "/studio")
        self.assertEqual(urlsplit(redirect_target("https://gptstudioai.ru", "", "web", self.placement, self.click)).path, "/")
        for bad in ("//evil.com", "https://evil.com", "/admin", "app"):
            with self.subTest(to=bad), self.assertRaises(ValueError):
                redirect_target("https://gptstudioai.ru", "", "web", self.placement, self.click, bad)

    def test_telegram_targets_and_parser(self):
        for platform, parameter in (("bot", "start"), ("miniapp", "startapp")):
            url = redirect_target("https://gptstudioai.ru", "GPTStudioBot", platform, self.placement, self.click)
            payload = parse_qs(urlsplit(url).query)[parameter][0]
            self.assertLessEqual(len(payload), 64)
            self.assertEqual(parse_click_payload(payload), self.click)
        for payload in ("ref_123", "weblogin_1", "ad_42", "ad_c_invalid", None):
            self.assertIsNone(parse_click_payload(payload))

    def test_redirect_is_not_open_redirect(self):
        for platform, base, bot in (
            ("other", "https://gptstudioai.ru", "GPTStudioBot"),
            ("web", "https://gptstudioai.ru@evil.test/", "GPTStudioBot"),
            ("bot", "https://gptstudioai.ru", "https://evil.test"),
            ("miniapp", "http://gptstudioai.ru", "GPTStudioBot"),
        ):
            with self.subTest(platform=platform, base=base, bot=bot), self.assertRaises(ValueError):
                redirect_target(base, bot, platform, self.placement, self.click)

    def test_preview_heuristic(self):
        self.assertTrue(suspected_automation({"User-Agent": "TelegramBot (like TwitterBot)"}))
        self.assertTrue(suspected_automation({"User-Agent": "Mozilla", "Sec-Purpose": "prefetch"}))
        self.assertTrue(suspected_automation({}))
        self.assertFalse(suspected_automation({"User-Agent": "Mozilla/5.0"}))

    def test_first_touch_window_existing_accounts_and_later_touches(self):
        registered = datetime(2026, 12, 18, tzinfo=timezone.utc)
        oldest = Touch(uuid4(), registered - timedelta(days=31), uuid4())
        first = Touch(uuid4(), registered - timedelta(days=30), uuid4())
        second = Touch(uuid4(), registered - timedelta(days=1), uuid4())
        after = Touch(uuid4(), registered + timedelta(days=1), uuid4())
        self.assertEqual(acquisition_touch(registered, [after, oldest, second, first]), first)
        self.assertEqual(last_touch([first, second, after]), after)
        self.assertIsNone(acquisition_touch(registered, [after, oldest]))
        # Merged account's earlier real registration cannot be reassigned to a newer ad.
        self.assertIsNone(acquisition_touch(registered - timedelta(days=35), [first, second, after]))

    def test_exact_metrics_and_unknown(self):
        values = placement_metrics(spend_kopecks=1000000, views=10000, clicks=500,
                                  unique_visitors=400, registrations=80, activations=40,
                                  new_payers=20, payers=25, revenue_kopecks=1800000,
                                  margin_kopecks=800000)
        expected = {"cpm_rub": 1000, "ctr_pct": 5, "cpc_rub": 20, "cpl_rub": 125,
                    "cpa_rub": 250, "cac_rub": 500, "cr_registration_pct": 20,
                    "cr_activation_pct": 50, "cr_payment_pct": 25, "arppu_rub": 720,
                    "roas_pct": 180, "romi_pct": -20}
        self.assertEqual(values, {k: Decimal(v) for k, v in expected.items()})
        self.assertTrue(all(v is None for v in placement_metrics().values()))
        self.assertEqual(placement_metrics(spend_kopecks=0, clicks=4)["cpc_rub"], 0)
        self.assertIsNone(placement_metrics(spend_kopecks=10, clicks=0)["cpc_rub"])
        self.assertIsNone(placement_metrics(spend_kopecks=0, revenue_kopecks=50)["roas_pct"])

    def test_derived_events_not_duplicate_financial_events(self):
        self.assertNotIn("first_payment", EVENT_TYPES)
        self.assertNotIn("repeat_payment", EVENT_TYPES)
        self.assertNotIn("first_generation", EVENT_TYPES)
        self.assertIn("topup_completed", EVENT_TYPES)


class DirectAdParamsTests(unittest.TestCase):
    def test_utm_identity_is_cleaned_and_defaults_are_filled(self):
        got = direct_ad_params({"utm_source": " yandex ", "utm_medium": "cpc", "utm_campaign": "Зима 2027", "utm_content": "ban-1", "utm_term": "<b>x</b>"})
        self.assertEqual(got, {"utm_source": "yandex", "utm_medium": "cpc", "campaign": "Зима 2027", "utm_content": "ban-1", "utm_term": None})
        self.assertEqual(direct_ad_params({"utm_source": "ya", "utm_medium": "cpc"})["utm_source"], "yandex")
        got = direct_ad_params({"utm_source": "vk"})
        self.assertEqual((got["utm_medium"], got["campaign"]), ("unknown", "Прямая реклама: vk"))

    def test_bare_click_ids_map_to_their_platform_and_nothing_else_is_tracked(self):
        self.assertEqual(direct_ad_params({"yclid": "123"})["utm_source"], "yandex")
        self.assertEqual(direct_ad_params({"gclid": "abc"})["utm_medium"], "cpc")
        self.assertIsNone(direct_ad_params({}))
        self.assertIsNone(direct_ad_params({"ref": "WEB-1"}))
        self.assertIsNone(direct_ad_params({"utm_source": "<script>", "yclid": "1"}))   # an invalid source is never replaced by a guess
        self.assertEqual(len(direct_ad_params({"utm_source": "a" * 500})["utm_source"]), 100)

class DirectCampaignMergeTests(unittest.TestCase):
    """MARKETING_DIRECT_CAMPAIGN: sitelinks and stray campaign names of a Yandex ad belong to the one real Direct campaign."""
    MAIN = {"MARKETING_DIRECT_CAMPAIGN": "718161297"}

    def visit(self, **query):
        with mock.patch.dict(os.environ, self.MAIN):
            return direct_ad_params({"utm_source": "yandex", "utm_medium": "cpc", **query})

    def test_sitelink_joins_the_main_campaign_and_keeps_its_name_as_content(self):
        got = self.visit(utm_campaign="sitelink_video")
        self.assertEqual((got["campaign"], got["utm_content"]), ("718161297", "sitelink_video"))

    def test_an_ad_id_in_content_is_never_replaced(self):
        got = self.visit(utm_campaign="karty", utm_content="1931171227912017490")
        self.assertEqual((got["campaign"], got["utm_content"]), ("718161297", "1931171227912017490"))

    def test_numeric_direct_campaign_id_and_the_bare_fallback(self):
        self.assertEqual(self.visit(utm_campaign="718161297")["campaign"], "718161297")
        with mock.patch.dict(os.environ, self.MAIN):
            got = direct_ad_params({"yclid": "123"})   # no utm_campaign: the fallback name is not a campaign of its own
        self.assertEqual((got["campaign"], got["utm_content"]), ("718161297", None))

    def test_other_sources_and_an_unset_variable_change_nothing(self):
        with mock.patch.dict(os.environ, self.MAIN):
            got = direct_ad_params({"utm_source": "manual_test", "utm_medium": "cpc", "utm_campaign": "gptstudio_live_test_01"})
        self.assertEqual(got["campaign"], "gptstudio_live_test_01")
        with mock.patch.dict(os.environ, {"MARKETING_DIRECT_CAMPAIGN": ""}):
            got = direct_ad_params({"utm_source": "yandex", "utm_medium": "cpc", "utm_campaign": "sitelink_video"})
        self.assertEqual(got["campaign"], "sitelink_video")



class DirectSourceAllowlistTests(unittest.TestCase):
    def test_default_allowlist_and_env_override(self):
        import os
        from unittest import mock
        from marketing.domain import direct_source_allowed
        for ok in ("yandex", "Google", "vk", "telegram", "direct"):
            self.assertTrue(direct_source_allowed(ok))
        self.assertFalse(direct_source_allowed("rnd123"))
        with mock.patch.dict(os.environ, {"MARKETING_DIRECT_SOURCES": "mytarget"}):
            self.assertTrue(direct_source_allowed("mytarget"))
            self.assertFalse(direct_source_allowed("yandex"))


class CommanderExportTests(unittest.TestCase):
    EXPORT = ("Предложение текстовых блоков для кампании\n\n"
              "3  -\tКомбинаторное\tsearch\t -\t5854166952\t1 Карточки WB Ozon\t1\tЕПК\t5\t718161297\tGPT\tRUB\t59068691193\tфраза\t1931171227912017490\t\tЗаголовок\n"
              "3  -\tКомбинаторное\tsearch\t -\t5854166952\t1 Карточки WB Ozon\t1\tЕПК\t5\t718161297\tGPT\tRUB\t59068691194\tдругая\t1931171227912017490\t\tЗаголовок\n"
              "3  -\tКомбинаторное\tsearch\t -\t5854166956\t5 Музыка и голос\t1\tЕПК\t5\t718161297\tGPT\tRUB\t59068691200\tфраза\t1931171227912017494\t\tЗаголовок\n")

    def test_ad_id_maps_to_its_group_and_phrase_ids_are_ignored(self):
        self.assertEqual(commander_ad_groups(self.EXPORT),
                         {"1931171227912017490": "1 Карточки WB Ozon", "1931171227912017494": "5 Музыка и голос"})

    def test_garbage_gives_an_empty_map(self):
        self.assertEqual(commander_ad_groups(""), {})
        self.assertEqual(commander_ad_groups("просто текст\nбез таблицы"), {})
