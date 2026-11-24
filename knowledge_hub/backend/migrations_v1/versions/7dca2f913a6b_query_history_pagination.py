"""会话列表和历史轮次的游标分页索引。"""
from alembic import op

revision = "7dca2f913a6b"
down_revision = "b07d2216cf34"
branch_labels = None
depends_on = None


def upgrade():
    op.create_index("ix_hub_v1_conversations_owner_created_id", "conversations",
                    ["owner_id", "created_at", "id"], schema="hub_v1")
    op.create_index("ix_hub_v1_query_turns_conversation_created_id", "query_turns",
                    ["conversation_id", "created_at", "id"], schema="hub_v1")


def downgrade():
    op.drop_index("ix_hub_v1_query_turns_conversation_created_id", table_name="query_turns", schema="hub_v1")
    op.drop_index("ix_hub_v1_conversations_owner_created_id", table_name="conversations", schema="hub_v1")
