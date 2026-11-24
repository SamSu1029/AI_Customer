"""执行一次问答尝试。Redis通知失败时仍保存PG终态。"""
from datetime import datetime, timezone
from time import monotonic
import logging

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from app import query_service
from app.config import get_settings
from app.errors import ExternalServiceError
from app.models import Task, QueryTurn
from app.query_access import evidence_available
from app.query_faq import semantic_faq_attempt
from app.query_recovery import interrupt_running, query_attempt_lock
from app.query_result import notice_for
from app.workflows.query.answer import stream_answer, usage_summary
from app.workflows.query.graph import QueryGraphRunner

logger = logging.getLogger(__name__)


def _guard(sessions, task_id, attempt_id, *, generating=False, usage=None):
    with sessions() as db:
        task, turn, user = query_service.active_query(db, task_id, attempt_id)
        if not evidence_available(db, user, turn):
            raise HTTPException(403, "回答依据已失效")
        if generating:
            task.phase = "generating"
            task.updated_at = datetime.now(timezone.utc)
            turn.usage = usage_summary({**usage, "answer": None})
            db.commit()


def _finish_stopped(sessions, task_id, attempt_id, code, measured_usage, duration, state):
    with sessions() as db:
        task = db.scalar(select(Task).where(Task.id == task_id).with_for_update())
        if not task or task.attempt_id != attempt_id or task.status not in {"running", "cancelled"}:
            return None
        turn = db.scalar(select(QueryTurn).where(QueryTurn.task_id == task_id))
        if task.status == "cancelled" or task.cancel_requested:
            turn.status = task.status = task.phase = "cancelled"
            kind = "task_cancelled"
        else:
            task.status = turn.status = "failed"
            task.error_code = code
            kind = "task_failed"
            audit = {field: state[field] for field in ("direct_chunks", "hyde_chunks", "restricted_probe") if field in state}
            turn.retrieval_audit = {**audit, **state.get("retrieval_audit", {}), **turn.retrieval_audit,
                                    "result_state": "technical_error", "notice": notice_for("technical_error")}
        turn.usage, turn.duration_ms = measured_usage, duration
        task.updated_at = datetime.now(timezone.utc)
        db.commit()
        return kind


def _run_claimed(sessions, publisher, task_id, attempt_id):
    start = monotonic()
    usage = {}
    agent_budget = None
    state = {"task_id": task_id, "attempt_id": attempt_id}
    can_stream = query_service.emit(publisher, task_id, attempt_id, "task_started", {"phase": "prepare"})

    def delta(text):
        nonlocal can_stream
        _guard(sessions, task_id, attempt_id)
        if can_stream:
            can_stream = query_service.emit(publisher, task_id, attempt_id, "answer_delta", {"delta": text})

    try:
        with sessions() as db:
            task, _, _ = query_service.active_query(db, task_id, attempt_id)
            mode = task.result.get("query_mode")
        if query_service.FAQ_QUERY_ENABLED and semantic_faq_attempt(sessions, task_id, attempt_id, start):
            query_service.emit(publisher, task_id, attempt_id, "task_completed", {})
            return
        with sessions() as db:
            query_service.authorize_attempt(db, task_id, attempt_id)
            settings = query_service.query_settings(db, get_settings())
        if mode == "agent_v1":
            from app.query_agent_execution import execute_agent
            from app.workflows.query.agent_budget import AgentBudget

            agent_budget = AgentBudget()

            def phase(step):
                with sessions() as db:
                    task, _, _ = query_service.authorize_attempt(db, task_id, attempt_id)
                    task.phase = step
                    db.commit()
                query_service.emit(publisher, task_id, attempt_id, "progress", {"phase": step})

            execute_agent(sessions, settings, task_id, attempt_id, agent_budget, delta, phase, start)
        else:
            _execute_basic(sessions, settings, task_id, attempt_id, state, usage, delta, start)
    except Exception as error:
        if isinstance(error, HTTPException):
            code = "AUTHORIZATION_CHANGED" if error.status_code in {401, 403, 404} else "QUERY_STOPPED"
        elif isinstance(error, ExternalServiceError):
            code = error.code
        else:
            code = "QUERY_STORAGE_ERROR" if isinstance(error, SQLAlchemyError) else "QUERY_EXECUTION_ERROR"
        logger.warning("query attempt stopped task_id=%s attempt_id=%s code=%s", task_id, attempt_id, code)
        try:
            if agent_budget is not None:
                from app.workflows.query.agent_flow import summarize_agent_usage
                measured_usage = summarize_agent_usage(agent_budget.calls)
            else:
                measured_usage = usage_summary(usage)
            kind = _finish_stopped(sessions, task_id, attempt_id, code, measured_usage,
                                   round((monotonic() - start) * 1000), state)
        except SQLAlchemyError:
            logger.error("query status write failed task_id=%s attempt_id=%s", task_id, attempt_id)
            return  # PG恢复后，查询或迟到的投递可以识别失去连接的尝试。
        if kind:
            query_service.emit(publisher, task_id, attempt_id, kind, {})
        return
    query_service.emit(publisher, task_id, attempt_id, "task_completed", {})


def _execute_basic(sessions, settings, task_id, attempt_id, state, usage, delta, start):
    runner = QueryGraphRunner(sessions, settings, record_rerank_usage=lambda reported: usage.update(rerank=reported))
    for update in runner.graph.stream(state.copy(), stream_mode="updates"):
        for values in update.values():
            state.update(values)
            for stage in ("rewrite", "hyde"):
                if values.get(f"{stage}_attempted"):
                    usage[stage] = values[f"{stage}_usage"]
    query_service.save_basis(sessions, task_id, attempt_id,
                             [chunk["chunk_id"] for chunk in state["reranked_chunks"]],
                             [item["turn_id"] for item in state["history"]], retrieval=state,
                             usage=usage_summary(usage))
    _guard(sessions, task_id, attempt_id, generating=bool(state["reranked_chunks"]), usage=usage)
    answer, citations = stream_answer(state, settings, delta, usage)
    query_service.complete_query(sessions, task_id, attempt_id, answer=answer, citations=citations,
                                 usage=usage_summary(usage), duration_ms=round((monotonic() - start) * 1000))


def run_query_attempt(sessions, publisher, task_id, attempt_id):
    with query_attempt_lock(sessions, attempt_id) as acquired:
        if not acquired:
            return
        if query_service.claim_query(sessions, task_id, attempt_id):
            _run_claimed(sessions, publisher, task_id, attempt_id)
            return
        # Celery重投时，旧尝试已失去连接。不能重新发起生成。
        with sessions() as db:
            task = db.scalar(select(Task).where(Task.id == task_id).with_for_update())
            interrupted = bool(task and task.kind == "query" and task.attempt_id == attempt_id
                               and interrupt_running(db, task))
        if interrupted:
            query_service.emit(publisher, task_id, attempt_id, "task_failed", {})
