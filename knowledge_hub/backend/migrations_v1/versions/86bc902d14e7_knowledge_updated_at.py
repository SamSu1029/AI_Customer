"""管理台账的实际维护时间，历史记录保留 NULL。"""
from alembic import op
import sqlalchemy as sa

revision = "86bc902d14e7"
down_revision = "3a91c27d0e54"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "knowledge_units", sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
        schema="hub_v1",
    )


def downgrade():
    op.drop_column("knowledge_units", "updated_at", schema="hub_v1")
