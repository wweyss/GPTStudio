"""Campaign attribution from server-verified entry evidence and real account IDs.

Use these functions only after the caller validates the existing session,
Telegram sender or signed initData. An advertising click ID is never an auth token.
The original touch owner is immutable. Canonical reporting follows users.merged_into,
which also preserves the older ledger entries that stay under the old account ID.
"""
from sqlalchemy import text

from .domain import PLATFORMS, uuid_value

# Root-to-alias traversal: only active canonical accounts are roots.
# All original registration dates remain visible, including the earliest one.
ACCOUNT_CTES = """
account_map AS (
    SELECT user_id AS original_id, user_id AS canonical_id, created_at
      FROM users WHERE merged_into IS NULL
    UNION ALL
    SELECT u.user_id, a.canonical_id, u.created_at
      FROM users u JOIN account_map a ON u.merged_into=a.original_id
),
accounts AS (
    SELECT canonical_id, min(created_at) AS registered_at
      FROM account_map GROUP BY canonical_id
),
touches AS (
    SELECT a.canonical_id, c.id AS click_id, c.placement_id, c.platform, c.occurred_at
      FROM marketing_account_touches t JOIN account_map a ON a.original_id=t.user_id
      JOIN marketing_clicks c ON c.id=t.click_id WHERE NOT c.suspected_automation
),
first_touches AS (
    SELECT DISTINCT ON (t.canonical_id) t.*
      FROM touches t JOIN accounts a USING (canonical_id)
      WHERE t.occurred_at<=a.registered_at
        AND t.occurred_at>=a.registered_at-interval '30 days'
      ORDER BY t.canonical_id, t.occurred_at, t.click_id
),
last_touches AS (
    SELECT DISTINCT ON (canonical_id) *
      FROM touches ORDER BY canonical_id, occurred_at DESC, click_id DESC
)
"""


def _account_id(user_id):
    if type(user_id) is not int or not 0 < user_id < 2**63:
        raise ValueError("Некорректный ID аккаунта")
    return user_id


class AttributionStore:
    async def claim_click(self, conn, *, user_id, click_id, platform, browser_id=None):
        """Claim a real click for one proven account, exactly once.

        The trusted Telegram caller supplies the platform after verification.
        For a Web click, the authenticated Web browser must also own its
        pseudonymous visitor cookie. A replay, expired/preview click, mismatched
        platform or second claimant returns False, never rewrites the owner.
        """
        uid = _account_id(user_id)
        click = uuid_value(click_id)
        if platform not in PLATFORMS:
            raise ValueError("Неизвестная платформа")
        if platform == "web":
            if browser_id is None:
                return False
            browser_id = uuid_value(browser_id)
        elif browser_id is not None:
            raise ValueError("Telegram не использует cookie веб-браузера")
        valid_browser = "AND c.browser_id=:browser" if platform == "web" else ""
        params = dict(uid=uid, click=click, platform=platform)
        if platform == "web":
            params["browser"] = browser_id
        result = await conn.execute(text(f"""
            INSERT INTO marketing_account_touches(click_id, user_id)
            SELECT c.id, :uid FROM marketing_clicks c
             WHERE c.id=:click AND c.platform=:platform
               AND NOT c.suspected_automation AND c.occurred_at<=now()
               AND c.occurred_at>=now()-interval '30 days'
               AND EXISTS (SELECT 1 FROM users WHERE user_id=:uid AND merged_into IS NULL)
               {valid_browser}
            ON CONFLICT(click_id) DO NOTHING RETURNING click_id
        """), params)
        return result.scalar_one_or_none() is not None

    async def claim_registration_browser_history(self, conn, *, user_id, browser_id):
        """Preserve first touch across landing -> /studio -> OAuth/email registration.

        Call ONLY inside the verified account-creation flow, for its newly
        created account, not for arbitrary signed-in sessions or old accounts.
        Actual DB creation time is authoritative. Claim only Web clicks from
        the same visitor cookie that precede registration within 30 days.
        """
        uid, browser = _account_id(user_id), uuid_value(browser_id)
        result = await conn.execute(text("""
            INSERT INTO marketing_account_touches(click_id, user_id)
            SELECT c.id, u.user_id FROM users u JOIN marketing_clicks c ON c.browser_id=:browser
             WHERE u.user_id=:uid AND u.merged_into IS NULL AND c.platform='web'
               AND NOT c.suspected_automation
               AND c.occurred_at BETWEEN u.created_at-interval '30 days' AND u.created_at
               AND c.occurred_at>=now()-interval '30 days'
            ON CONFLICT(click_id) DO NOTHING RETURNING click_id
        """), dict(uid=uid, browser=browser))
        return len(result.scalars().all())

    async def claim_existing_browser_history(self, conn, *, user_id, browser_id):
        """Post-registration clicks only: a later login cannot rewrite acquisition."""
        uid, browser = _account_id(user_id), uuid_value(browser_id)
        result = await conn.execute(text("""
            INSERT INTO marketing_account_touches(click_id, user_id)
            SELECT c.id, u.user_id FROM users u JOIN marketing_clicks c ON c.browser_id=:browser
             WHERE u.user_id=:uid AND u.merged_into IS NULL AND c.platform='web'
               AND NOT c.suspected_automation AND c.occurred_at>u.created_at
               AND c.occurred_at BETWEEN now()-interval '30 days' AND now()
            ON CONFLICT(click_id) DO NOTHING RETURNING click_id
        """), dict(uid=uid, browser=browser))
        return len(result.scalars().all())

    async def account_attribution(self, conn, user_id):
        """First and last placement/click, including original IDs after account merge.

        No first attribution is inferred from a post-registration ad click.
        For account merges the earliest actual account creation is the cohort
        boundary. Later verified ad contacts stay visible as last touch.
        """
        result = await conn.execute(text(f"""
            WITH RECURSIVE {ACCOUNT_CTES}
            SELECT a.canonical_id, a.registered_at,
                   f.placement_id AS first_placement_id, f.click_id AS first_click_id,
                   f.occurred_at AS first_touch_at, f.platform AS first_platform,
                   l.placement_id AS last_placement_id, l.click_id AS last_click_id,
                   l.occurred_at AS last_touch_at, l.platform AS last_platform
              FROM account_map m JOIN accounts a USING (canonical_id)
              LEFT JOIN first_touches f USING (canonical_id)
              LEFT JOIN last_touches l USING (canonical_id)
             WHERE m.original_id=:uid
        """), dict(uid=_account_id(user_id)))
        row = result.mappings().one_or_none()
        return dict(row) if row is not None else None
