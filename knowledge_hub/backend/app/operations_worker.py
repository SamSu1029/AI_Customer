"""运行现有队列上的运营任务，存储结果后再发布事件。"""
from datetime import datetime, timezone
import logging
from threading import Lock
from uuid import uuid4

from fastapi import HTTPException
from redis.exceptions import RedisError
from sqlalchemy import select

from app.auth import is_system_admin, permissions
from app.config import get_settings
from app.errors import AppError, ExternalServiceError
from app.integrations.rerank import rerank_texts
from app.models import Conversation, KnowledgeSupplement, PlatformState, QueryTurn, Role, Task, User, user_roles
from app.operations_analysis import analyze_faq, grounded_answer
from app.operations_api import visible_supplement
from app.operations_faq import sources_readable
from app.operations_metrics import SHANGHAI
from app.operations_model_config import resolve_model_settings
from app.query_access import query_user, revision_scope
from app.query_recovery import old_worker_active, query_attempt_lock
from app.task_service import OPERATIONS_KINDS, task_data

log = logging.getLogger(__name__)
_faq_analysis_lock = Lock()


def _analyze_faq_serially(sessions, settings, check):
    # 定时与手动分析都会刷新同一窗口的频次，保留批次级串行。
    while not _faq_analysis_lock.acquire(timeout=0.5):
        check()
    try:
        check()
        return analyze_faq(sessions, settings, check, datetime.now(timezone.utc))
    finally:
        _faq_analysis_lock.release()


def schedule_faq_analysis(db, user=None):
    db.scalar(select(PlatformState.id).where(PlatformState.id == 1).with_for_update())
    scheduled = user is None
    if scheduled:
        user = db.scalar(select(User).join(user_roles).join(Role)
                         .where(Role.code == "system_admin", User.enabled.is_(True)).order_by(User.id).limit(1))
    if user is None:
        return None
    day = datetime.now(SHANGHAI).date()
    key = f"faq-analysis:{day.isoformat()}" if scheduled else f"faq-manual:{uuid4()}"
    statement = select(Task).where(Task.kind == "operations_faq_analysis")
    if scheduled:
        statement = statement.where(Task.idempotency_key == key)
    else:
        statement = statement.where(Task.owner_id == user.id, Task.status.in_(("queued", "running")))
    task = db.scalar(statement.order_by(Task.created_at.desc()).limit(1))
    if task is None:
        task = Task(id=str(uuid4()), attempt_id=str(uuid4()), owner_id=user.id,
                    owner_token_version=user.token_version, kind="operations_faq_analysis", queue="hub_ingestion",
                    idempotency_key=key)
        db.add(task)
    db.commit()
    return task


def _checked_actor(db, task):
    user = db.get(User, task.owner_id)
    if not user or not user.enabled or user.token_version != task.owner_token_version:
        raise HTTPException(403, "运营任务权限已变化")
    if task.kind == "operations_faq_analysis":
        if not is_system_admin(user):
            raise HTTPException(403, "运营任务权限已变化")
    elif "ops.review" not in permissions(user):
        raise HTTPException(403, "运营任务权限已变化")
    return user


def _supplement_request(db, actor, supplement_id):
    item = visible_supplement(db, actor, supplement_id)
    turn = db.get(QueryTurn, item.source_turn_id)
    conversation = db.get(Conversation, turn.conversation_id)
    return conversation.owner_id, turn.question


def retest_gap(sessions, settings, check, supplement_id):
    from app.workflows.query.nodes import _resolve_candidates
    from app.workflows.query.search import hybrid_hits

    with sessions() as db:
        requester_id, question = _supplement_request(db, check(db), supplement_id)
        try:
            requester = query_user(db, requester_id)
        except HTTPException:
            return {"status": "unverifiable"}, None
        scope = revision_scope(db, requester)
        token_version = requester.token_version
    options = {"probe_revisions": scope[1]}
    hits, probe = hybrid_hits(settings, question, scope[0], **options)

    def requester_current(db):
        check(db)
        try:
            user = query_user(db, requester_id, token_version)
        except HTTPException:
            return None
        return user if revision_scope(db, user) == scope else None

    def sources_current(db, sources):
        user = requester_current(db)
        return user is not None and sources_readable(db, user, sources)

    with sessions() as db:
        user = requester_current(db)
        if user is None:
            return {"status": "unverifiable"}, None
        candidates, blocked = _resolve_candidates(db, user, hits)
        if blocked:
            return {"status": "unverifiable"}, None
    scores = rerank_texts(question, [candidate["content"] for candidate in candidates], settings)
    best = max((score for _, score in scores), default=None)
    selected = [candidates[index] for index, score in sorted(scores, key=lambda item: item[1], reverse=True)
                if score >= settings.rerank_min_score][:settings.rerank_top_k]
    if not selected:
        status = "unresolved" if probe["state"] in {"not_needed", "threshold_applied"} and not probe["qualified"] else "unverifiable"
        return {"status": status, "highest_relevance": best}, requester_current
    with sessions() as db:
        if not sources_current(db, candidates):
            return {"status": "unverifiable"}, None
    passages = [{"id": index, "text": candidate["content"][:2200]} for index, candidate in enumerate(selected, 1)]
    answer = grounded_answer(settings, question, passages)
    return {"status": "resolved" if answer else "unresolved", "highest_relevance": best}, lambda db: sources_current(db, candidates)


def execute_operations(sessions, publisher, task_id, attempt_id):
    with query_attempt_lock(sessions, attempt_id) as locked:
        if locked:
            _run_operations(sessions, publisher, task_id, attempt_id)


def recover_operations(db, task):
    """只在本次 Worker 已丢失 PG 锁时标记中断，保留原尝试。"""
    if (task.status != "running" or db.get_bind().dialect.name != "postgresql"
            or old_worker_active(db, task.attempt_id)):
        return False
    attempt_id = task.attempt_id
    supplement_id = task.result.get("supplement_id")
    item = (db.scalar(select(KnowledgeSupplement).where(KnowledgeSupplement.id == supplement_id).with_for_update())
            if supplement_id else None)
    db.refresh(task, with_for_update=True)
    if task.attempt_id != attempt_id or task.status != "running":
        return False
    task.status, task.phase, task.error_code = "interrupted", "interrupted", "OPERATIONS_INTERRUPTED"
    task.updated_at = datetime.now(timezone.utc)
    if item and item.retest_task_id == task.id:
        item.status = "open"
        item.retest_result = {"status": task.status, "error_code": task.error_code}
        item.updated_at = task.updated_at
    return True


def _run_operations(sessions, publisher, task_id, attempt_id):
    with sessions() as db:
        task = db.scalar(select(Task).where(
            Task.id == task_id, Task.attempt_id == attempt_id, Task.kind.in_(OPERATIONS_KINDS),
            Task.status == "queued", Task.queue == "hub_ingestion",
        ).with_for_update())
        if task is None:
            return
        task.status, task.phase, task.updated_at = "running", "analyzing", datetime.now(timezone.utc)
        kind, parameters = task.kind, task.result
        db.commit()

    def emit(event, payload):
        try:
            publisher.publish(task_id, attempt_id, event, payload)
        except (RedisError, OSError):
            log.warning("operations event unavailable task_id=%s", task_id)

    def check(db=None):
        if db is None:
            with sessions() as session:
                return check(session)
        current = db.get(Task, task_id, populate_existing=True)
        if (current is None or current.attempt_id != attempt_id or current.status != "running"
                or current.cancel_requested):
            raise HTTPException(409, "任务已结束")
        return _checked_actor(db, current)

    emit("task_started", {"phase": "analyzing"})
    result, validate_result, error_code = {}, None, None
    diagnosis_protocol = None
    try:
        with sessions() as db:
            check(db)
            usages = ("chat",) if kind == "operations_faq_analysis" else ("chat", "rerank")
            settings = resolve_model_settings(db, get_settings(), *usages)
        if kind == "operations_faq_analysis":
            result = _analyze_faq_serially(sessions, settings, check)
        elif kind == "operations_gap_retest":
            result, validate_result = retest_gap(sessions, settings, check, parameters["supplement_id"])
        elif kind == "operations_gap_diagnosis":
            from app.operations_diagnosis import diagnose_gap

            result, validate_result = diagnose_gap(sessions, settings, check, parameters["source_turn_id"])
        else:
            raise ExternalServiceError("运营任务类型未启用", code="OPERATIONS_NOT_CONFIGURED")
    except Exception as error:
        error_code = (error.code if isinstance(error, AppError) else
                      "AUTHORIZATION_CHANGED" if isinstance(error, HTTPException) else "OPERATIONS_EXECUTION_ERROR")
        if (kind == "operations_gap_diagnosis" and isinstance(error, ExternalServiceError)
                and error.code.startswith("QUERY_AGENT_")):
            # 共享动作层只提供固定枚举、字段名和计数，不保存原始响应/参数。
            diagnosis_protocol = error.details.get("protocol")
        log.warning("operations attempt stopped task_id=%s code=%s", task_id, error_code)
    with sessions() as db:
        # 补充任务入口也先锁补充记录，避免与重新复测竞争时锁顺序反转。
        supplement_id = parameters.get("supplement_id")
        item = (db.scalar(select(KnowledgeSupplement).where(KnowledgeSupplement.id == supplement_id).with_for_update())
                if supplement_id else None)
        task = db.scalar(select(Task).where(Task.id == task_id).with_for_update())
        if task is None or task.attempt_id != attempt_id:
            return
        if task.cancel_requested or task.status == "cancelled":
            status, error_code = "cancelled", None
        else:
            try:
                check(db)
                if not error_code and validate_result is not None and not validate_result(db):
                    result = {"status": "unverifiable"}
            except HTTPException:
                error_code = "AUTHORIZATION_CHANGED"
            status = "failed" if error_code else "completed"
        task.status, task.phase, task.error_code = status, status, error_code
        task.updated_at = datetime.now(timezone.utc)
        task.result = {**parameters, **(result if status == "completed" else {})}
        if status == "failed" and diagnosis_protocol is not None:
            task.result = {**task.result, "agent_protocol": diagnosis_protocol}
        if item and item.retest_task_id == task.id:
            item.status = result["status"] if status == "completed" else "open"
            item.retest_result = result if status == "completed" else {"status": status, "error_code": error_code}
            item.updated_at = task.updated_at
        db.commit()
        payload = task_data(task)
    emit({"completed": "task_completed", "failed": "task_failed", "cancelled": "task_cancelled"}[status], payload)
