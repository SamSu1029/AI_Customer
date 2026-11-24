import asyncio
import re
from datetime import datetime, timezone
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import Field
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy import select
from sqlalchemy.exc import OperationalError as DatabaseOperationalError

from app.auth import is_system_admin
from app.celery_app import create_celery_app
from app.ingestion_progress import PROGRESS_KEY
from app.ingestion_recovery import IMPORT_ACTOR_KEY, WORKER_RESULT_KEY, recover_import
from app.main import DB, Identity, current_user
from app.models import AuditEvent, Task
from app.schemas import Input
from app.task_events import TaskEventReader, TERMINAL_EVENTS, control_event
from app.task_service import OPERATIONS_KINDS, TERMINAL, dispatch, task_data

router = APIRouter(prefix="/api/v1", tags=["tasks"])


class RuntimeCheck(Input):
    queue: Literal["hub_ingestion", "hub_query"]
    idempotency_key: str = Field(min_length=1, max_length=80)


def owned_task(db, task_id: str, user):
    task = db.get(Task, task_id)
    if not task:
        raise HTTPException(404, "任务不存在")
    if task.kind == "query":
        from app.query_access import turn_for_task
        turn_for_task(db, task, user)
        return task
    if task.kind == "knowledge_import":
        from app.models import Revision
        from app.knowledge import managed
        rev = db.get(Revision, task.revision_id)
        managed(db, user, rev.unit_id)
        return task
    if task.kind in OPERATIONS_KINDS:
        from app.operations_api import operations_task_access
        operations_task_access(db, user, task)
        return task
    if task.owner_id != user.id:
        raise HTTPException(404, "任务不存在")
    if task.kind != "runtime_check" or not is_system_admin(user):
        raise HTTPException(403, "当前账号没有此任务权限")
    return task


@router.post("/admin/runtime-checks", status_code=202)
def runtime_check(body: RuntimeCheck, user: Identity, db: DB, request: Request):
    if not is_system_admin(user):
        raise HTTPException(403, "仅系统管理员可执行运行检查")
    settings = request.app.state.settings
    if settings.redis_url is None:
        raise HTTPException(503, "任务组件尚未配置")
    task = db.scalar(select(Task).where(Task.owner_id == user.id,
                                      Task.idempotency_key == body.idempotency_key))
    if task:
        if task.queue != body.queue or task.kind != "runtime_check":
            raise HTTPException(409, "同一提交标识不能用于不同任务")
    else:
        task = Task(id=str(uuid4()), attempt_id=str(uuid4()), owner_id=user.id,
                    owner_token_version=user.token_version, kind="runtime_check", queue=body.queue,
                    idempotency_key=body.idempotency_key)
        db.add(task)
        db.add(AuditEvent(id=str(uuid4()), actor_id=user.id,
                         event_type="runtime.check", object_id=task.id))
        db.commit()
    sender = getattr(request.app.state, "task_sender", None)
    if sender is None:
        sender = request.app.state.task_sender = create_celery_app(settings)
    dispatch(request.app.state.sessions, sender, task.id)
    db.refresh(task)
    return task_data(task)


@router.get("/tasks/{task_id}")
def read_task(task_id: UUID, user: Identity, db: DB):
    return visible_task(db, user, owned_task(db, str(task_id), user))


def visible_task(db, user, task):
    if task.kind == "query":
        from app.query_service import query_snapshot
        return query_snapshot(db, user, task)
    if task.kind == "knowledge_import" and recover_import(db, task):
        db.commit()
    if task.kind in OPERATIONS_KINDS:
        from app.operations_worker import recover_operations
        if recover_operations(db, task):
            db.commit()
    return task_data(task)


def lock_for_task_change(db, task):
    if task.kind != "knowledge_import":
        db.refresh(task, with_for_update=True)
        return
    try:
        db.refresh(task, with_for_update={"nowait": True})
    except DatabaseOperationalError as error:
        if getattr(error.orig, "sqlstate", None) != "55P03":
            raise
        raise HTTPException(409, "任务状态正在更新，请刷新后重试") from None


@router.post("/tasks/{task_id}/cancel")
def cancel_task(task_id: UUID, user: Identity, db: DB):
    # 行锁与Worker终态提交串行，已完成任务不改成取消。
    task = owned_task(db, str(task_id), user)
    if task.kind in OPERATIONS_KINDS:
        from app.operations_api import cancel_operations_task
        return cancel_operations_task(db, user, task)
    lock_for_task_change(db, task)
    if task.kind == "query":
        from app.query_service import cancel_query
        return cancel_query(db, user, task)
    if task.status not in TERMINAL:
        if task.status == "queued":
            task.phase = "cancelled"
        task.cancel_requested = True
        task.status = "cancelled"
        if task.kind == "knowledge_import":
            task.updated_at = datetime.now(timezone.utc)
            if task.phase == "cancelled":
                from app.models import Revision
                db.get(Revision, task.revision_id).status = "cancelled"
        db.add(AuditEvent(id=str(uuid4()), actor_id=user.id,
                         event_type="task.cancel", object_id=task.id))
        db.commit()
    return task_data(task)


@router.post("/tasks/{task_id}/retry", status_code=202)
def retry_task(task_id: UUID, user: Identity, db: DB, request: Request):
    task = owned_task(db, str(task_id), user)
    if task.kind == "query":
        raise HTTPException(409, "请通过问答轮次重试，并提供上一次尝试编号")
    if task.kind in OPERATIONS_KINDS:
        raise HTTPException(409, "请从运营页面重新发起")
    recovered = task.kind == "knowledge_import" and recover_import(db, task)
    if task.kind == "knowledge_import" and not recovered:
        # 仍在执行时直接拒绝，避免等待 Worker 正在提交的阶段事务。
        if task.status in {"queued", "running"}:
            raise HTTPException(409, "任务仍在执行，不能重复提交")
        if task.cancel_requested and task.phase != "cancelled":
            raise HTTPException(409, "等待Worker确认取消后再重试")
    if not recovered:
        lock_for_task_change(db, task)
    if task.status == "completed":
        return {**task_data(task), "id": task.id}
    if task.status not in {"failed", "cancelled", "interrupted"}:
        raise HTTPException(409, "任务仍在执行，不能重复提交")
    # 取消标记可能先于旧Worker退出落库；运行中的取消任务不允许立即重试。
    if task.cancel_requested and task.phase != "cancelled":
        raise HTTPException(409, "等待Worker确认取消后再重试")
    restart_mineru = task.kind == "knowledge_import" and task.error_code == "MINERU_PARSE_FAILED"
    task.attempt_id, task.status, task.dispatched = str(uuid4()), "queued", False
    task.owner_token_version = user.token_version
    task.cancel_requested, task.error_code = False, None
    if task.kind == "knowledge_import":
        task.phase = "queued"
        task.updated_at = datetime.now(timezone.utc)
        result = {key: value for key, value in task.result.items()
                  if key not in {WORKER_RESULT_KEY, "error_message", PROGRESS_KEY}}
        # 云端明确解析失败的批次不能恢复；用户重试时重新提交原 PDF。
        # 网络中断、轮询超时及后续节点失败仍保留批次，避免重复解析。
        if restart_mineru:
            result.pop("mineru_batch_id", None)
        # 维持原提交者的去重键，Worker 使用本次重试人的身份校验。
        task.result = {**result, IMPORT_ACTOR_KEY: user.id,
                       PROGRESS_KEY: {"attempt_id": task.attempt_id, "stages": []}}
    else:
        task.owner_id = user.id
    if task.revision_id:
        from app.models import Revision
        db.get(Revision, task.revision_id).status = "pending"
    db.commit()
    from app.knowledge import submit_task
    submit_task(request, task.id)
    return {**task_data(task), "id": task.id}


def fresh_snapshot(request: Request, task_id: str, credentials):
    with request.app.state.sessions() as db:
        user = current_user(request, db, credentials)
        return visible_task(db, user, owned_task(db, task_id, user))


def query_event(event, snapshot):
    """问答事件只转发公开字段；旧导入和运维事件保持原契约。"""
    if snapshot["kind"] != "query":
        return event
    if event.type in {"answer_delta", "task_completed"} and not snapshot["evidence_ready"]:
        raise HTTPException(403, "回答依据尚未保存")
    if event.type == "answer_delta":
        if snapshot["status"] not in {"running", "completed"}:
            return None
        delta = event.data.get("delta", "")
        if not isinstance(delta, str):
            raise HTTPException(403, "回答事件格式无效")
        return event.model_copy(update={"data": {"delta": delta}})
    if event.type in TERMINAL_EVENTS:
        if event.type == "task_completed" and snapshot["status"] != "completed":
            raise HTTPException(403, "回答尚未完成持久化")
        return event.model_copy(update={"data": snapshot})
    if event.type in {"task_started", "progress"}:
        return event.model_copy(update={"data": {"phase": snapshot["phase"], "status": snapshot["status"]}})
    return None


async def event_stream(request, task_id, attempt_id, cursor, credentials, reader):
    """每次转发与重放均读取当前身份，不沿用订阅建立时的权限快照。"""
    while not await request.is_disconnected():
        try:
            snapshot = await asyncio.to_thread(fresh_snapshot, request, task_id, credentials)
            if snapshot.get("access_revoked"):
                raise HTTPException(403, "回答依据已失效")
            if snapshot["attempt_id"] != attempt_id:
                yield control_event("resync_required", {"reason": "attempt_changed"})
                return
            if snapshot["status"] == "cancelled":
                yield control_event("task_cancelled", snapshot)
                return
            if snapshot["kind"] == "knowledge_import" and snapshot["status"] == "interrupted":
                yield control_event("task_snapshot", snapshot)
                return
            first = await reader.first_event(task_id, attempt_id)
            if first:
                first_id, fields = first
                if ((cursor == "0-0" and fields["type"] != "task_started") or
                    (cursor != "0-0" and tuple(map(int, cursor.split("-"))) < tuple(map(int, first_id.split("-"))))):
                    yield control_event("resync_required", {"reason": "events_trimmed"})
                    return
            elif snapshot["status"] in TERMINAL:
                yield control_event("task_snapshot", snapshot)
                return
            events = await reader.read_after(task_id, attempt_id, cursor,
                                             request.app.state.settings.event_block_ms)
            for event in events:
                snapshot = await asyncio.to_thread(fresh_snapshot, request, task_id, credentials)
                if snapshot.get("access_revoked"):
                    raise HTTPException(403, "回答依据已失效")
                if snapshot["attempt_id"] != attempt_id or snapshot["status"] == "cancelled":
                    if snapshot["kind"] == "query" and snapshot["attempt_id"] != attempt_id:
                        yield control_event("resync_required", {"reason": "attempt_changed"})
                    else:
                        yield control_event("task_snapshot", snapshot)
                    return
                visible = query_event(event, snapshot)
                if visible is not None:
                    yield visible.sse()
                cursor = event.event_id
                if event.type in TERMINAL_EVENTS:
                    return
            if not events:
                snapshot = await asyncio.to_thread(fresh_snapshot, request, task_id, credentials)
                if snapshot.get("access_revoked"):
                    raise HTTPException(403, "回答依据已失效")
                if snapshot["kind"] == "query" and snapshot["attempt_id"] != attempt_id:
                    yield control_event("resync_required", {"reason": "attempt_changed"})
                    return
                if snapshot["status"] in TERMINAL:
                    yield control_event("task_snapshot", snapshot)
                    return
                yield ": heartbeat\n\n"
        except HTTPException:
            yield control_event("access_revoked", {"message": "访问权限已失效"})
            return
        except (RedisError, OSError):
            yield control_event("stream_unavailable", {"message": "事件服务暂时不可用，请查询任务状态"})
            return


@router.get("/tasks/{task_id}/events")
async def subscribe(task_id: UUID, request: Request, user: Identity, db: DB,
                    last_event_id: str = "0-0", attempt_id: UUID | None = None):
    from fastapi.security import HTTPAuthorizationCredentials
    task = owned_task(db, str(task_id), user)
    cursor = request.headers.get("last-event-id", last_event_id)
    if not re.fullmatch(r"\d{1,20}-\d{1,20}", cursor):
        raise HTTPException(422, "事件游标无效")
    if task.kind == "query" and ((cursor != "0-0" and attempt_id is None)
                                 or (attempt_id is not None and str(attempt_id) != task.attempt_id)):
        raise HTTPException(409, "请核对当前问答尝试后重连")
    settings = request.app.state.settings
    if settings.redis_url is None:
        raise HTTPException(503, "任务组件尚未配置")
    credentials = HTTPAuthorizationCredentials(scheme="Bearer",
                                               credentials=request.headers["authorization"].split(" ", 1)[1])
    attempt_id = task.attempt_id

    async def stream():
        client = Redis.from_url(settings.broker_url(), decode_responses=True,
                                socket_connect_timeout=5, socket_timeout=settings.event_block_ms / 1000 + 5)
        try:
            async for message in event_stream(request, str(task_id), attempt_id, cursor,
                                               credentials, TaskEventReader(client)):
                yield message
        finally:
            await client.aclose()
    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
