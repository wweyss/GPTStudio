"""Async PostgreSQL repository using the caller's transaction.
No import from database.py and no write access to shared billing tables.
"""
from dataclasses import asdict
import json
from uuid import uuid4

from sqlalchemy import text

from .domain import (DIRECT_PLATFORM_NAME, EVENT_TYPES, PLATFORMS, PlacementInput, aware_datetime,
                     required_text, uuid_value)

DIRECT_PLACEMENT_HOURLY_LIMIT = 60   # new auto placements per hour: a flood is slowed, known placements are always matched first
DIRECT_PLACEMENT_LIMIT = 500   # auto-created placements: a flood of random UTM values cannot grow the tables without bound


async def _query(conn, sql, **params):
    return await conn.execute(text(sql), params)


def _mapping(result):
    row = result.mappings().one_or_none()
    return dict(row) if row is not None else None


class MarketingStore:
    async def _audit(self, conn, actor, action, target, after, before=None):
        await _query(conn, """
            INSERT INTO marketing_changes(id, admin_id, action, target_id, before_data, after_data)
            VALUES (:id, :actor, :action, :target, CAST(:before AS jsonb), CAST(:after AS jsonb))
        """, id=uuid4(), actor=actor, action=action, target=target,
            before=json.dumps(before, default=str) if before is not None else None,
            after=json.dumps(after, default=str))

    async def create_campaign(self, conn, actor, name):
        row = _mapping(await _query(conn, """
            INSERT INTO marketing_campaigns(id, name) VALUES (:id, :name) RETURNING *
        """, id=uuid4(), name=required_text(name, "Кампания")))
        await self._audit(conn, actor, "campaign_created", row["id"], row)
        return row

    async def campaigns(self, conn):
        result = await _query(conn, "SELECT * FROM marketing_campaigns ORDER BY created_at DESC, id DESC")
        return [dict(row) for row in result.mappings()]

    async def placement(self, conn, placement_id):
        return _mapping(await _query(conn, """
            SELECT p.*, c.name AS campaign_name FROM marketing_placements p
            JOIN marketing_campaigns c ON c.id=p.campaign_id WHERE p.id=:id
        """, id=uuid_value(placement_id)))

    async def placements(self, conn, campaign_id=None, limit=200, offset=0):
        if type(limit) is not int or not 1 <= limit <= 200 or type(offset) is not int or not 0 <= offset <= 1000000:
            raise ValueError("Неверная пагинация")
        condition = "WHERE p.campaign_id=:campaign_id" if campaign_id is not None else ""
        args = {"limit": limit, "offset": offset}
        if campaign_id is not None:
            args["campaign_id"] = uuid_value(campaign_id)
        result = await _query(conn, f"""
            SELECT p.*, c.name AS campaign_name FROM marketing_placements p
            JOIN marketing_campaigns c ON c.id=p.campaign_id {condition}
            ORDER BY p.created_at DESC, p.id DESC LIMIT :limit OFFSET :offset
        """, **args)
        return [dict(row) for row in result.mappings()]

    async def _campaign_exists(self, conn, campaign_id):
        return (await _query(conn, "SELECT 1 FROM marketing_campaigns WHERE id=:id",
                             id=campaign_id)).scalar_one_or_none() is not None

    async def create_placement(self, conn, actor, data):
        parsed = PlacementInput.parse(data)
        if not await self._campaign_exists(conn, parsed.campaign_id):
            raise ValueError("Кампания не найдена")
        # These column identifiers come exclusively from the static dataclass.
        fields = asdict(parsed)
        columns = ", ".join(fields)
        placeholders = ", ".join(":" + key for key in fields)
        row = _mapping(await _query(conn,
            f"INSERT INTO marketing_placements(id, {columns}) VALUES (:id, {placeholders}) RETURNING *",
            id=uuid4(), **fields))
        await self._audit(conn, actor, "placement_created", row["id"], row)
        return row

    async def update_placement(self, conn, actor, placement_id, expected_version, data):
        parsed = PlacementInput.parse(data)
        if type(expected_version) is not int or expected_version < 1:
            raise ValueError("Неизвестная версия размещения")
        placement_id = uuid_value(placement_id)
        before = _mapping(await _query(conn,
            "SELECT * FROM marketing_placements WHERE id=:id FOR UPDATE", id=placement_id))
        if before is None:
            raise LookupError("Размещение не найдено")
        if before["version"] != expected_version:
            raise Conflict("Размещение уже изменилось; обновите данные")
        # Moving an existing placement to another campaign or changing its UTM
        # identity would rewrite the meaning of its historic data.
        for key in ("campaign_id", "utm_source", "utm_medium", "utm_content", "utm_term"):
            if getattr(parsed, key) != before[key]:
                raise ValueError("Для другого источника или кампании создайте новое размещение")
        fields = asdict(parsed)
        assignments = ", ".join(f"{key}=:{key}" for key in fields)
        row = _mapping(await _query(conn,
            f"UPDATE marketing_placements SET {assignments}, version=version+1, updated_at=now() WHERE id=:id RETURNING *",
            id=placement_id, **fields))
        await self._audit(conn, actor, "placement_updated", placement_id, row, before)
        return row

    async def ensure_direct_placement(self, conn, params):
        """Placement of a direct ad link, matched on campaign + source + medium + utm_content (an existing campaign / placement is reused, else both are created).
        utm_content stays (Direct puts the ad id there: a few dozen values, it keeps the split by direction). utm_term is NOT part of the
        identity: Direct fills it with each search query, so keying on it would create a placement per query and exhaust
        DIRECT_PLACEMENT_LIMIT, after which clicks would silently stop being attributed.
        Returns the placement row, or None once DIRECT_PLACEMENT_LIMIT auto placements exist. No admin audit row: the system, not an admin, acts."""
        await _query(conn, "SELECT pg_advisory_xact_lock(hashtext('marketing_direct_placement'))")
        campaign = _mapping(await _query(conn, "SELECT id FROM marketing_campaigns WHERE name=:name ORDER BY created_at LIMIT 1",
                                         name=params["campaign"]))
        campaign_id = campaign["id"] if campaign else None
        if campaign_id is not None:
            found = _mapping(await _query(conn, """
                SELECT p.*, c.name AS campaign_name FROM marketing_placements p JOIN marketing_campaigns c ON c.id=p.campaign_id
                 WHERE p.campaign_id=:cid AND p.utm_source=:src AND p.utm_medium=:med
                   AND p.utm_content IS NOT DISTINCT FROM :content AND p.platform_name=:pname
                 ORDER BY p.created_at LIMIT 1
            """, cid=campaign_id, src=params["utm_source"], med=params["utm_medium"],
                content=params["utm_content"], pname=DIRECT_PLATFORM_NAME))
            if found is not None:
                return found
        created = (await _query(conn, "SELECT count(*) FROM marketing_placements WHERE platform_name=:n", n=DIRECT_PLATFORM_NAME)).scalar_one()
        if created >= DIRECT_PLACEMENT_LIMIT:
            return None
        recent = (await _query(conn, "SELECT count(*) FROM marketing_placements WHERE platform_name=:n AND created_at >= now() - interval '1 hour'",
                               n=DIRECT_PLATFORM_NAME)).scalar_one()
        if recent >= DIRECT_PLACEMENT_HOURLY_LIMIT:
            return None
        if campaign_id is None:
            campaign_id = _mapping(await _query(conn, "INSERT INTO marketing_campaigns(id, name) VALUES (:id, :name) RETURNING id",
                                                id=uuid4(), name=required_text(params["campaign"], "Кампания")))["id"]
        return _mapping(await _query(conn, """
            INSERT INTO marketing_placements(id, campaign_id, platform_name, utm_source, utm_medium, utm_content)
            VALUES (:id, :cid, :name, :src, :med, :content) RETURNING *
        """, id=uuid4(), cid=campaign_id, name=DIRECT_PLATFORM_NAME, src=params["utm_source"], med=params["utm_medium"],
            content=params["utm_content"]))

    UNMAPPED_AD = "Объявление вне выгрузки"

    async def merge_direct_campaigns(self, conn, main, *, labels=None, dry_run=True):
        """One-off cleanup of Yandex Direct data, inside the caller's transaction. A dry run does the same work in a savepoint and rolls it back,
        so the plan it returns is exactly what a real run would do. Safe to repeat: a second run finds nothing to do.
        1) placements of other non-numeric Yandex campaigns (sitelink_*, karty, «Прямая реклама: …») move to `main`; the old name stays as utm_content
        2) `ya` becomes `yandex`  3) identical placements merge (clicks and events move, the extra row goes)  4) empty old campaigns go
        5) creative_name = labels[ad id] (the Commander export), a long numeric ad id that is not in the export gets UNMAPPED_AD."""
        main = required_text(main, "Кампания")
        plan = {"campaigns_merged": [], "placements_moved": 0, "sources_fixed": 0, "duplicates_merged": 0, "labelled": 0}
        savepoint = await conn.begin_nested()
        try:
            found = _mapping(await _query(conn, "SELECT id FROM marketing_campaigns WHERE name=:n ORDER BY created_at LIMIT 1", n=main))
            main_id = found["id"] if found else None
            strays = (await _query(conn, """
                SELECT c.id, c.name FROM marketing_campaigns c
                 WHERE c.name <> :main AND c.name !~ '^[0-9]+$'
                   AND EXISTS (SELECT 1 FROM marketing_placements p WHERE p.campaign_id=c.id)
                   AND NOT EXISTS (SELECT 1 FROM marketing_placements p WHERE p.campaign_id=c.id
                                    AND NOT (p.platform_name=:pname AND p.utm_source IN ('yandex','ya')))
                 ORDER BY c.name""", main=main, pname=DIRECT_PLATFORM_NAME)).mappings().all()
            if strays and main_id is None:
                main_id = _mapping(await _query(conn, "INSERT INTO marketing_campaigns(id, name) VALUES (:id, :n) RETURNING id",
                                                id=uuid4(), n=main))["id"]
            for stray in strays:
                plan["campaigns_merged"].append(stray["name"])
                keep_label = not stray["name"].startswith("Прямая реклама:")
                moved = await _query(conn, """
                    UPDATE marketing_placements SET campaign_id=:main_id, updated_at=now(),
                           utm_content=CASE WHEN :keep THEN COALESCE(utm_content, CAST(:name AS VARCHAR)) ELSE utm_content END
                     WHERE campaign_id=:old""", main_id=main_id, keep=keep_label, name=stray["name"], old=stray["id"])
                plan["placements_moved"] += moved.rowcount
                await _query(conn, "DELETE FROM marketing_campaigns WHERE id=:old", old=stray["id"])
            if main_id is not None:
                plan["sources_fixed"] = (await _query(conn, """
                    UPDATE marketing_placements SET utm_source='yandex', updated_at=now()
                     WHERE campaign_id=:cid AND platform_name=:pname AND utm_source='ya'""", cid=main_id, pname=DIRECT_PLATFORM_NAME)).rowcount
                groups = (await _query(conn, """
                    SELECT array_agg(id ORDER BY created_at, id) AS ids FROM marketing_placements
                     WHERE campaign_id=:cid AND platform_name=:pname AND spend_kopecks IS NULL AND actual_views IS NULL
                       AND planned_views IS NULL AND published_at IS NULL   -- hand-entered numbers are never merged away
                     GROUP BY utm_source, utm_medium, COALESCE(utm_content, '') HAVING count(*) > 1""",
                                         cid=main_id, pname=DIRECT_PLATFORM_NAME)).mappings().all()
                for group in groups:
                    keeper, extra = group["ids"][0], group["ids"][1:]
                    for table in ("marketing_clicks", "marketing_events"):   # the only tables that point at a placement
                        await _query(conn, f"UPDATE {table} SET placement_id=:keeper WHERE placement_id = ANY(:extra)", keeper=keeper, extra=extra)
                    await _query(conn, "DELETE FROM marketing_placements WHERE id = ANY(:extra)", extra=extra)
                    plan["duplicates_merged"] += len(extra)
                for ad_id, name in (labels or {}).items():
                    plan["labelled"] += (await _query(conn, """
                        UPDATE marketing_placements SET creative_name=:name, updated_at=now()
                         WHERE campaign_id=:cid AND platform_name=:pname AND utm_content=:ad
                           AND creative_name IS DISTINCT FROM :name""", name=required_text(name, "Креатив", 200), cid=main_id,
                                                  pname=DIRECT_PLATFORM_NAME, ad=ad_id)).rowcount
                if labels:   # an ad id that the export does not know is marked, not guessed
                    plan["labelled"] += (await _query(conn, """
                        UPDATE marketing_placements SET creative_name=:name, updated_at=now()
                         WHERE campaign_id=:cid AND platform_name=:pname AND utm_content ~ '^[0-9]{17,20}$' AND creative_name IS NULL""",
                                                      name=self.UNMAPPED_AD, cid=main_id, pname=DIRECT_PLATFORM_NAME)).rowcount
        except BaseException:
            await savepoint.rollback()
            raise
        if dry_run:
            await savepoint.rollback()
        else:
            await savepoint.commit()
        return plan

    async def record_click(self, conn, placement_id, platform, browser_id=None, suspected=False, *, rb_clickid=None):
        if platform not in PLATFORMS or type(suspected) is not bool:
            raise ValueError("Некорректный переход")
        return _mapping(await _query(conn, """
            INSERT INTO marketing_clicks(id, placement_id, platform, browser_id, suspected_automation, rb_clickid)
            VALUES (:id, :placement, :platform, :browser, :suspected, :rb) RETURNING *
        """, id=uuid4(), placement=uuid_value(placement_id), platform=platform,
            browser=uuid_value(browser_id) if browser_id is not None else None, suspected=suspected,
            rb=None if suspected else rb_clickid))

    async def verified_click(self, conn, click_id, platform):
        """Validates stored campaign/platform and expiry; not a user identity proof.
        At the entry point, require the existing auth/session verification separately.
        """
        if platform not in PLATFORMS:
            raise ValueError("Неизвестная платформа")
        return _mapping(await _query(conn, """
            SELECT id, placement_id, platform, browser_id, occurred_at FROM marketing_clicks
            WHERE id=:id AND platform=:platform AND NOT suspected_automation
              AND occurred_at >= now() - interval '30 days' AND occurred_at <= now()
        """, id=uuid_value(click_id), platform=platform))

    async def record_event(self, conn, *, event_type, operation_key, platform, occurred_at,
                           user_id=None, browser_id=None, placement_id=None):
        """Call only from trusted auth/ledger/job handlers, not from client JSON.
        Returns False on a replay. The existing operation remains the source of truth.
        """
        if event_type not in EVENT_TYPES or platform not in PLATFORMS:
            raise ValueError("Неизвестное событие или платформа")
        if user_id is not None and (type(user_id) is not int or user_id <= 0):
            raise ValueError("Неизвестный аккаунт")
        if user_id is None and (browser_id is None or event_type not in ("landing_visit", "registration_started")):
            raise ValueError("Для события требуется подтверждённый аккаунт")
        result = await _query(conn, """
            INSERT INTO marketing_events(id, event_type, operation_key, user_id, browser_id, platform, placement_id, occurred_at)
            VALUES (:id, :kind, :key, :uid, :browser, :platform, :placement, :at)
            ON CONFLICT(event_type, operation_key) DO NOTHING RETURNING id
        """, id=uuid4(), kind=event_type, key=required_text(operation_key, "Ключ операции", 200),
            uid=user_id, browser=uuid_value(browser_id) if browser_id is not None else None,
            platform=platform, placement=uuid_value(placement_id) if placement_id is not None else None,
            at=aware_datetime(occurred_at))
        return result.scalar_one_or_none() is not None

    async def click_totals(self, conn, placement_id, start, end):
        start, end = aware_datetime(start), aware_datetime(end)
        if start >= end:
            raise ValueError("Неверный период")
        result = await _query(conn, """
            SELECT count(*) AS raw_clicks,
              count(*) FILTER (WHERE suspected_automation) AS suspicious_clicks,
              count(*) FILTER (WHERE NOT suspected_automation) AS eligible_clicks,
              count(DISTINCT browser_id) FILTER (WHERE NOT suspected_automation) AS observed_browsers,
              count(*) FILTER (WHERE NOT suspected_automation AND browser_id IS NULL) AS unidentified_clicks
            FROM marketing_clicks WHERE placement_id=:id AND occurred_at>=:start AND occurred_at<:end
        """, id=uuid_value(placement_id), start=start, end=end)
        return _mapping(result)

    async def anonymize_expired_visitors(self, conn):
        """Scheduled maintenance hook; preserve aggregate counts, erase visitor IDs.
        Do not claim exact 90-day unique counts after anonymous IDs have expired.
        """
        await _query(conn, "UPDATE marketing_clicks SET rb_clickid=NULL WHERE rb_clickid IS NOT NULL "
                     "AND occurred_at < now() - interval '30 days'")
        for table in ("marketing_clicks", "marketing_events"):
            await _query(conn, f"UPDATE {table} SET browser_id=NULL WHERE browser_id IS NOT NULL "
                         "AND occurred_at < now() - interval '30 days'")


class Conflict(Exception):
    pass
