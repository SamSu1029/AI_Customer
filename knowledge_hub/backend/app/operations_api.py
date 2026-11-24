"""受控运营入口，复用问答记录和知识来源授权。"""
from datetime import date, datetime, timezone
import hashlib
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import Field, StringConstraints
from sqlalchemy import func, select

from app.auth import is_system_admin, permissions
from app.main import DB, Identity
from app.knowledge import submit_task
from app.models import AuditEvent, Category, Conversation, FaqEntry, KnowledgeSupplement, PlatformState, QueryTurn, Task
from app.operations_faq import faq_data, normalize_question, sources_readable, suggestions
from app.operations_metrics import audit_turn, dashboard, group_gaps, period_dates, scoped_turns
from app.query_access import query_user
from app.schemas import Input
from app.task_service import TERMINAL, task_data

router = APIRouter(prefix="/api/v1", tags=["operations"])
TextQuery = Annotated[str, Query(max_length=200)]
Offset = Annotated[int, Query(ge=0)]
Limit = Annotated[int, Query(ge=1, le=100)]


class FaqPatch(Input):
    question: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=8000)] | None = None
    answer: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=16000)] | None = None
    aliases: list[Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=8000)]] | None = Field(default=None, max_length=12)


class FaqToggle(Input):
    enabled: bool


class SupplementInput(Input):
    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]
    notes: str = Field(default="", max_length=8000)
    category_id: str | None = Field(default=None, max_length=36)


def require(user, permission):
    if permission not in permissions(user):
        raise HTTPException(403, "当前账号没有此运营权限")


def audit(db, user, event_type, object_id, details=None):
    db.add(AuditEvent(id=str(uuid4()), actor_id=user.id, event_type=event_type,
                      object_id=object_id if len(object_id) <= 36 else None,
                      details={**(details or {}), **({"reference_id": object_id} if len(object_id) > 36 else {})}))


def page(items, offset, limit):
    return {"items": items[offset:offset + limit], "total": len(items)}


def list_faq(db, user, filters, q):
    q = normalize_question(q)
    query = (select(FaqEntry).where(*filters)
             .order_by(FaqEntry.frequency.desc(), FaqEntry.updated_at.desc(), FaqEntry.id))
    items = []
    system_admin = is_system_admin(user)
    for faq in db.scalars(query):
        if q and not any(q in normalize_question(text) for text in [faq.question, *faq.aliases]):
            continue
        source_access = sources_readable(db, user, faq.sources)
        if system_admin or source_access:
            items.append(faq_data(db, user, faq, source_access=source_access))
    return items


def reviewable_faq(db, user, faq_id, status):
    require(user, "faq.review")
    platform = db.scalar(select(PlatformState).where(PlatformState.id == 1).with_for_update())
    faq = db.get(FaqEntry, faq_id)
    if not faq or (not is_system_admin(user) and not sources_readable(db, user, faq.sources)):
        raise HTTPException(404, "FAQ 不存在或当前不可访问")
    if faq.status != status:
        raise HTTPException(409, "FAQ 状态已变化")
    return platform, faq


@router.get("/operations/faq/candidates")
def faq_candidates(user: Identity, db: DB, status: Literal["pending", "published", "rejected"] = "pending",
                   q: TextQuery = "", offset: Offset = 0, limit: Limit = 30):
    require(user, "faq.review")
    return page(list_faq(db, user, [FaqEntry.status == status], q), offset, limit)


@router.patch("/operations/faq/candidates/{faq_id}")
def edit_faq_candidate(faq_id: str, body: FaqPatch, user: Identity, db: DB):
    _, faq = reviewable_faq(db, user, faq_id, "pending")
    changes = body.model_dump(exclude_none=True)
    if "question" in changes and normalize_question(changes["question"]) != normalize_question(faq.question):
        faq.vector = None
    for field, value in changes.items():
        setattr(faq, field, value)
    if changes:
        faq.updated_at = datetime.now(timezone.utc)
        audit(db, user, "faq.candidate_updated", faq.id, {"fields": sorted(changes)})
        db.commit()
    return faq_data(db, user, faq)


@router.post("/operations/faq/candidates/{faq_id}/publish")
def publish_faq_candidate(faq_id: str, user: Identity, db: DB):
    platform, faq = reviewable_faq(db, user, faq_id, "pending")
    if not sources_readable(db, user, faq.sources):
        raise HTTPException(409, "来源已失效，请按当前知识版本重新生成候选")
    faq.status, faq.enabled, faq.updated_at = "published", True, datetime.now(timezone.utc)
    platform.faq_epoch += 1
    audit(db, user, "faq.published", faq.id)
    db.commit()
    return faq_data(db, user, faq)


@router.post("/operations/faq/candidates/{faq_id}/reject")
def reject_faq_candidate(faq_id: str, user: Identity, db: DB):
    _, faq = reviewable_faq(db, user, faq_id, "pending")
    faq.status, faq.updated_at = "rejected", datetime.now(timezone.utc)
    audit(db, user, "faq.rejected", faq.id)
    db.commit()
    return faq_data(db, user, faq)


@router.get("/operations/faqs")
def list_published_faq(user: Identity, db: DB, q: TextQuery = "",
                       enabled: bool | None = None, offset: Offset = 0, limit: Limit = 30):
    require(user, "faq.review")
    items = list_faq(db, user, [FaqEntry.status == "published"], q)
    if enabled is not None:
        items = [item for item in items if item["enabled"] == enabled]
    return page(items, offset, limit)


@router.patch("/operations/faqs/{faq_id}")
def change_faq_status(faq_id: str, body: FaqToggle, user: Identity, db: DB):
    platform, faq = reviewable_faq(db, user, faq_id, "published")
    if body.enabled and not sources_readable(db, user, faq.sources):
        raise HTTPException(409, "来源已失效，请按当前知识版本重新生成候选")
    if faq.enabled != body.enabled:
        faq.enabled, faq.updated_at = body.enabled, datetime.now(timezone.utc)
        platform.faq_epoch += 1
        audit(db, user, "faq.enabled" if body.enabled else "faq.disabled", faq.id)
        db.commit()
    return faq_data(db, user, faq)


@router.get("/faq/suggestions")
def faq_suggestions(user: Identity, db: DB, q: TextQuery = ""):
    require(user, "chat.ask")
    return {"items": suggestions(db, user, q)}


def _dates(period, start, end):
    dates = period_dates(period, start, end)
    if dates is None:
        raise HTTPException(422, "请提供有效的起止日期")
    return dates


def _admin(user):
    if not is_system_admin(user):
        raise HTTPException(403, "仅系统管理员可访问审计记录")


@router.get("/operations/dashboard")
def dashboard_data(user: Identity, db: DB, period: Literal["day", "week"] = "day",
                   start: date | None = None, end: date | None = None):
    require(user, "dashboard.view")
    return dashboard(db, user, _dates(period, start, end))


@router.get("/operations/audit/turns")
def turn_audits(user: Identity, db: DB, user_id: str | None = None, start: date | None = None,
                end: date | None = None, offset: Offset = 0, limit: Limit = 30):
    _admin(user)
    dates = _dates("day", start, end) if start is not None or end is not None else None
    statement = scoped_turns(user, dates, user_id=user_id)
    total = db.scalar(select(func.count()).select_from(statement.subquery()))
    rows = db.execute(statement.order_by(QueryTurn.created_at.desc(), QueryTurn.id).offset(offset).limit(limit))
    result = {"total": total, "items": [audit_turn(db, turn, requester, finished_at) for turn, requester, _, finished_at in rows]}
    audit(db, user, "query.audit_viewed", "query_turns", {"user_id": user_id, "returned": len(result["items"])})
    db.commit()
    return result


@router.get("/operations/audit/events")
def operation_audits(user: Identity, db: DB, event_type: TextQuery = "", offset: Offset = 0, limit: Limit = 30):
    _admin(user)
    statement = select(AuditEvent)
    if event_type:
        statement = statement.where(AuditEvent.event_type == event_type)
    total = db.scalar(select(func.count()).select_from(statement.subquery()))
    rows = db.scalars(statement.order_by(AuditEvent.created_at.desc(), AuditEvent.id).offset(offset).limit(limit))
    return {"total": total, "items": [
        {field: getattr(row, field) for field in ("id", "actor_id", "event_type", "object_id", "created_at", "details")}
        for row in rows
    ]}


@router.get("/operations/gaps")
def knowledge_gaps(user: Identity, db: DB, q: TextQuery = "", department_id: str | None = None,
                   offset: Offset = 0, limit: Limit = 30):
    require(user, "ops.review")
    return page([{key: value for key, value in row.items() if key != "source_turn_id"}
                 for row in group_gaps(db, user, q, department_id)], offset, limit)


def supplement_data(item):
    fields = ("id", "gap_id", "title", "notes", "category_id", "status",
              "retest_task_id", "retest_result", "created_at", "updated_at")
    return {field: getattr(item, field) for field in fields}


def visible_supplement(db, user, supplement_id, *, lock=False):
    require(user, "ops.review")
    statement = select(KnowledgeSupplement).where(KnowledgeSupplement.id == supplement_id)
    item = db.scalar(statement.with_for_update() if lock else statement)
    if item is None or db.execute(scoped_turns(user).where(QueryTurn.id == item.source_turn_id)).first() is None:
        raise HTTPException(404, "补充任务不存在或当前不可访问")
    return item


@router.post("/operations/gaps/{gap_id}/supplements")
def create_supplement(gap_id: str, body: SupplementInput, user: Identity, db: DB):
    require(user, "ops.review")
    if not {"knowledge.write", "knowledge.manage_all"} & permissions(user):
        raise HTTPException(403, "当前账号没有知识维护权限")
    gap = next((item for item in group_gaps(db, user) if item["id"] == gap_id), None)
    if gap is None:
        raise HTTPException(404, "知识缺口不存在")
    db.scalar(select(PlatformState.id).where(PlatformState.id == 1).with_for_update())
    item = db.scalar(select(KnowledgeSupplement).where(KnowledgeSupplement.gap_id == gap_id))
    if item is not None:
        return supplement_data(visible_supplement(db, user, item.id))
    category_id = body.category_id or gap["suggested_category_id"]
    if category_id and db.get(Category, category_id) is None:
        raise HTTPException(422, "知识分类不存在")
    item = KnowledgeSupplement(id=str(uuid4()), gap_id=gap_id, source_turn_id=gap["source_turn_id"],
                               creator_id=user.id, title=body.title, notes=body.notes, category_id=category_id)
    db.add(item)
    audit(db, user, "knowledge_gap.supplement_created", item.id)
    db.commit()
    return supplement_data(item)


@router.get("/operations/supplements")
def list_supplements(user: Identity, db: DB, offset: Offset = 0, limit: Limit = 30):
    require(user, "ops.review")
    scope = scoped_turns(user).with_only_columns(QueryTurn.id)
    statement = select(KnowledgeSupplement).where(KnowledgeSupplement.source_turn_id.in_(scope))
    total = db.scalar(select(func.count()).select_from(statement.subquery()))
    rows = db.scalars(statement.order_by(KnowledgeSupplement.created_at.desc(), KnowledgeSupplement.id)
                      .offset(offset).limit(limit))
    return {"total": total, "items": [supplement_data(item) for item in rows]}


@router.post("/operations/supplements/{supplement_id}/retest", status_code=202)
def queue_supplement_retest(supplement_id: str, request: Request, user: Identity, db: DB):
    item = visible_supplement(db, user, supplement_id, lock=True)
    if request.app.state.settings.redis_url is None:
        raise HTTPException(503, "任务组件尚未配置")
    task = db.get(Task, item.retest_task_id) if item.retest_task_id else None
    if task is not None and task.status == "running":
        from app.operations_worker import recover_operations

        recover_operations(db, task)
    if task is None or task.status not in {"queued", "running"}:
        task = Task(id=str(uuid4()), attempt_id=str(uuid4()), owner_id=user.id,
                    owner_token_version=user.token_version, kind="operations_gap_retest", queue="hub_ingestion",
                    idempotency_key=f"gap-retest:{uuid4()}", result={"supplement_id": item.id})
        db.add(task)
        db.flush()
        item.retest_task_id, item.status, item.retest_result = task.id, "retesting", None
        item.updated_at = datetime.now(timezone.utc)
        audit(db, user, "knowledge_gap.retest_queued", item.id, {"task_id": task.id})
    db.commit()
    submit_task(request, task.id)
    return supplement_data(item)


@router.post("/operations/faq/analysis", status_code=202)
def request_faq_analysis(request: Request, user: Identity, db: DB):
    if not is_system_admin(user):
        raise HTTPException(403, "仅系统管理员可运行 FAQ 聚类")
    if request.app.state.settings.redis_url is None:
        raise HTTPException(503, "任务组件尚未配置")
    from app.operations_worker import schedule_faq_analysis

    task = schedule_faq_analysis(db, user)
    submit_task(request, task.id)
    db.refresh(task)
    return task_data(task)


def _diagnostic_permission(user):
    require(user, "ops.review")
    if not {"knowledge.write", "knowledge.manage_all"} & permissions(user):
        raise HTTPException(403, "当前账号没有知识维护权限")


def _diagnosis_access(db, user, task):
    _diagnostic_permission(user)
    turn_id = task.result.get("source_turn_id")
    row = db.execute(scoped_turns(user).where(QueryTurn.id == turn_id)).first()
    if row is None:
        raise HTTPException(404, "诊断不存在或当前不可访问")
    sources = task.result.get("dependencies", [])
    if sources:
        requester = query_user(db, row[1].id)
        if not (sources_readable(db, user, sources) and sources_readable(db, requester, sources)):
            raise HTTPException(403, "诊断依据访问权限已变化")


@router.post("/operations/gaps/{gap_id}/diagnoses", status_code=202)
def queue_gap_diagnosis(gap_id: str, request: Request, user: Identity, db: DB):
    _diagnostic_permission(user)
    if request.app.state.settings.redis_url is None:
        raise HTTPException(503, "任务组件尚未配置")
    gap = next((item for item in group_gaps(db, user) if item["id"] == gap_id), None)
    if gap is None:
        raise HTTPException(404, "知识缺口不存在")
    db.scalar(select(PlatformState.id).where(PlatformState.id == 1).with_for_update())
    task = next((job for job in db.scalars(select(Task).where(
        Task.owner_id == user.id, Task.kind == "operations_gap_diagnosis", Task.status.in_(("queued", "running")),
    )) if job.result.get("gap_id") == gap_id), None)
    if task is None:
        task = Task(id=str(uuid4()), attempt_id=str(uuid4()), owner_id=user.id, owner_token_version=user.token_version,
                    kind="operations_gap_diagnosis", queue="hub_ingestion", idempotency_key=f"gap-diagnosis:{uuid4()}",
                    result={"gap_id": gap_id, "source_turn_id": gap["source_turn_id"]})
        db.add(task)
        audit(db, user, "knowledge_gap.diagnosis_queued", task.id)
    db.commit()
    submit_task(request, task.id)
    db.refresh(task)
    return task_data(task)


@router.get("/operations/diagnoses/{task_id}")
def gap_diagnosis(task_id: str, user: Identity, db: DB):
    task = db.get(Task, task_id)
    if task is None or task.kind != "operations_gap_diagnosis":
        raise HTTPException(404, "诊断不存在")
    operations_task_access(db, user, task)
    from app.operations_worker import recover_operations
    if recover_operations(db, task):
        db.commit()
    data = task_data(task)
    data["report"] = None
    if task.status == "completed":
        data["report"] = {field: task.result[field] for field in ("diagnosis", "suggestion", "draft", "tools_used")}
        data["report"]["finish_reason"] = task.result.get("finish_reason")
        data["report"]["references"] = [
            {key: source[key] for key in ("unit_id", "revision_id", "chunk_id")}
            for source in task.result.get("references", [])
        ]
    return data


@router.post("/operations/diagnoses/{task_id}/draft")
def save_diagnosis_draft(task_id: str, user: Identity, db: DB):
    task = db.get(Task, task_id)
    if task is None or task.kind != "operations_gap_diagnosis":
        raise HTTPException(404, "诊断不存在")
    operations_task_access(db, user, task)
    draft = task.result.get("draft") if task.status == "completed" else None
    if not draft:
        raise HTTPException(409, "此诊断没有可保存的草稿")
    if draft["kind"] == "supplement":
        item = create_supplement(task.result["gap_id"], SupplementInput(title=draft["title"], notes=draft["body"]),
                                 user, db)
        return {"kind": "supplement", "item": item}
    require(user, "faq.review")
    db.scalar(select(PlatformState.id).where(PlatformState.id == 1).with_for_update())
    _diagnosis_access(db, user, task)
    key = hashlib.sha256(f"diagnosis:{task.id}".encode()).hexdigest()
    faq = db.get(FaqEntry, key)
    if faq is None:
        faq = FaqEntry(id=key, question=draft["title"], answer=draft["body"], aliases=[],
                       sources=task.result["dependencies"], frequency=1, confidence=0,
                       confidence_basis="运营诊断草稿，待人工审核")
        db.add(faq)
        audit(db, user, "faq.candidate_drafted", key, {"diagnosis_id": task.id})
        db.commit()
    return {"kind": "faq", "item": faq_data(db, user, faq)}


def operations_task_access(db, user, task):
    if task.owner_id != user.id:
        raise HTTPException(404, "任务不存在")
    if task.kind == "operations_faq_analysis":
        if not is_system_admin(user):
            raise HTTPException(403, "当前账号没有此任务权限")
    elif task.kind == "operations_gap_retest":
        visible_supplement(db, user, task.result.get("supplement_id"))
    elif task.kind == "operations_gap_diagnosis":
        _diagnosis_access(db, user, task)
    else:
        raise HTTPException(404, "任务不存在")


def cancel_operations_task(db, user, task):
    item = (visible_supplement(db, user, task.result.get("supplement_id"), lock=True)
            if task.kind == "operations_gap_retest" else None)
    db.refresh(task, with_for_update=True)
    if task.status not in TERMINAL:
        task.status, task.phase, task.cancel_requested = "cancelled", "cancelled", True
        task.updated_at = datetime.now(timezone.utc)
        if item and item.retest_task_id == task.id:
            item.status, item.retest_result = "open", {"status": "cancelled"}
            item.updated_at = task.updated_at
        audit(db, user, "task.cancel", task.id)
        db.commit()
    return task_data(task)
