"""Global likes for user-published works (gallery items, AI tracks): one like per (entity_type, entity_id, user_id).

Additive only. Official cards keep `site_trend_likes`; the total is always counted from the table, never stored.
"""
from alembic import op

revision = "0048_entity_likes"
down_revision = "0047_support_chat"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("CREATE TABLE IF NOT EXISTS entity_likes (entity_type VARCHAR(24) NOT NULL, entity_id VARCHAR(64) NOT NULL, "
               "user_id BIGINT NOT NULL, created_at TIMESTAMPTZ NOT NULL DEFAULT now(), PRIMARY KEY (entity_type, entity_id, user_id))")
    op.execute("CREATE INDEX IF NOT EXISTS ix_entity_likes_user ON entity_likes (user_id)")
    op.execute("""
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'gptstudio_app') THEN
                GRANT SELECT, INSERT, UPDATE, DELETE ON entity_likes TO gptstudio_app;
            END IF;
        END $$""")


def downgrade():
    op.execute("DROP TABLE IF EXISTS entity_likes")
