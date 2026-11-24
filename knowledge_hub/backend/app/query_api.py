"""本人会话、问答尝试和受控来源接口。"""
from base64 import b64decode, urlsafe_b64encode
from datetime import datetime
from uuid import UUID, uuid4
from typing import Annotated
from time import monotonic

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import Field, StringConstraints
from sqlalchemy import select, tuple_
from sqlalchemy.exc import IntegrityError

from app.main import DB, Identity
from app.models import Conversation, QueryTurn, Task, User, Chunk, Revision
from app.schemas import Input
from app.errors import ExternalServiceError
from app.query_access import (query_user, owned_conversation, owned_turn, evidence_available,
                              turn_data, utc_isoformat)
from app import query_service
from app.query_faq import complete_faq, match_exact, publish_inline_faq
from app.query_images import cited_images

router = APIRouter(prefix="/api/v1", tags=["query"])
PageLimit = Annotated[int, Query(ge=1, le=100)]
PageCursor = Annotated[str | None, Query(min_length=1, max_length=128)]


class ConversationInput(Input):
    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)] = "新会话"


class TurnInput(Input):
    question: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=8000)]
    idempotency_key: str = Field(min_length=1, max_length=80)


class TurnRetry(Input):
    attempt_id: UUID


def conversation_data(item):
    return {"conversation_id": item.id, "title": item.title, "created_at": item.created_at}


def _encode_cursor(created_at, row_id):
    payload = f"{utc_isoformat(created_at)}|{row_id}".encode("ascii")
    return urlsafe_b64encode(payload).decode("ascii").rstrip("=")


def _decode_cursor(cursor):
    try:
        decoded = b64decode(cursor + "=" * (-len(cursor) % 4), altchars=b"-_", validate=True).decode("ascii")
        timestamp, row_id = decoded.split("|")
        created_at = datetime.fromisoformat(timestamp)
        row_id = str(UUID(row_id))
        if created_at.tzinfo is None or _encode_cursor(created_at, row_id) != cursor:
            raise ValueError
    except (ValueError, OverflowError):
        raise HTTPException(400, "分页游标无效") from None
    return created_at, row_id


def _history_page(db, model, scope, limit, before):
    stmt = select(model).where(scope)
    if before is not None:
        stmt = stmt.where(tuple_(model.created_at, model.id) < _decode_cursor(before))
    rows = db.scalars(stmt.order_by(model.created_at.desc(), model.id.desc()).limit(limit + 1)).all()
    page = rows[:limit]
    next_cursor = _encode_cursor(page[-1].created_at, page[-1].id) if len(rows) > limit else None
    return page, next_cursor


@router.post("/conversations", status_code=201)
def create_conversation(body: ConversationInput, user: Identity, db: DB):
    query_user(db, user.id, user.token_version)
    item = Conversation(id=str(uuid4()), owner_id=user.id, title=body.title)
    db.add(item)
    db.commit()
    return conversation_data(item)


@router.get("/conversations")
def list_conversations(user: Identity, db: DB, limit: PageLimit = 20, before: PageCursor = None):
    query_user(db, user.id, user.token_version)
    items, next_cursor = _history_page(db, Conversation, Conversation.owner_id == user.id, limit, before)
    return {"items": [conversation_data(item) for item in items], "next_cursor": next_cursor}


@router.get("/conversations/{conversation_id}")
def read_conversation(conversation_id: UUID, user: Identity, db: DB,
                      limit: PageLimit = 20, before: PageCursor = None):
    item = owned_conversation(db, str(conversation_id), user)
    turns, next_cursor = _history_page(db, QueryTurn, QueryTurn.conversation_id == item.id, limit, before)
    return {**conversation_data(item), "turns": [turn_data(db, user, turn) for turn in reversed(turns)],
            "next_cursor": next_cursor}


def existing_submission(db, user, conversation_id, body):
    task = db.scalar(select(Task).where(Task.owner_id == user.id, Task.idempotency_key == body.idempotency_key))
    if not task:
        return None
    turn = db.scalar(select(QueryTurn).where(QueryTurn.task_id == task.id))
    if task.kind != "query" or not turn or turn.conversation_id != conversation_id or turn.question != body.question:
        raise HTTPException(409, "同一提交标识不能用于不同问题或会话")
    return task


def require_ready(db, request):
    try:
        query_service.query_settings(db, request.app.state.settings)
    except ExternalServiceError:
        raise HTTPException(503, "问答生成暂未开放") from None


@router.post("/conversations/{conversation_id}/turns", status_code=202)
def submit_turn(conversation_id: UUID, body: TurnInput, user: Identity, db: DB, request: Request):
    start = monotonic()
    owned_conversation(db, str(conversation_id), user)
    # 同一用户提交串行检查去重键，唯一约束仍作为最终防线。
    db.scalar(select(User).where(User.id == user.id).with_for_update())
    task = existing_submission(db, user, str(conversation_id), body)
    if task is None:
        faq = match_exact(db, user, body.question) if query_service.FAQ_QUERY_ENABLED else None
        if faq is None:
            require_ready(db, request)
        task = Task(id=str(uuid4()), attempt_id=str(uuid4()), owner_id=user.id,
                    owner_token_version=user.token_version, kind="query", queue="hub_query",
                    idempotency_key=body.idempotency_key, result={"query_mode": query_service.DEFAULT_QUERY_MODE})
        db.add(task)
        try:
            db.flush()
            turn = QueryTurn(id=str(uuid4()), conversation_id=str(conversation_id), task_id=task.id,
                             attempt_id=task.attempt_id, question=body.question)
            db.add(turn)
            exact = complete_faq(db, task, turn, user, faq, "exact", start)
            if faq is not None and not exact:
                require_ready(db, request)
            db.commit()
            if exact:
                publish_inline_faq(request.app.state.settings, task.id, task.attempt_id)
        except IntegrityError:
            db.rollback()
            task = existing_submission(db, user, str(conversation_id), body)
            if task is None:
                raise
    # 释放提交锁/读事务后再用独立Session派发，提交重放也遵循相同边界。
    db.commit()
    if task.status == "completed":
        return query_service.query_snapshot(db, user, task)
    from app.knowledge import submit_task
    submit_task(request, task.id)
    db.refresh(task)
    return query_service.query_snapshot(db, user, task)


@router.post("/turns/{turn_id}/cancel")
def cancel_turn(turn_id: UUID, user: Identity, db: DB):
    turn = owned_turn(db, str(turn_id), user)
    task = db.scalar(select(Task).where(Task.id == turn.task_id).with_for_update())
    return query_service.cancel_query(db, user, task)


@router.post("/turns/{turn_id}/retry", status_code=202)
def retry_turn(turn_id: UUID, body: TurnRetry, user: Identity, db: DB, request: Request):
    turn = owned_turn(db, str(turn_id), user)
    require_ready(db, request)
    task = db.scalar(select(Task).where(Task.id == turn.task_id).with_for_update())
    query_service.retry_query(db, user, task, str(body.attempt_id))
    from app.knowledge import submit_task
    submit_task(request, task.id)
    db.refresh(task)
    return query_service.query_snapshot(db, user, task)


@router.get("/turns/{turn_id}/sources/{chunk_id}")
def source(turn_id: UUID, chunk_id: str, user: Identity, db: DB):
    turn = owned_turn(db, str(turn_id), user)
    if (turn.status != "completed" or not evidence_available(db, user, turn)
            or chunk_id not in {c["chunk_id"] for c in turn.citations}):
        raise HTTPException(404, "引用不存在或当前不可访问")
    chunk = db.get(Chunk, chunk_id)
    rev = db.get(Revision, chunk.revision_id)
    return {"chunk_id": chunk.id, "revision_id": rev.id, "unit_id": rev.unit_id,
            "file_title": rev.file_title, "title_path": chunk.title_path, "content": chunk.content,
            "edited": rev.provenance_revision_id is not None,
            "images": cited_images(db, turn, chunk_id=chunk_id)}
