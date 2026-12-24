"""Remember the e-mail typed in the YooKassa top-up modal on the payment intent, so the NPD receipt can be mailed to it.

Additive only: one nullable column; no rows are touched. Take a database backup before applying (AGENTS.md).
"""
from alembic import op

revision = "0053_payment_receipt_email"
down_revision = "0052_nalog_receipts"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("ALTER TABLE payment_intents ADD COLUMN IF NOT EXISTS receipt_email TEXT")


def downgrade():
    op.execute("ALTER TABLE payment_intents DROP COLUMN IF EXISTS receipt_email")
