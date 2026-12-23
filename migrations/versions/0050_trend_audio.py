"""Optional audio track of a trend card (site_trends.audio_key/mime): muxed onto the finished video of «Повторить».

Additive only: two nullable columns, existing cards are untouched; the table grants of 0024 cover them.
"""
from alembic import op

revision = "0050_trend_audio"
down_revision = "0049_trend_drive_video"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("ALTER TABLE site_trends ADD COLUMN IF NOT EXISTS audio_key TEXT")
    op.execute("ALTER TABLE site_trends ADD COLUMN IF NOT EXISTS audio_mime VARCHAR(20)")


def downgrade():
    op.execute("ALTER TABLE site_trends DROP COLUMN IF EXISTS audio_mime")
    op.execute("ALTER TABLE site_trends DROP COLUMN IF EXISTS audio_key")
