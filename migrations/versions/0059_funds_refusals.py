"""A generation refused for lack of coins: which model, what was asked, how much was missing (30 days, one row per user, model and hour)."""
from alembic import op

revision = "0059_funds_refusals"
down_revision = "0058_music_trial"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        CREATE TABLE IF NOT EXISTS funds_refusals (
            id BIGSERIAL PRIMARY KEY,
            user_id BIGINT NOT NULL,
            action VARCHAR(40) NOT NULL,
            model_slot VARCHAR(80) NOT NULL,
            need INTEGER NOT NULL,
            have INTEGER NOT NULL,
            prompt VARCHAR(500) NOT NULL DEFAULT '',
            attempts INTEGER NOT NULL DEFAULT 1,
            hour_bucket BIGINT NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            last_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            UNIQUE (user_id, model_slot, hour_bucket)
        )""")
    op.execute("CREATE INDEX IF NOT EXISTS ix_funds_refusals_created ON funds_refusals (created_at DESC)")
    op.execute("""DO $$ BEGIN
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname='gptstudio_app') THEN
            GRANT SELECT, INSERT, UPDATE, DELETE ON funds_refusals TO gptstudio_app;
            GRANT USAGE, SELECT ON SEQUENCE funds_refusals_id_seq TO gptstudio_app;
        END IF;
    END $$""")


def downgrade():
    raise RuntimeError("Keep the records. Use a forward migration.")
