"""Reference "drive" clip of a Motion Control trend card (site_trends.drive_key/mime): the dance that «Повторить» loads into the composer.

Additive only: two nullable columns, existing cards are untouched; the table grants of 0024 cover them.
"""
from alembic import op

revision = "0049_trend_drive_video"
down_revision = "0048_entity_likes"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("ALTER TABLE site_trends ADD COLUMN IF NOT EXISTS drive_key TEXT")
    op.execute("ALTER TABLE site_trends ADD COLUMN IF NOT EXISTS drive_mime VARCHAR(20)")


def downgrade():
    op.execute("ALTER TABLE site_trends DROP COLUMN IF EXISTS drive_mime")
    op.execute("ALTER TABLE site_trends DROP COLUMN IF EXISTS drive_key")
