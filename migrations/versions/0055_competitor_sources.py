"""Allow the 'chad' and 'proxyapi' competitor sources in competitor_prices.

Only widens the CHECK on `source`; no rows are touched or removed. Take a database backup before applying (AGENTS.md).
"""
from alembic import op

revision = "0055_competitor_sources"
down_revision = "0054_competitor_prices"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("ALTER TABLE competitor_prices DROP CONSTRAINT IF EXISTS competitor_prices_source_check")
    op.execute("ALTER TABLE competitor_prices ADD CONSTRAINT competitor_prices_source_check "
               "CHECK (source IN ('gptunnel', 'syntx', '24ai', 'chad', 'proxyapi'))")


def downgrade():
    # Rows of the newer sources would violate the old CHECK, so they are removed only when downgrading.
    op.execute("DELETE FROM competitor_prices WHERE source NOT IN ('gptunnel', 'syntx', '24ai')")
    op.execute("ALTER TABLE competitor_prices DROP CONSTRAINT IF EXISTS competitor_prices_source_check")
    op.execute("ALTER TABLE competitor_prices ADD CONSTRAINT competitor_prices_source_check CHECK (source IN ('gptunnel', 'syntx', '24ai'))")
