"""问答提交、完整依据和尝试状态的持久化边界。"""
from datetime import datetime, timezone
from importlib.util import find_spec
from urllib.parse import urlsplit
from uuid import uuid4

from fastapi import HTTPException
from redis.exceptions import RedisError
from sqlalchemy import select, update

from app.errors import ExternalServiceError
from app.models import Task, QueryTurn, TurnEvidence, Chunk, Revision, AuditEvent
from app.query_access import (query_user, turn_for_task, owned_turn, evidence_available,
                              attempt_evidence_allowed, valid_evidence, turn_data, chunk_matches)
from app.query_recovery import old_worker_active, recover_query
from app.query_result import agent_outcome, decide_result, notice_for
from app.task_service import TERMINAL

DEFAULT_QUERY_MODE = "agent_v1"
FAQ_QUERY_ENABLED = True


def query_available(settings):
    if not (settings.redis_url and settings.chat_model.strip() and settings.rerank_model.strip()
            and settings.model_api_key.get_secret_value().strip() and settings.rerank_api_key.get_secret_value().strip()):
        return False
    for endpoint in (settings.model_base_url, settings.rerank_base_url):
        try:
            url = urlsplit(endpoint)
            if url.scheme not in {"http", "https"} or not url.hostname:
                return False
        except ValueError:
            return False
    return all(find_spec(module) is not None for module in ("langchain", "langchain_openai", "openai", "dashscope"))


def query_settings(db, settings):
    from app.operations_model_config import resolve_model_settings

    effective = resolve_model_settings(db, settings, "chat", "rerank")
    if not query_available(effective):
        raise ExternalServiceError("问答服务尚未配置", code="QUERY_NOT_CONFIGURED")
    return effective


def query_snapshot(db, user, task):
    recover_query(db, task)
    turn = turn_for_task(db, task, user)
    data = turn_data(db, user, turn)
    return {"task_id": task.id, "attempt_id": task.attempt_id, "turn_id": turn.id,
            "kind": task.kind, "status": task.status, "phase": task.phase,
            "asked_at": data["asked_at"], "answered_at": data["answered_at"],
            "dispatched": task.dispatched, "error_code": task.error_code,
            "evidence_ready": data["evidence_ready"], "access_revoked": data["access_revoked"],
            "result_state": data["result_state"], "notice": data["notice"],
            **{field: data[field] for field in ("response_kind", "coverage", "open_points", "clarification")},
            "result": {"answer": data["answer"], "citations": data["citations"], "images": data["images"]}}


def retry_query(db, user, task, expected_attempt_id):
    turn_for_task(db, task, user)
    recover_query(db, task)
    # recover_query 可能提交中断状态，重新锁定当前尝试再归档。
    db.refresh(task, with_for_update=True)
    turn = turn_for_task(db, task, user)
    if task.attempt_id != expected_attempt_id or task.status not in {"failed", "interrupted", "cancelled"}:
        raise HTTPException(409, "问答状态已改变或仍在执行")
    if old_worker_active(db, task.attempt_id):
        raise HTTPException(409, "正在停止上一次执行，请稍后重试")
    evidence = list(db.scalars(select(TurnEvidence).where(TurnEvidence.turn_id == turn.id)))
    db.add(AuditEvent(id=str(uuid4()), actor_id=user.id, event_type="query.attempt_archived", object_id=turn.id,
                      details={"attempt_id": task.attempt_id, "status": task.status, "phase": task.phase,
                               "error_code": task.error_code, "usage": turn.usage, "duration_ms": turn.duration_ms,
                               "retrieval": turn.retrieval_audit,
                               "evidence": [{"chunk_id": item.chunk_id, "revision_id": item.revision_id,
                                             "content_hash": item.content_hash, "origin": item.origin} for item in evidence]}))
    for item in evidence:
        db.delete(item)
    task.attempt_id = turn.attempt_id = str(uuid4())
    task.status = turn.status = task.phase = "queued"
    task.cancel_requested = task.dispatched = False
    task.error_code = turn.rewritten_query = turn.answer = turn.usage = turn.duration_ms = None
    task.owner_token_version = user.token_version
    task.updated_at = datetime.now(timezone.utc)
    turn.evidence_ready = False
    turn.citations, turn.retrieval_audit = [], {}
    db.commit()


def cancel_query(db, user, task):
    turn = turn_for_task(db, task, user)
    if task.status not in TERMINAL:
        if task.status == "queued":
            task.phase = "cancelled"
        task.cancel_requested = True
        task.status = turn.status = "cancelled"
        task.updated_at = datetime.now(timezone.utc)
        db.add(AuditEvent(id=str(uuid4()), actor_id=user.id, event_type="query.cancelled", object_id=turn.id))
        db.commit()
    return query_snapshot(db, user, task)


def claim_query(sessions, task_id, attempt_id):
    with sessions() as db:
        claimed = db.execute(update(Task).where(Task.id == task_id, Task.attempt_id == attempt_id,
            Task.kind == "query", Task.queue == "hub_query", Task.status == "queued",
            Task.cancel_requested.is_(False)).values(status="running", phase="prepare",
                                                       updated_at=datetime.now(timezone.utc)))
        if claimed.rowcount != 1:
            return False
        turn = db.scalar(select(QueryTurn).where(QueryTurn.task_id == task_id, QueryTurn.attempt_id == attempt_id))
        if not turn:
            db.rollback()
            return False
        turn.status = "running"
        db.commit()
        return True


def active_query(db, task_id, attempt_id):
    task = db.scalar(select(Task).where(Task.id == task_id).with_for_update())
    if not task or task.attempt_id != attempt_id or task.status != "running" or task.cancel_requested:
        raise HTTPException(409, "问答已停止或执行尝试已改变")
    user = query_user(db, task.owner_id, task.owner_token_version)
    return task, turn_for_task(db, task, user), user


def authorize_attempt(db, task_id, attempt_id):
    task, turn, user = active_query(db, task_id, attempt_id)
    if not attempt_evidence_allowed(db, user, turn):
        raise HTTPException(403, "问答已读依据失效")
    return task, turn, user


def append_attempt_evidence(db, turn, user, chunk_ids=(), history_turn_ids=(), *, expected=None):
    """调用方已有当前任务锁。追加依据并在将正文发出前提交事务。"""
    if turn.evidence_ready:
        raise HTTPException(409, "本次问答依据已冻结")
    origins = {chunk_id: "retrieval" for chunk_id in chunk_ids}
    expected = expected or {}
    for history_id in history_turn_ids:
        history = owned_turn(db, history_id, user)
        if (history.id == turn.id or history.conversation_id != turn.conversation_id
                or history.status != "completed" or not evidence_available(db, user, history)):
            raise HTTPException(403, "历史回答依据已失效")
        for chunk_id in db.scalars(select(TurnEvidence.chunk_id).where(TurnEvidence.turn_id == history.id)):
            origins.setdefault(chunk_id, "history")
    for chunk_id, origin in origins.items():
        chunk = db.get(Chunk, chunk_id)
        rev = db.get(Revision, chunk.revision_id) if chunk else None
        if not rev:
            raise HTTPException(403, "回答依据已失效")
        hit = expected.get(chunk_id)
        if hit and (rev.id != hit["revision_id"] or rev.unit_id != hit["unit_id"]
                    or not chunk_matches(chunk, rev.id, hit["content_hash"])):
            raise HTTPException(403, "回答依据与检索时不一致")
        if db.get(TurnEvidence, (turn.id, chunk_id)) is not None:
            continue  # authorize_attempt 已复核已有依据。
        evidence = TurnEvidence(turn_id=turn.id, chunk_id=chunk.id, revision_id=rev.id,
                                unit_id=rev.unit_id, content_hash=chunk.content_hash, origin=origin)
        if not valid_evidence(db, user, evidence):
            raise HTTPException(403, "回答依据已失效")
        db.add(evidence)


def save_basis(sessions, task_id, attempt_id, chunk_ids, history_turn_ids=(), *, retrieval=None, usage=None):
    """生成前冻结完整依据，包括先前工具和历史已读内容。"""
    with sessions() as db:
        task, turn, user = authorize_attempt(db, task_id, attempt_id)
        expected = {item["chunk_id"]: item for item in retrieval["reranked_chunks"]} if retrieval else {}
        append_attempt_evidence(db, turn, user, chunk_ids, history_turn_ids, expected=expected)
        turn.evidence_ready = True
        if retrieval:
            turn.rewritten_query = retrieval["rewritten_query"]
            turn.retrieval_audit = {**turn.retrieval_audit, **retrieval["retrieval_audit"], "warnings": retrieval["warnings"]}
        if usage is not None:
            turn.usage = usage
        task.phase = "basis_saved"
        db.commit()


def complete_query(sessions, task_id, attempt_id, *, answer, citations, usage=None, duration_ms=None, agent_plan=None):
    """完成事务供后续回答节点调用；只有成功返回后才允许发布完成事件。"""
    with sessions() as db:
        task, turn, user = active_query(db, task_id, attempt_id)
        finish_query(db, task, turn, user, answer=answer, citations=citations, usage=usage,
                     duration_ms=duration_ms, agent_plan=agent_plan)
        db.commit()


def finish_query(db, task, turn, user, *, answer, citations, usage=None, duration_ms=None, agent_plan=None):
    """冻结依据后写入终态，调用方持有任务锁并负责提交。"""
    if (answer is None and citations) or (answer is not None and (not isinstance(answer, str) or not answer.strip())):
        raise ValueError("invalid answer or citations")
    if not all(isinstance(c, dict) and isinstance(c.get("citation_id"), int)
               and c["citation_id"] > 0 and isinstance(c.get("chunk_id"), str) for c in citations):
        raise ValueError("invalid citations")
    turn.citations = [{"citation_id": c["citation_id"], "chunk_id": c["chunk_id"]} for c in citations]
    if not evidence_available(db, user, turn):
        raise HTTPException(403, "回答依据未保存或已失效")
    audit = turn.retrieval_audit
    if agent_plan is not None:
        cited_ids = {citation["chunk_id"] for citation in turn.citations}
        agent_plan = {**agent_plan, "resolved": [key for key in agent_plan["resolved"]
                      if cited_ids.intersection(agent_plan["references_by_point"].get(key, []))]}
        audit = {**audit, "agent_plan": agent_plan}
        result_state, agent_fields = agent_outcome(db, user, audit, bool(answer))
        audit["agent_public"] = agent_fields
    elif "restricted_probe" in audit:
        result_state = decide_result(db, user, audit, bool(answer))
    elif answer:
        result_state = "answered"
    else:
        raise ValueError("notice-only result requires retrieval audit")
    turn.retrieval_audit = {**audit, "result_state": result_state,
                            "notice": notice_for(result_state, bool(answer)) if result_state else None}
    turn.answer, turn.usage, turn.duration_ms = answer, usage, duration_ms
    task.status = turn.status = "completed"
    task.phase, task.error_code = "completed", None
    task.updated_at = datetime.now(timezone.utc)


def emit(publisher, task_id, attempt_id, kind, payload):
    try:
        publisher.publish(task_id, attempt_id, kind, payload)
        return True
    except (RedisError, OSError):
        return False  # PG终态仍可回查，不重跑业务。


def execute_query(sessions, publisher, task_id, attempt_id):
    from app.query_worker import run_query_attempt
    run_query_attempt(sessions, publisher, task_id, attempt_id)
