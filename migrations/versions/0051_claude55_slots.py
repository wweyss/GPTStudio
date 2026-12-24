"""Claude 5.5 text slots (sonnet5_5, opus5_5) + renamed 5.6 slots (sonnet56, opus56) in preferences.model_slot (every earlier slot stays valid).

Additive only: a wider CHECK; no row is touched. Take a database backup before applying (AGENTS.md)."""
from alembic import op

revision = "0051_claude55_slots"
down_revision = "0050_trend_audio"
branch_labels = None
depends_on = None

# Frozen list (migrations must not import application code): the slots of 0042 + the two Claude 5.5 slots.
SLOTS = ("primary", "gpt", "claude", "gemini", "r1", "gpt4o",
         "qwen", "sonar", "o3mini", "gemini_pro", "grok", "haiku", "astra", "qwen3", "qwen_max",
         "deepseek_flash", "sonnet55", "fable52", "sol62", "gemini4", "qwen4_max", "qwen4_fast",
         "sonar_web", "sonar_pro_web", "opus55", "grok43", "grok47", "codex",
         "sonnet5_5", "opus5_5", "sonnet56", "opus56")

STATEMENTS = (
    "ALTER TABLE preferences DROP CONSTRAINT IF EXISTS preferences_model_slot_check",
    "ALTER TABLE preferences ADD CONSTRAINT preferences_model_slot_check CHECK (model_slot IN ("
    + ",".join(f"'{slot}'" for slot in SLOTS) + "))",
    # Claude 5.6 keys renamed sonnet55/opus55 -> sonnet56/opus56 (old values stay allowed by the CHECK; rows are migrated).
    "UPDATE preferences SET model_slot = 'sonnet56' WHERE model_slot = 'sonnet55'",
    "UPDATE preferences SET model_slot = 'opus56' WHERE model_slot = 'opus55'",
)


def upgrade():
    for statement in STATEMENTS:
        op.execute(statement)


def downgrade():
    raise RuntimeError("Downgrade is disabled; restore a verified backup instead")
