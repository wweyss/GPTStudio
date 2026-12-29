"""Preserve original refund evidence and the VK identifier on measured clicks."""
from alembic import op

revision = "0057_refund_events_vk"
down_revision = "0056_studio_drafts"
branch_labels = None
depends_on = None


def upgrade():
    # A payment's events are appended under its existing row lock, including zero-CT refunds.
    op.execute("ALTER TABLE payment_intents ADD COLUMN refund_events JSONB NOT NULL DEFAULT '[]'::jsonb")
    op.execute("ALTER TABLE marketing_clicks ADD COLUMN rb_clickid VARCHAR(256)")
    op.execute("""DO $$ BEGIN
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname='gptstudio_app') THEN
            GRANT UPDATE (rb_clickid) ON marketing_clicks TO gptstudio_app;
        END IF;
    END $$""")


def downgrade():
    raise RuntimeError("Preserve refund events. Use a forward migration.")
