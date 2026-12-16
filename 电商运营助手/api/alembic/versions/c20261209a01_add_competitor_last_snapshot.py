"""Complete the teacher's competitor monitor snapshot relationship.

Revision ID: c20261209a01
Revises: e9707fd44295

The local initial migration already includes the Agent platform tables. Keep
that history and add only the missing snapshot pointer, without replaying the
teacher's independent migration chain.
"""

from alembic import op
import sqlalchemy as sa

revision = "c20261209a01"
down_revision = "e9707fd44295"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("competitor_monitors") as batch_op:
        batch_op.add_column(sa.Column("last_snapshot_id", sa.Integer(), nullable=True))
        batch_op.create_foreign_key(
            "fk_competitor_monitors_last_snapshot",
            "competitor_monitor_snapshots",
            ["last_snapshot_id"],
            ["id"],
        )


def downgrade() -> None:
    with op.batch_alter_table("competitor_monitors") as batch_op:
        batch_op.drop_constraint("fk_competitor_monitors_last_snapshot", type_="foreignkey")
        batch_op.drop_column("last_snapshot_id")
