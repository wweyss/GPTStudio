from alembic import op

revision = "0056_studio_drafts"
down_revision = "0055_competitor_sources"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""CREATE TABLE studio_drafts(
        owner_id BIGINT NOT NULL, id VARCHAR(40) NOT NULL,
        payload JSONB NOT NULL, created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        PRIMARY KEY(owner_id,id))""")


def downgrade():
    raise RuntimeError("Preserve user drafts. Disable the endpoint instead.")
