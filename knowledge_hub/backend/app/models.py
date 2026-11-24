from datetime import datetime, timezone

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, JSON, String, Table, Column, Text, Index, CheckConstraint, UniqueConstraint, MetaData
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    metadata = MetaData(schema="hub_v1")


user_roles = Table(
    "user_roles", Base.metadata,
    Column("user_id", ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
    Column("role_id", ForeignKey("roles.id", ondelete="RESTRICT"), primary_key=True),
)


class Department(Base):
    __tablename__ = "departments"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    name: Mapped[str] = mapped_column(String(80), unique=True)
    parent_id: Mapped[str | None] = mapped_column(ForeignKey("departments.id", ondelete="RESTRICT"))


class Role(Base):
    __tablename__ = "roles"
    code: Mapped[str] = mapped_column(String(80), unique=True)
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    name: Mapped[str] = mapped_column(String(80), unique=True)
    permission_codes: Mapped[list[str]] = mapped_column(JSON, default=list)
    protected: Mapped[bool] = mapped_column(Boolean, default=False)


class User(Base):
    __tablename__ = "users"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    username: Mapped[str] = mapped_column(String(64), unique=True)
    display_name: Mapped[str] = mapped_column(String(80))
    password_hash: Mapped[str] = mapped_column(String(255))
    department_id: Mapped[str] = mapped_column(ForeignKey("departments.id", ondelete="RESTRICT"))
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    token_version: Mapped[int] = mapped_column(Integer, default=1)
    roles: Mapped[list[Role]] = relationship(secondary=user_roles, lazy="selectin")


class PlatformState(Base):
    __tablename__ = "platform_state"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    security_epoch: Mapped[int] = mapped_column(Integer, default=1)
    faq_epoch: Mapped[int] = mapped_column(Integer, default=1)


class AuditEvent(Base):
    __tablename__ = "audit_events"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    actor_id: Mapped[str | None] = mapped_column(String(36))
    event_type: Mapped[str] = mapped_column(String(80))
    object_id: Mapped[str | None] = mapped_column(String(36))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    details: Mapped[dict] = mapped_column(JSON, default=dict)


class Task(Base):
    __tablename__ = "tasks"
    __table_args__ = (
        UniqueConstraint("owner_id", "idempotency_key"),
        CheckConstraint("status IN ('queued','running','completed','failed','cancelled','interrupted')", name="task_status"),
        CheckConstraint("queue IN ('hub_ingestion','hub_query')", name="task_queue"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    attempt_id: Mapped[str] = mapped_column(String(36))
    owner_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    owner_token_version: Mapped[int] = mapped_column(Integer)
    revision_id: Mapped[str | None] = mapped_column(ForeignKey("revisions.id", ondelete="RESTRICT", name="fk_tasks_revision"))
    phase: Mapped[str] = mapped_column(String(80), default="queued", server_default="queued")
    kind: Mapped[str] = mapped_column(String(80))
    queue: Mapped[str] = mapped_column(String(32))
    idempotency_key: Mapped[str] = mapped_column(String(80))
    status: Mapped[str] = mapped_column(String(20), default="queued", index=True)
    dispatched: Mapped[bool] = mapped_column(Boolean, default=False)
    cancel_requested: Mapped[bool] = mapped_column(Boolean, default=False)
    result: Mapped[dict] = mapped_column(JSON, default=dict)
    error_code: Mapped[str | None] = mapped_column(String(80))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))


class Category(Base):
    __tablename__ = "categories"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    name: Mapped[str] = mapped_column(String(80))


class KnowledgeUnit(Base):
    __tablename__ = "knowledge_units"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    category_id: Mapped[str] = mapped_column(ForeignKey("categories.id", ondelete="RESTRICT"))
    owner_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    title: Mapped[str] = mapped_column(String(160))
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    deleted: Mapped[bool] = mapped_column(Boolean, default=False)
    synthetic: Mapped[bool] = mapped_column(Boolean, default=False)
    active_revision_id: Mapped[str | None] = mapped_column(String(36))
    row_version: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Revision(Base):
    __tablename__ = "revisions"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    unit_id: Mapped[str] = mapped_column(ForeignKey("knowledge_units.id", ondelete="RESTRICT"), index=True)
    original_object_key: Mapped[str] = mapped_column(Text)
    markdown_object_key: Mapped[str | None] = mapped_column(Text)
    markdown: Mapped[str | None] = mapped_column(Text)
    source_id: Mapped[str] = mapped_column(String(36), unique=True)
    provenance_revision_id: Mapped[str | None] = mapped_column(ForeignKey("revisions.id", ondelete="RESTRICT"))
    filename: Mapped[str] = mapped_column(String(255))
    file_sha256: Mapped[str] = mapped_column(String(64))
    file_title: Mapped[str] = mapped_column(String(160))
    status: Mapped[str] = mapped_column(String(32), default="pending")
    parsed_hash: Mapped[str | None] = mapped_column(String(64))
    manifest_hash: Mapped[str | None] = mapped_column(String(64))
    requested_chunks: Mapped[list | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))


class Chunk(Base):
    __tablename__ = "chunks"
    __table_args__ = (UniqueConstraint("revision_id", "chunk_index"),)
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    revision_id: Mapped[str] = mapped_column(ForeignKey("revisions.id", ondelete="RESTRICT"))
    chunk_index: Mapped[int] = mapped_column(Integer)
    title_path: Mapped[list] = mapped_column(JSON)
    content: Mapped[str] = mapped_column(Text)
    content_hash: Mapped[str] = mapped_column(String(64))


class UnitGrant(Base):
    __tablename__ = "unit_grants"
    __table_args__ = (
        CheckConstraint("(kind = 'global' AND department_id IS NULL AND role_id IS NULL AND user_id IS NULL) OR "
                        "(kind = 'department' AND department_id IS NOT NULL AND role_id IS NULL AND user_id IS NULL) OR "
                        "(kind = 'role' AND role_id IS NOT NULL AND department_id IS NULL AND user_id IS NULL) OR "
                        "(kind = 'user' AND user_id IS NOT NULL AND department_id IS NULL AND role_id IS NULL)", name="grant_subject_kind"),
        UniqueConstraint("unit_id", "department_id"), UniqueConstraint("unit_id", "role_id"), UniqueConstraint("unit_id", "user_id"),
        Index("uq_unit_global", "unit_id", unique=True, postgresql_where=Column("kind") == "global", sqlite_where=Column("kind") == "global"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    unit_id: Mapped[str] = mapped_column(ForeignKey("knowledge_units.id", ondelete="RESTRICT"))
    kind: Mapped[str] = mapped_column(String(16))
    department_id: Mapped[str | None] = mapped_column(ForeignKey("departments.id", ondelete="RESTRICT"))
    role_id: Mapped[str | None] = mapped_column(ForeignKey("roles.id", ondelete="RESTRICT"))
    user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))


class Conversation(Base):
    __tablename__ = "conversations"
    __table_args__ = (Index("ix_hub_v1_conversations_owner_created_id", "owner_id", "created_at", "id"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    owner_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), index=True)
    title: Mapped[str] = mapped_column(String(80))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))


class QueryTurn(Base):
    __tablename__ = "query_turns"
    __table_args__ = (
        CheckConstraint("status IN ('queued','running','completed','failed','cancelled','interrupted')", name="query_turn_status"),
        Index("ix_hub_v1_query_turns_conversation_created_id", "conversation_id", "created_at", "id"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    conversation_id: Mapped[str] = mapped_column(ForeignKey("conversations.id", ondelete="RESTRICT"), index=True)
    task_id: Mapped[str] = mapped_column(ForeignKey("tasks.id", ondelete="RESTRICT"), unique=True)
    attempt_id: Mapped[str] = mapped_column(String(36))
    question: Mapped[str] = mapped_column(Text)
    rewritten_query: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(20), default="queued")
    answer: Mapped[str | None] = mapped_column(Text)
    # False means the complete generation basis has not been committed yet.
    evidence_ready: Mapped[bool] = mapped_column(Boolean, default=False)
    citations: Mapped[list] = mapped_column(JSON, default=list)
    retrieval_audit: Mapped[dict] = mapped_column(JSON, default=dict)
    usage: Mapped[dict | None] = mapped_column(JSON)
    duration_ms: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))


class TurnEvidence(Base):
    __tablename__ = "turn_evidence"
    __table_args__ = (CheckConstraint("origin IN ('retrieval','history')", name="turn_evidence_origin"),)
    turn_id: Mapped[str] = mapped_column(ForeignKey("query_turns.id", ondelete="RESTRICT"), primary_key=True)
    chunk_id: Mapped[str] = mapped_column(ForeignKey("chunks.id", ondelete="RESTRICT"), primary_key=True)
    revision_id: Mapped[str] = mapped_column(ForeignKey("revisions.id", ondelete="RESTRICT"))
    unit_id: Mapped[str] = mapped_column(ForeignKey("knowledge_units.id", ondelete="RESTRICT"))
    content_hash: Mapped[str] = mapped_column(String(64))
    origin: Mapped[str] = mapped_column(String(16))


class ModelConfig(Base):
    __tablename__ = "model_configs"
    __table_args__ = (CheckConstraint("usage IN ('chat','vision','rerank')", name="model_config_usage"),)
    usage: Mapped[str] = mapped_column(String(16), primary_key=True)
    model: Mapped[str] = mapped_column(String(200))
    base_url: Mapped[str] = mapped_column(String(1000))
    credential: Mapped[str] = mapped_column(Text)
    version: Mapped[int] = mapped_column(Integer)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class FaqEntry(Base):
    __tablename__ = "faq_entries"
    __table_args__ = (CheckConstraint("status IN ('pending','published','rejected')", name="faq_status"),)
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    question: Mapped[str] = mapped_column(Text)
    answer: Mapped[str] = mapped_column(Text)
    aliases: Mapped[list] = mapped_column(JSON, default=list)
    sources: Mapped[list] = mapped_column(JSON)
    vector: Mapped[list | None] = mapped_column(JSON(none_as_null=True))
    frequency: Mapped[int] = mapped_column(Integer)
    confidence: Mapped[float] = mapped_column()
    confidence_basis: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(16), default="pending", index=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))


class KnowledgeSupplement(Base):
    __tablename__ = "knowledge_supplements"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    gap_id: Mapped[str] = mapped_column(String(64), unique=True)
    source_turn_id: Mapped[str] = mapped_column(ForeignKey("query_turns.id", ondelete="RESTRICT"))
    creator_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    title: Mapped[str] = mapped_column(String(160))
    notes: Mapped[str] = mapped_column(Text, default="")
    category_id: Mapped[str | None] = mapped_column(ForeignKey("categories.id", ondelete="RESTRICT"))
    status: Mapped[str] = mapped_column(String(24), default="open")
    retest_task_id: Mapped[str | None] = mapped_column(ForeignKey("tasks.id", ondelete="RESTRICT"))
    retest_result: Mapped[dict | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))


