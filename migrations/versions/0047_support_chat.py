"""Live support chat on top of the support CRM: chat threads for signed-in users and pre-login visitors.

Additive only (nullable / defaulted columns, new indexes): existing tickets and the Telegram routing tables are untouched.
`visitor_hash` is an HMAC of the `gs_sv` cookie (never the raw token); it is cleared when the thread is claimed by an account.
"""
from alembic import op

revision = "0047_support_chat"
down_revision = "0046_projects_grants"
branch_labels = None
depends_on = None


def upgrade():
    for column in ("channel VARCHAR(16) NOT NULL DEFAULT 'ticket'", "visitor_hash VARCHAR(64)", "contact_hint VARCHAR(120)",
                   "user_read_msg_id BIGINT NOT NULL DEFAULT 0", "last_message_at TIMESTAMPTZ"):
        op.execute(f"ALTER TABLE support_requests ADD COLUMN IF NOT EXISTS {column}")
    op.execute("ALTER TABLE support_messages ADD COLUMN IF NOT EXISTS source VARCHAR(16) NOT NULL DEFAULT 'web'")
    op.execute("CREATE INDEX IF NOT EXISTS ix_support_requests_chat_user ON support_requests (user_id, id DESC) WHERE channel = 'chat'")
    op.execute("CREATE INDEX IF NOT EXISTS ix_support_requests_chat_visitor ON support_requests (visitor_hash, id DESC) WHERE visitor_hash IS NOT NULL")
    op.execute("""
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'gptstudio_app') THEN
                GRANT SELECT, INSERT, UPDATE, DELETE ON support_requests, support_messages TO gptstudio_app;
                GRANT USAGE, SELECT ON SEQUENCE support_requests_id_seq, support_messages_id_seq TO gptstudio_app;
            END IF;
        END $$""")


def downgrade():
    raise RuntimeError("Downgrade is disabled; restore a verified backup instead")
