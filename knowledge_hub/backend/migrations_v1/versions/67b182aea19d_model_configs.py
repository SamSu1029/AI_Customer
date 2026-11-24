"""管理员可版本化维护模型地址和加密凭据。"""
from alembic import op
import sqlalchemy as sa

revision = "67b182aea19d"
down_revision = "86bc902d14e7"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "model_configs",
        sa.Column("usage", sa.String(16), primary_key=True),
        sa.Column("model", sa.String(200), nullable=False),
        sa.Column("base_url", sa.String(1000), nullable=False),
        sa.Column("credential", sa.Text(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("usage IN ('chat','vision','rerank')", name="model_config_usage"),
        schema="hub_v1",
    )


def downgrade():
    op.drop_table("model_configs", schema="hub_v1")
