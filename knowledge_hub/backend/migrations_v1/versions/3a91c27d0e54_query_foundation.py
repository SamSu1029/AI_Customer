"""Query conversations, turns and complete evidence; hub_v1 only."""
from alembic import op
import sqlalchemy as sa

revision = "3a91c27d0e54"
down_revision = "23e42b1f43fb"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("conversations",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("owner_id", sa.String(36), sa.ForeignKey("hub_v1.users.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("title", sa.String(80), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False), schema="hub_v1")
    op.create_index("ix_hub_v1_conversations_owner_id", "conversations", ["owner_id"], schema="hub_v1")
    op.create_table("query_turns",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("conversation_id", sa.String(36), sa.ForeignKey("hub_v1.conversations.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("task_id", sa.String(36), sa.ForeignKey("hub_v1.tasks.id", ondelete="RESTRICT"), nullable=False, unique=True),
        sa.Column("attempt_id", sa.String(36), nullable=False),
        sa.Column("question", sa.Text(), nullable=False),
        sa.Column("rewritten_query", sa.Text(), nullable=True),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("answer", sa.Text(), nullable=True),
        sa.Column("evidence_ready", sa.Boolean(), nullable=False),
        sa.Column("citations", sa.JSON(), nullable=False),
        sa.Column("retrieval_audit", sa.JSON(), nullable=False),
        sa.Column("usage", sa.JSON(), nullable=True),
        sa.Column("duration_ms", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("status IN ('queued','running','completed','failed','cancelled','interrupted')", name="query_turn_status"),
        schema="hub_v1")
    op.create_index("ix_hub_v1_query_turns_conversation_id", "query_turns", ["conversation_id"], schema="hub_v1")
    op.create_table("turn_evidence",
        sa.Column("turn_id", sa.String(36), sa.ForeignKey("hub_v1.query_turns.id", ondelete="RESTRICT"), primary_key=True),
        sa.Column("chunk_id", sa.String(64), sa.ForeignKey("hub_v1.chunks.id", ondelete="RESTRICT"), primary_key=True),
        sa.Column("revision_id", sa.String(36), sa.ForeignKey("hub_v1.revisions.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("unit_id", sa.String(36), sa.ForeignKey("hub_v1.knowledge_units.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("content_hash", sa.String(64), nullable=False),
        sa.Column("origin", sa.String(16), nullable=False),
        sa.CheckConstraint("origin IN ('retrieval','history')", name="turn_evidence_origin"), schema="hub_v1")


def downgrade():
    op.drop_table("turn_evidence", schema="hub_v1")
    op.drop_table("query_turns", schema="hub_v1")
    op.drop_table("conversations", schema="hub_v1")
