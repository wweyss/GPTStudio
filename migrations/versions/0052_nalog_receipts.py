"""Self-employed (422-FZ) receipts for YooKassa top-ups: the FNS receipt id / link and the issue state live on the payment intent.

Additive only: nullable columns, one defaulted counter and a partial index; no rows are touched. Take a database backup before applying (AGENTS.md).
receipt_status: NULL | pending | issued | failed | skipped | cancelled.
"""
from alembic import op

revision = "0052_nalog_receipts"
down_revision = "0051_claude55_slots"
branch_labels = None
depends_on = None


def upgrade():
    for ddl in (
        "ALTER TABLE payment_intents ADD COLUMN IF NOT EXISTS receipt_uuid TEXT",
        "ALTER TABLE payment_intents ADD COLUMN IF NOT EXISTS receipt_url TEXT",
        "ALTER TABLE payment_intents ADD COLUMN IF NOT EXISTS receipt_status TEXT",
        "ALTER TABLE payment_intents ADD COLUMN IF NOT EXISTS receipt_attempts INT NOT NULL DEFAULT 0",
        "ALTER TABLE payment_intents ADD COLUMN IF NOT EXISTS receipt_next_at TIMESTAMPTZ",
        "ALTER TABLE payment_intents ADD COLUMN IF NOT EXISTS receipt_emailed_at TIMESTAMPTZ",
        "CREATE INDEX IF NOT EXISTS payment_intents_receipt_todo ON payment_intents(receipt_next_at) WHERE receipt_status='pending'",
    ):
        op.execute(ddl)


def downgrade():
    op.execute("DROP INDEX IF EXISTS payment_intents_receipt_todo")
    for col in ("receipt_emailed_at", "receipt_next_at", "receipt_attempts", "receipt_status", "receipt_url", "receipt_uuid"):
        op.execute(f"ALTER TABLE payment_intents DROP COLUMN IF EXISTS {col}")
