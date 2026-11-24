"""FAQ 命中写入标准问答轮次。只有持续有权的已发布条目可直出。"""
from hashlib import sha256
from time import monotonic

from fastapi import HTTPException
from redis import Redis
from sqlalchemy import select

from app.models import FaqEntry
from app.operations_faq import match_exact, match_semantic
from app.query_service import append_attempt_evidence, authorize_attempt, emit, finish_query
from app.task_events import TaskEventPublisher


def complete_faq(db, task, turn, user, hit, mode, start):
    if not hit or not hit.get("sources") or not (hit.get("answer") or "").strip():
        return False
    sources = {item["chunk_id"]: item for item in hit["sources"]}
    try:
        with db.begin_nested():
            append_attempt_evidence(db, turn, user, sources, expected=sources)
            turn.evidence_ready = True
            turn.retrieval_audit = {"faq_id": hit["id"], "faq_match": mode,
                                    "faq_answer_hash": sha256(hit["answer"].encode("utf-8")).hexdigest()}
            finish_query(db, task, turn, user, answer=hit["answer"],
                         citations=[{"citation_id": index, "chunk_id": chunk_id}
                                    for index, chunk_id in enumerate(sources, 1)],
                         duration_ms=round((monotonic() - start) * 1000))
    except HTTPException as error:
        if error.status_code == 403:
            return False  # 缓存命中后发生撤权或停用，继续检索。
        raise
    return True


def semantic_faq_attempt(sessions, task_id, attempt_id, start):
    with sessions() as db:
        task, turn, user = authorize_attempt(db, task_id, attempt_id)
        question = turn.question
        exact = match_exact(db, user, question)
        if complete_faq(db, task, turn, user, exact, "exact", start):
            db.commit()
            return True
        if db.scalar(select(FaqEntry.id).where(FaqEntry.status == "published", FaqEntry.enabled.is_(True)).limit(1)) is None:
            return False
    try:
        from app.integrations.embedding import get_bge_m3_embedding

        dense = get_bge_m3_embedding([question])["dense"]
        if len(dense) != 1 or not len(dense[0]):
            return False
    except Exception:
        return False  # 语义FAQ是快路径，故障回退同一正式检索路径。
    with sessions() as db:
        task, turn, user = authorize_attempt(db, task_id, attempt_id)
        hit = match_semantic(db, user, dense[0], question=question)
        if not complete_faq(db, task, turn, user, hit, "semantic", start):
            return False
        db.commit()
        return True


def publish_inline_faq(settings, task_id, attempt_id):
    if settings.redis_url is None:
        return  # 提交响应及持久快照仍可使用。
    client = Redis.from_url(settings.broker_url(), decode_responses=True, socket_connect_timeout=1, socket_timeout=1)
    try:
        publisher = TaskEventPublisher(client, max_length=settings.event_max_length, ttl_seconds=settings.event_ttl_seconds)
        if emit(publisher, task_id, attempt_id, "task_started", {"phase": "faq"}):
            emit(publisher, task_id, attempt_id, "task_completed", {})
    finally:
        client.close()
