"""FAQ 候选与知识补充任务。"""
from alembic import op
import sqlalchemy as sa

revision = "b07d2216cf34"
down_revision = "67b182aea19d"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "faq_entries",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("question", sa.Text(), nullable=False),
        sa.Column("answer", sa.Text(), nullable=False),
        sa.Column("aliases", sa.JSON(), nullable=False),
        sa.Column("sources", sa.JSON(), nullable=False),
        sa.Column("vector", sa.JSON()),
        sa.Column("frequency", sa.Integer(), nullable=False),
        sa.Column("confidence", sa.Float(), nullable=False),
        sa.Column("confidence_basis", sa.Text(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("status IN ('pending','published','rejected')", name="faq_status"),
        schema="hub_v1",
    )
    op.create_index("ix_hub_v1_faq_entries_status", "faq_entries", ["status"], schema="hub_v1")
    op.create_table(
        "knowledge_supplements",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("gap_id", sa.String(64), unique=True, nullable=False),
        sa.Column("source_turn_id", sa.String(36), sa.ForeignKey("hub_v1.query_turns.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("creator_id", sa.String(36), sa.ForeignKey("hub_v1.users.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("title", sa.String(160), nullable=False),
        sa.Column("notes", sa.Text(), nullable=False),
        sa.Column("category_id", sa.String(36), sa.ForeignKey("hub_v1.categories.id", ondelete="RESTRICT")),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("retest_task_id", sa.String(36), sa.ForeignKey("hub_v1.tasks.id", ondelete="RESTRICT")),
        sa.Column("retest_result", sa.JSON()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        schema="hub_v1",
    )


def downgrade():
    op.drop_table("knowledge_supplements", schema="hub_v1")
    op.drop_table("faq_entries", schema="hub_v1")
