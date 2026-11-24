"""问答的身份、有效版本和完整依据检查；不加载模型或访问向量库。"""
import hashlib
from datetime import timezone

from fastapi import HTTPException
from sqlalchemy import and_, exists, or_, select, true

from app.auth import is_system_admin, permissions
from app.knowledge import readable
from app.models import Conversation, FaqEntry, QueryTurn, TurnEvidence, Chunk, Revision, KnowledgeUnit, UnitGrant, User, Task
from app.query_images import cited_images


def query_user(db, user_id, token_version=None):
    user = db.get(User, user_id)
    if not user or not user.enabled or (token_version is not None and user.token_version != token_version):
        raise HTTPException(401, "登录已失效，请重新登录")
    if "chat.ask" not in permissions(user):
        raise HTTPException(403, "当前账号没有问答权限")
    return user


def owned_conversation(db, conversation_id, user):
    query_user(db, user.id, user.token_version)
    conversation = db.get(Conversation, conversation_id)
    # 管理员也不能通过普通会话接口读取他人会话；审计入口独立实施。
    if not conversation or conversation.owner_id != user.id:
        raise HTTPException(404, "会话不存在")
    return conversation


def owned_turn(db, turn_id, user):
    turn = db.get(QueryTurn, turn_id)
    if not turn:
        raise HTTPException(404, "问答不存在")
    owned_conversation(db, turn.conversation_id, user)
    return turn


def turn_for_task(db, task, user):
    if task.owner_id != user.id:
        raise HTTPException(404, "任务不存在")
    turn = db.scalar(select(QueryTurn).where(QueryTurn.task_id == task.id).execution_options(populate_existing=True))
    if not turn or turn.attempt_id != task.attempt_id:
        raise HTTPException(404, "问答不存在")
    owned_conversation(db, turn.conversation_id, user)
    return turn


def effective_revisions(db, user):
    """两路召回共用的授权版本集合；空集合必须短路，不能省略过滤。"""
    allowed, _ = revision_scope(db, user)
    return list(allowed)


def revision_scope(db, user):
    """同时取得授权集合和仅用于内部ID探测的受限集合。"""
    query_user(db, user.id, user.token_version)
    allowed, denied = [], []
    for rev_id, allowed_now in db.execute(_published_access(user)):
        (allowed if allowed_now else denied).append(rev_id)
    return tuple(sorted(allowed)), tuple(sorted(denied))


def _published_access(user):
    grants = exists().where(UnitGrant.unit_id == KnowledgeUnit.id, or_(
        UnitGrant.kind == "global",
        and_(UnitGrant.kind == "department", UnitGrant.department_id == user.department_id),
        and_(UnitGrant.kind == "role", UnitGrant.role_id.in_([role.id for role in user.roles])),
        and_(UnitGrant.kind == "user", UnitGrant.user_id == user.id),
    ))
    allowed = true() if is_system_admin(user) else grants
    return (select(Revision.id, allowed.label("allowed")).select_from(KnowledgeUnit)
            .join(Revision, and_(Revision.id == KnowledgeUnit.active_revision_id, Revision.unit_id == KnowledgeUnit.id))
            .where(KnowledgeUnit.enabled.is_(True), KnowledgeUnit.deleted.is_(False), Revision.status == "ready"))


def restricted_hit_current(db, user, hit):
    """只读取已发布版本、授权和切片hash，不选正文、标题或对象地址。"""
    row = db.execute(_published_access(user).join(Chunk, Chunk.revision_id == Revision.id).where(
        KnowledgeUnit.id == hit["unit_id"], Revision.id == hit["revision_id"],
        Chunk.id == hit["chunk_id"], Chunk.content_hash == hit["content_hash"],
    )).one_or_none()
    return row is not None and not row.allowed


def valid_evidence(db, user, evidence):
    chunk = db.get(Chunk, evidence.chunk_id)
    rev = db.get(Revision, evidence.revision_id)
    unit = db.get(KnowledgeUnit, evidence.unit_id)
    return bool(rev and unit and rev.unit_id == unit.id
                and unit.active_revision_id == rev.id and readable(db, user, unit)
                and chunk_matches(chunk, rev.id, evidence.content_hash))


def chunk_matches(chunk, revision_id, content_hash):
    return bool(chunk and chunk.revision_id == revision_id and chunk.content_hash == content_hash
                and hashlib.sha256(chunk.content.encode("utf-8")).hexdigest() == content_hash)


def evidence_available(db, user, turn):
    if not turn.evidence_ready:
        return False
    return attempt_evidence_allowed(db, user, turn)


def attempt_evidence_allowed(db, user, turn):
    """已读依据在冻结前也须复核，避免模型继续使用已失权的上下文。"""
    published = (_published_access(user).add_columns(KnowledgeUnit.id.label("unit_id"))
                 .where(user.enabled).subquery())
    evidence = db.execute(
        select(TurnEvidence.unit_id, TurnEvidence.revision_id, TurnEvidence.chunk_id,
               TurnEvidence.content_hash, Chunk.content)
        .select_from(TurnEvidence)
        # 保留每条冻结依据，失效的依据无正文，整轮拒绝。
        .outerjoin(published, and_(published.c.id == TurnEvidence.revision_id,
                                   published.c.unit_id == TurnEvidence.unit_id, published.c.allowed.is_(True)))
        .outerjoin(Chunk, and_(Chunk.id == TurnEvidence.chunk_id, Chunk.revision_id == published.c.id,
                               Chunk.content_hash == TurnEvidence.content_hash))
        .where(TurnEvidence.turn_id == turn.id)
    ).all()
    if any(row.content is None or hashlib.sha256(row.content.encode("utf-8")).hexdigest() != row.content_hash
           for row in evidence):
        return False
    faq_id = turn.retrieval_audit.get("faq_id")
    if faq_id:
        faq = db.get(FaqEntry, faq_id, populate_existing=True)
        if not (faq and faq.enabled and faq.status == "published" and faq.answer and
                hashlib.sha256(faq.answer.encode("utf-8")).hexdigest() == turn.retrieval_audit.get("faq_answer_hash")):
            return False
        current = {(src["unit_id"], src["revision_id"], src["chunk_id"], src["content_hash"]) for src in faq.sources}
        saved = {(row.unit_id, row.revision_id, row.chunk_id, row.content_hash) for row in evidence}
        if not current or current != saved:
            return False
    # 引用不得指向完整依据以外的切片；空依据可用于明确的无依据提示。
    ids = {item.chunk_id for item in evidence}
    return all(isinstance(c, dict) and c.get("chunk_id") in ids for c in turn.citations)


def public_citations(db, turn):
    """仅返回本项目受控引用标识，不返回对象键、预签名地址或内部审计。"""
    result = []
    for citation in turn.citations:
        chunk = db.get(Chunk, citation["chunk_id"])
        rev = db.get(Revision, chunk.revision_id)
        result.append({"citation_id": citation.get("citation_id"), "chunk_id": chunk.id,
                       "revision_id": rev.id, "file_title": rev.file_title,
                       "title_path": chunk.title_path,
                       "url": f"/api/v1/turns/{turn.id}/sources/{chunk.id}"})
    return result


def utc_isoformat(value):
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat()


def turn_data(db, user, turn):
    from app.query_result import public_result

    available = evidence_available(db, user, turn)
    complete = turn.status == "completed" and available
    result_state, notice, agent_fields = public_result(db, user, turn, complete)
    answered_at = None
    if turn.status == "completed":
        task = db.get(Task, turn.task_id)
        if task and task.status == "completed" and task.attempt_id == turn.attempt_id:
            answered_at = utc_isoformat(task.updated_at)
    return {"turn_id": turn.id, "conversation_id": turn.conversation_id, "task_id": turn.task_id,
            "attempt_id": turn.attempt_id, "question": turn.question, "status": turn.status,
            "asked_at": utc_isoformat(turn.created_at), "answered_at": answered_at,
            "answer": turn.answer if complete else None,
            "citations": public_citations(db, turn) if complete else [],
            "images": cited_images(db, turn) if complete else [],
            "answer_available": complete and bool(turn.answer), "evidence_ready": turn.evidence_ready,
            "access_revoked": turn.status in {"running", "completed"} and turn.evidence_ready and not available,
            "result_state": result_state, "notice": notice, **agent_fields,
            "usage": turn.usage, "duration_ms": turn.duration_ms}


def recent_history(db, user, conversation_id, exclude_task_id=None, limit=10):
    """最近十轮中仍可使用的完整轮次；返回依据ID供下一轮保存传递依赖。"""
    owned_conversation(db, conversation_id, user)
    query = select(QueryTurn).where(QueryTurn.conversation_id == conversation_id,
                                   QueryTurn.status == "completed", or_(QueryTurn.answer.is_not(None),
                                       QueryTurn.retrieval_audit["agent_public"]["response_kind"].as_string() == "clarification"))
    if exclude_task_id:
        query = query.where(QueryTurn.task_id != exclude_task_id)
    turns = list(db.scalars(query.order_by(QueryTurn.created_at.desc(), QueryTurn.id.desc()).limit(limit)))
    return [{"turn_id": turn.id, "question": turn.question,
             "answer": turn.answer or turn.retrieval_audit.get("agent_public", {}).get("clarification"),
             "chunk_ids": list(db.scalars(select(TurnEvidence.chunk_id).where(TurnEvidence.turn_id == turn.id)))}
            for turn in reversed(turns) if evidence_available(db, user, turn)]
