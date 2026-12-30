"""Optional aiohttp routes. Explicit installation only after schema and privacy review.

The caller supplies the existing administrator/CSRF gate and the existing DB
engine. There is deliberately no public API for user or financial events.
"""
import asyncio
import json
import logging
import re
from datetime import datetime, timezone
from uuid import uuid4
from urllib.parse import urlencode

from aiohttp import web

from .domain import (VISITOR_TTL, advertising_links, aware_datetime, direct_ad_params, direct_source_allowed, redirect_target, vk_click_id,
                     suspected_automation, uuid_value)
from .store import Conflict, MarketingStore
from .attribution import AttributionStore
from .runtime import VISITOR_COOKIE, visitor_id
from .report import CoverageUnavailable, MarketingReport, cohort_csv, performance_csv

HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
           "X-Content-Type-Options": "nosniff"}
log = logging.getLogger(__name__)


def reply(body, status=200):
    return web.json_response(body, status=status, headers=HEADERS,
                             dumps=lambda value: json.dumps(value, default=str, ensure_ascii=False))


class MarketingRoutes:
    def __init__(self, engine, admin_gate, base_url, bot_username, *, store=None, report=None, coverage_from=None, rate_limit=None, session_account=None):
        self.engine = engine
        self.admin_gate = admin_gate
        self.base_url = base_url
        self.bot_username = bot_username
        self.store = store or MarketingStore()
        import cbr_rate
        self.report = report or MarketingReport(confirmed=True, usd_rub=cbr_rate.last_known)
        # Supplied by trusted config only when every P0 collector is live.
        self.coverage_from = coverage_from
        self.rate_limit = rate_limit
        self.session_account = session_account

    def install(self, app):
        # Must be installed BEFORE existing catch-all /api/admin/{tail:.*}.
        add = app.router.add_route
        add("GET", "/api/admin/marketing/campaigns", self.campaigns)
        add("POST", "/api/admin/marketing/campaigns", self.campaigns)
        add("GET", "/api/admin/marketing/placements", self.placements)
        add("POST", "/api/admin/marketing/placements", self.placements)
        add("PUT", "/api/admin/marketing/placements/{placement_id}", self.update)
        add("GET", "/api/admin/marketing/placements/{placement_id}/clicks", self.clicks)
        add("GET", "/api/admin/marketing/report", self.cohort_report)
        add("GET", "/api/admin/marketing/report.csv", self.cohort_report)
        add("GET", "/api/admin/marketing/performance", self.performance)
        add("GET", "/api/admin/marketing/performance.csv", self.performance)
        add("GET", "/r/{placement_id}/{platform}", self.redirect)

    async def _body(self, request):
        if request.content_length is not None and request.content_length > 16 * 1024:
            raise ValueError("Слишком большой запрос")
        try:
            raw = await request.content.readexactly(request.content_length) if request.content_length is not None else None
        except asyncio.IncompleteReadError:
            raise ValueError("Неполный запрос") from None
        if raw is None:
            # Unknown-length (chunked) bodies are intentionally refused.
            raise ValueError("Требуется Content-Length")
        try:
            data = json.loads(raw)
        except (ValueError, UnicodeError, RecursionError):
            raise ValueError("Некорректный JSON") from None
        if not isinstance(data, dict):
            raise ValueError("Требуется объект")
        return data

    def _with_links(self, row):
        return {**row, "links": advertising_links(self.base_url, row["id"])}

    async def campaigns(self, request):
        actor, denied = await self.admin_gate(request, request.method != "GET")
        if denied is not None:
            return denied
        try:
            if request.method == "GET":
                async with self.engine.connect() as conn:
                    return reply({"ok": True, "campaigns": await self.store.campaigns(conn)})
            data = await self._body(request)
            if set(data) != {"name"}:
                raise ValueError("Требуется название кампании")
            async with self.engine.begin() as conn:
                row = await self.store.create_campaign(conn, actor, data["name"])
            return reply({"ok": True, "campaign": row}, 201)
        except (ValueError, UnicodeError) as exc:
            return reply({"ok": False, "error": str(exc)}, 400)

    async def placements(self, request):
        actor, denied = await self.admin_gate(request, request.method != "GET")
        if denied is not None:
            return denied
        try:
            if request.method == "GET":
                campaign = request.query.get("campaign_id")
                limit = int(request.query.get("limit", "100"))
                offset = int(request.query.get("offset", "0"))
                async with self.engine.connect() as conn:
                    rows = await self.store.placements(conn, campaign, limit, offset)
                return reply({"ok": True, "placements": [self._with_links(row) for row in rows]})
            data = await self._body(request)
            async with self.engine.begin() as conn:
                row = await self.store.create_placement(conn, actor, data)
            return reply({"ok": True, "placement": self._with_links(row)}, 201)
        except (ValueError, UnicodeError) as exc:
            return reply({"ok": False, "error": str(exc)}, 400)

    async def update(self, request):
        actor, denied = await self.admin_gate(request, True)
        if denied is not None:
            return denied
        try:
            data = await self._body(request)
            version = data.pop("version", None)
            async with self.engine.begin() as conn:
                row = await self.store.update_placement(conn, actor, request.match_info["placement_id"], version, data)
            return reply({"ok": True, "placement": self._with_links(row)})
        except Conflict as exc:
            return reply({"ok": False, "error": str(exc)}, 409)
        except LookupError as exc:
            return reply({"ok": False, "error": str(exc)}, 404)
        except (ValueError, UnicodeError) as exc:
            return reply({"ok": False, "error": str(exc)}, 400)

    async def clicks(self, request):
        _, denied = await self.admin_gate(request, False)
        if denied is not None:
            return denied
        try:
            async with self.engine.connect() as conn:
                placement_id = request.match_info["placement_id"]
                if await self.store.placement(conn, placement_id) is None:
                    return reply({"ok": False, "error": "Размещение не найдено"}, 404)
                totals = await self.store.click_totals(conn, placement_id,
                                                        request.query.get("from"), request.query.get("to"))
            return reply({"ok": True, "clicks": totals})
        except (ValueError, UnicodeError) as exc:
            return reply({"ok": False, "error": str(exc)}, 400)

    async def cohort_report(self, request):
        _, denied = await self.admin_gate(request, False)
        if denied is not None:
            return denied
        # Validate coverage before connecting to the DB. Do not silently show
        # a zero-filled conversion report while event collectors are disabled.
        if self.coverage_from is None:
            return reply({"ok": False, "error": "Сбор полной статистики ещё не подключён"}, 503)
        try:
            if aware_datetime(request.query.get("observed_to")) > datetime.now(timezone.utc):
                raise ValueError("Окончание наблюдения не может быть в будущем")
            async with self.engine.connect() as conn:
                rows = await self.report.cohorts(
                    conn, cohort_from=request.query.get("from"), cohort_to=request.query.get("to"),
                    observed_to=request.query.get("observed_to"), coverage_from=self.coverage_from)
        except CoverageUnavailable as exc:
            return reply({"ok": False, "error": str(exc)}, 409)
        except ValueError as exc:
            return reply({"ok": False, "error": str(exc)}, 400)
        if request.path.endswith(".csv"):
            return web.Response(body=cohort_csv(rows).encode("utf-8"), headers={
                **HEADERS, "Content-Type": "text/csv; charset=utf-8",
                "Content-Disposition": 'attachment; filename="gptstudio_marketing_cohorts.csv"'})
        return reply({"ok": True, "cohorts": rows, "financial_metrics_available": False})

    async def performance(self, request):
        _, denied = await self.admin_gate(request, False)
        if denied is not None:
            return denied
        if self.coverage_from is None:
            return reply({"ok": False, "error": "Сбор полной статистики ещё не подключён"}, 503)
        try:
            if set(request.query) - {"campaign_id", "placement_id", "source", "creative"}:
                raise ValueError("Отчёт за всё время размещения; допустимы только фильтры размещений")
            async with self.engine.connect() as conn:
                cutoff, rows = await self.report.placement_snapshot(
                    conn, coverage_from=self.coverage_from,
                    **{key: request.query.get(key) for key in
                       ("campaign_id", "placement_id", "source", "creative")})
        except CoverageUnavailable as exc:
            return reply({"ok": False, "error": str(exc)}, 409)
        except ValueError as exc:
            return reply({"ok": False, "error": str(exc)}, 400)
        if request.path.endswith(".csv"):
            return web.Response(body=performance_csv(rows).encode("utf-8"), headers={
                **HEADERS, "Content-Type": "text/csv; charset=utf-8",
                "Content-Disposition": 'attachment; filename="gptstudio_marketing_placements.csv"'})
        return reply({"ok": True, "as_of": cutoff.isoformat(), "placements": rows,
                      "financial_metrics_available": False})

    @staticmethod
    def referral_query(request):
        raw = request.query.get("ref", "")
        return {"ref": raw} if re.fullmatch(r"(?:WEB-)?[0-9]{1,15}", raw, re.I) else {}

    async def direct_web(self, request):
        """Known direct ?placement_id= links use the same measured redirect; a direct ad visit (?utm_source / ?yclid / ?gclid) is matched to
        (or creates) a campaign + placement by its UTM identity first. Already redirected URLs carry click_id and must not count twice."""
        if "click_id" in request.query:
            return None
        try:
            if "placement_id" in request.query:
                placement_id = uuid_value(request.query.get("placement_id"))
                async with self.engine.connect() as conn:
                    if await self.store.placement(conn, placement_id) is None:
                        return None
            else:
                params = direct_ad_params(request.query)
                if params is None or suspected_automation(request.headers) or (self.rate_limit is not None and not self.rate_limit(request)):
                    return None
                if not direct_source_allowed(params["utm_source"]):
                    return None
                async with self.engine.begin() as conn:
                    placement = await self.store.ensure_direct_placement(conn, params)
                if placement is None:
                    log.warning("Marketing direct placement limit reached")
                    return None
                placement_id = uuid_value(placement["id"])
            query = self.referral_query(request)
            if rb := vk_click_id(request.query):
                query["rb_clickid"] = rb
            if request.path.rstrip("/") == "/studio":
                query = {"to": "studio", **query}   # come back to the studio, not the landing; the #section is kept by the browser
            return web.Response(status=302, headers={**HEADERS, "Location":
                f"/r/{placement_id.hex}/web" + ("?" + urlencode(query) if query else "")})
        except ValueError:
            return None
        except Exception:
            log.warning("Marketing direct landing unavailable", exc_info=True)
            return None

    async def redirect(self, request):
        if self.rate_limit is not None and not self.rate_limit(request):
            return reply({"ok": False, "error": "Слишком много переходов. Повторите позже."}, 429)
        try:
            placement_id = uuid_value(request.match_info["placement_id"])
            platform = request.match_info["platform"]
            destination = request.query.get("to", "")
            suspect = suspected_automation(request.headers)
            browser_id = None
            if not suspect:
                browser_id = visitor_id(request) or uuid4()
            uid = None
            if platform == "web" and browser_id is not None and self.session_account is not None:
                try:
                    uid, _ = await self.session_account(request)
                except Exception:
                    log.warning("Could not read marketing session", exc_info=True)
            async with self.engine.begin() as conn:
                placement = await self.store.placement(conn, placement_id)
                if placement is None:
                    raise web.HTTPNotFound(headers=HEADERS)
                # Validate the configured destination before inserting a click.
                redirect_target(self.base_url, self.bot_username, platform, placement, uuid4(), destination)
                rb = None if suspect else vk_click_id(request.query)
                click = await self.store.record_click(conn, placement_id, platform, browser_id, suspect,
                                                      **({"rb_clickid": rb} if rb else {}))
                target = redirect_target(self.base_url, self.bot_username, platform, placement, click["id"], destination)
                if uid is not None:
                    # Verified existing session: immediately retain the last touch.
                    try:
                        async with conn.begin_nested():
                            await AttributionStore().claim_click(conn, user_id=uid, click_id=click["id"],
                                                                  platform="web", browser_id=browser_id)
                    except Exception:
                        log.warning("Marketing signed-in click claim failed", exc_info=True)
                if platform == "web" and self.referral_query(request):
                    target += "&" + urlencode(self.referral_query(request))
            response = web.Response(status=302, headers={**HEADERS, "Location": target})
            if browser_id is not None and request.cookies.get(VISITOR_COOKIE) != str(browser_id):
                response.set_cookie(VISITOR_COOKIE, str(browser_id), max_age=int(VISITOR_TTL.total_seconds()),
                                    secure=True, httponly=True, samesite="Lax", path="/")
            return response
        except ValueError:
            raise web.HTTPNotFound(headers=HEADERS)
