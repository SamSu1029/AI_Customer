"""身份、权限及后台任务基础表。"""
from alembic import op
import sqlalchemy as sa

revision = "hub_001"
down_revision = None
branch_labels = None
depends_on = None
SCHEMA = "hub_v1"


def upgrade():
    op.create_table("departments",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("name", sa.String(80), nullable=False, unique=True),
        sa.Column("parent_id", sa.String(36), sa.ForeignKey("hub_v1.departments.id", ondelete="RESTRICT")), schema=SCHEMA)
    op.create_table("roles",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("code", sa.String(80), nullable=False, unique=True),
        sa.Column("name", sa.String(80), nullable=False, unique=True),
        sa.Column("permission_codes", sa.JSON(), nullable=False),
        sa.Column("protected", sa.Boolean(), nullable=False), schema=SCHEMA)
    op.create_table("users",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("username", sa.String(64), unique=True, nullable=False),
        sa.Column("display_name", sa.String(80), nullable=False),
        sa.Column("password_hash", sa.String(255), nullable=False),
        sa.Column("department_id", sa.String(36), sa.ForeignKey("hub_v1.departments.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("token_version", sa.Integer(), nullable=False), schema=SCHEMA)
    op.create_table("user_roles",
        sa.Column("user_id", sa.String(36), sa.ForeignKey("hub_v1.users.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("role_id", sa.String(36), sa.ForeignKey("hub_v1.roles.id", ondelete="RESTRICT"), primary_key=True), schema=SCHEMA)
    op.create_table("platform_state",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("security_epoch", sa.Integer(), nullable=False),
        sa.Column("faq_epoch", sa.Integer(), nullable=False), schema=SCHEMA)
    op.create_table("audit_events",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("actor_id", sa.String(36)),
        sa.Column("event_type", sa.String(80), nullable=False),
        sa.Column("object_id", sa.String(36)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("details", sa.JSON(), nullable=False), schema=SCHEMA)
    op.create_table("tasks",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("attempt_id", sa.String(36), nullable=False),
        sa.Column("owner_id", sa.String(36), sa.ForeignKey("hub_v1.users.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("owner_token_version", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(80), nullable=False),
        sa.Column("queue", sa.String(32), nullable=False),
        sa.Column("idempotency_key", sa.String(80), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("dispatched", sa.Boolean(), nullable=False),
        sa.Column("cancel_requested", sa.Boolean(), nullable=False),
        sa.Column("result", sa.JSON(), nullable=False),
        sa.Column("error_code", sa.String(80)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("owner_id", "idempotency_key"),
        sa.CheckConstraint("status IN ('queued','running','completed','failed','cancelled','interrupted')", name="task_status"),
        sa.CheckConstraint("queue IN ('hub_ingestion','hub_query')", name="task_queue"), schema=SCHEMA)
    op.create_index("ix_hub_v1_tasks_status", "tasks", ["status"], schema=SCHEMA)


def downgrade():
    for table in ("tasks", "audit_events", "platform_state", "user_roles", "users", "roles", "departments"):
        op.drop_table(table, schema=SCHEMA)
