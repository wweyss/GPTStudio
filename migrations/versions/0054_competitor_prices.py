"""Competitor price snapshots (GPTunneL scrape + manual Syntx AI / 24AI benchmarks) for the admin pricing advisor.

Additive only: one new table, no existing rows are touched. Take a database backup before applying (AGENTS.md).
"""
from alembic import op

revision = "0054_competitor_prices"
down_revision = "0053_payment_receipt_email"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        CREATE TABLE IF NOT EXISTS competitor_prices (
            id BIGSERIAL PRIMARY KEY,
            source VARCHAR(16) NOT NULL CHECK (source IN ('gptunnel', 'syntx', '24ai')),
            model_key VARCHAR(64) NOT NULL,
            tier VARCHAR(24) NOT NULL DEFAULT 'min',
            unit VARCHAR(8) NOT NULL CHECK (unit IN ('image', 'sec')),
            price_rub NUMERIC(14,4) NOT NULL CHECK (price_rub > 0),
            price_usd_equiv NUMERIC(14,6),
            observed_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            kind VARCHAR(8) NOT NULL DEFAULT 'scraped' CHECK (kind IN ('scraped', 'manual')),
            promo_flag BOOLEAN NOT NULL DEFAULT FALSE,
            anomaly_flag BOOLEAN NOT NULL DEFAULT FALSE,
            raw_hash VARCHAR(40) NOT NULL DEFAULT '',
            note TEXT NOT NULL DEFAULT ''
        )""")
    op.execute("CREATE INDEX IF NOT EXISTS ix_competitor_prices_key ON competitor_prices (model_key, source, observed_at DESC)")
    op.execute("""
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'gptstudio_app') THEN
                GRANT SELECT, INSERT, UPDATE, DELETE ON competitor_prices TO gptstudio_app;
                GRANT USAGE, SELECT ON SEQUENCE competitor_prices_id_seq TO gptstudio_app;
            END IF;
        END $$""")


def downgrade():
    raise RuntimeError("Downgrade is disabled; restore a verified backup instead")
