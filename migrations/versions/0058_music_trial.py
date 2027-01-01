"""One free Suno generation per real identity, tracked apart from the free photo trial."""
from alembic import op

revision = "0058_music_trial"
down_revision = "0057_refund_events_vk"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        CREATE TABLE IF NOT EXISTS music_trials (
            user_id BIGINT PRIMARY KEY,
            identity_key VARCHAR(200) NOT NULL UNIQUE,
            ip_hash VARCHAR(64),
            job_id UUID,
            status VARCHAR(12) NOT NULL DEFAULT 'claimed',
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )""")
    op.execute("CREATE INDEX IF NOT EXISTS ix_music_trials_ip ON music_trials (ip_hash, created_at)")
    op.execute("CREATE INDEX IF NOT EXISTS ix_music_trials_job ON music_trials (job_id)")
    op.execute("""DO $$ BEGIN
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname='gptstudio_app') THEN
            GRANT SELECT, INSERT, UPDATE, DELETE ON music_trials TO gptstudio_app;
        END IF;
    END $$""")


def downgrade():
    raise RuntimeError("Keep the trial records. Use a forward migration.")
