"""知识维护与普通阅读是两个明确的授权入口。"""
import json
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal
from uuid import uuid4
import hashlib
import zipfile
from io import BytesIO

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import Response
from pydantic import Field, model_validator
from sqlalchemy import delete, func, select

from app.auth import ReadScope, can_read, permissions
from app.main import DB, Identity, commit_change
from app.models import (Category, KnowledgeUnit, Revision, Chunk, UnitGrant, Task,
                        Department, Role, User)
from app.schemas import Input
from app.integrations.minio import MinioStorage
from app.errors import AppError
from app.import_attachments import attachment_digests, attachment_signature, index_attachments, referenced_attachments, save_attachments
from app.workflows.ingestion.markdown_images import IMAGE_MIME_TYPES
from app.ingestion_limits import (
    MAX_CHUNKS_PER_REVISION, MAX_CHUNK_BYTES, MAX_UPLOAD_BYTES, MAX_UPLOAD_FILES, safe_import_basename,
)
from app.ingestion_recovery import recover_import
from app.task_service import dispatch, task_data
from app.celery_app import create_celery_app

def sha(content):
    return hashlib.sha256(content).hexdigest()

router = APIRouter(prefix="/api/v1")
DocumentFormat = Literal["pdf", "md", "docx", "txt"]
DOCUMENT_SUFFIXES = {".pdf", ".md", ".docx", ".txt"}


def may_manage(user, unit):
    codes = permissions(user)
    return "knowledge.manage_all" in codes or ("knowledge.write" in codes and unit.owner_id == user.id)


def managed(db, user, unit_id, lock=False):
    query = select(KnowledgeUnit).where(KnowledgeUnit.id == unit_id, KnowledgeUnit.deleted.is_(False))
    unit = db.scalar(query.with_for_update() if lock else query)
    if unit is None:
        raise HTTPException(404, "知识不存在")
    if not may_manage(user, unit):
        raise HTTPException(403, "当前账号没有维护权限")
    return unit


def readable(db, user, unit):
    rev = db.get(Revision, unit.active_revision_id) if unit.active_revision_id else None
    grants = list(db.scalars(select(UnitGrant).where(UnitGrant.unit_id == unit.id)))
    return can_read(user, ReadScope(enabled=unit.enabled, ready=bool(rev and rev.status == "ready"), deleted=unit.deleted,
        global_access=any(g.kind == "global" for g in grants),
        departments=frozenset(g.department_id for g in grants if g.kind == "department"),
        roles=frozenset(g.role_id for g in grants if g.kind == "role"),
        users=frozenset(g.user_id for g in grants if g.kind == "user")))


def unit_data(unit):
    return {k: getattr(unit, k) for k in ("id", "category_id", "owner_id", "title", "enabled", "synthetic", "active_revision_id", "row_version")}


def touch_knowledge(unit):
    unit.row_version += 1
    unit.updated_at = datetime.now(timezone.utc)


def grant_labels(db, unit_ids):
    query = (
        select(UnitGrant.unit_id, UnitGrant.kind, UnitGrant.department_id, UnitGrant.role_id, UnitGrant.user_id,
               Department.name, Role.name, User.display_name)
        .outerjoin(Department, Department.id == UnitGrant.department_id)
        .outerjoin(Role, Role.id == UnitGrant.role_id)
        .outerjoin(User, User.id == UnitGrant.user_id)
        .where(UnitGrant.unit_id.in_(unit_ids))
        .order_by(UnitGrant.kind, UnitGrant.id)
    )
    labels = defaultdict(list)
    for unit_id, kind, dept, role, user, dept_name, role_name, display_name in db.execute(query):
        labels[unit_id].append({
            "kind": kind, "subject_id": dept or role or user,
            "label": "全局" if kind == "global" else (dept_name or role_name or display_name),
        })
    return labels


def job_data(job):
    return {**task_data(job), "id": job.id, "revision_id": job.revision_id, "phase": job.phase}


def chunk_data(c):
    return {k: getattr(c, k) for k in ("id", "chunk_index", "title_path", "content", "content_hash")}


@router.get("/categories")
def bases(user: Identity, db: DB):
    return [{"id": b.id, "name": b.name} for b in db.scalars(select(Category).order_by(Category.id))]


class CategoryInput(Input):
    name: str = Field(min_length=1, max_length=80)


@router.post("/categories", status_code=201)
def create_category(payload: CategoryInput, user: Identity, db: DB):
    if "knowledge.write" not in permissions(user):
        raise HTTPException(403, "没有分类维护权限")
    if not payload.name.strip() or db.scalar(select(Category.id).where(Category.name == payload.name.strip())):
        raise HTTPException(409, "分类为空或已存在")
    category = Category(id=str(uuid4()), name=payload.name.strip())
    db.add(category)
    commit_change(db, user, "category.created", category.id)
    return {"id": category.id, "name": category.name}


@router.put("/categories/{category_id}")
def rename_category(category_id: str, payload: CategoryInput, user: Identity, db: DB):
    if "knowledge.write" not in permissions(user):
        raise HTTPException(403, "没有分类维护权限")
    category = db.get(Category, category_id)
    if not category:
        raise HTTPException(404, "分类不存在")
    if not payload.name.strip() or db.scalar(select(Category.id).where(Category.name == payload.name.strip(), Category.id != category_id)):
        raise HTTPException(409, "分类为空或已存在")
    category.name = payload.name.strip()
    commit_change(db, user, "category.updated", category.id)
    return {"id": category.id, "name": category.name}


@router.delete("/categories/{category_id}")
def remove_category(category_id: str, user: Identity, db: DB):
    if "knowledge.write" not in permissions(user):
        raise HTTPException(403, "没有分类维护权限")
    category = db.get(Category, category_id)
    if not category:
        raise HTTPException(404, "分类不存在")
    if category.id == "default" or db.scalar(select(KnowledgeUnit.id).where(KnowledgeUnit.category_id == category_id).limit(1)):
        raise HTTPException(409, "默认分类或仍被引用的分类不能删除")
    db.delete(category)
    commit_change(db, user, "category.deleted", category_id)
    return {"deleted": True}


@router.get("/knowledge")
def listing(user: Identity, db: DB, mode: Literal["manage", "read"] = "manage", category_id: str | None = None,
            title: str | None = None, format: DocumentFormat | None = None, enabled: bool | None = None,
            publication_status: Literal["published", "unpublished"] | None = None):
    query = (select(KnowledgeUnit).where(KnowledgeUnit.deleted.is_(False))
             .order_by(KnowledgeUnit.created_at.desc(), KnowledgeUnit.id.desc()))
    if category_id:
        query = query.where(KnowledgeUnit.category_id == category_id)
    if mode == "read":
        return [unit_data(unit) for unit in db.scalars(query) if readable(db, user, unit)]

    codes = permissions(user)
    if "knowledge.manage_all" not in codes:
        if "knowledge.write" not in codes:
            return []
        query = query.where(KnowledgeUnit.owner_id == user.id)
    latest_revision = (
        select(Revision.id).where(Revision.unit_id == KnowledgeUnit.id)
        .order_by(Revision.created_at.desc(), Revision.id.desc()).limit(1)
        .correlate(KnowledgeUnit).scalar_subquery()
    )
    query = (
        query.add_columns(Revision.id, Revision.filename, Task.status)
        .outerjoin(Revision, Revision.id == latest_revision)
        .outerjoin(Task, (Task.revision_id == Revision.id) & (Task.kind == "knowledge_import"))
    )
    if title and title.strip():
        query = query.where(KnowledgeUnit.title.icontains(title.strip(), autoescape=True))
    if format is not None:
        query = query.where(func.lower(Revision.filename).endswith("." + format))
    if enabled is not None:
        query = query.where(KnowledgeUnit.enabled.is_(enabled))
    if publication_status == "published":
        query = query.where(KnowledgeUnit.active_revision_id.is_not(None))
    elif publication_status == "unpublished":
        query = query.where(KnowledgeUnit.active_revision_id.is_(None))

    rows = db.execute(query).all()
    if not rows:
        return []
    labels = grant_labels(db, [unit.id for unit, *_ in rows])
    result = []
    for unit, revision_id, filename, processing_status in rows:
        suffix = Path(filename).suffix.lower() if filename else ""
        updated_at = unit.updated_at
        if updated_at is not None:
            if updated_at.tzinfo is None:
                updated_at = updated_at.replace(tzinfo=timezone.utc)
            updated_at = updated_at.astimezone(timezone.utc)
        result.append({
            **unit_data(unit), "display_revision_id": revision_id,
            "display_format": suffix[1:] if suffix in DOCUMENT_SUFFIXES else None,
            "processing_status": processing_status,
            "publication_status": "published" if unit.active_revision_id else "unpublished",
            "updated_at": updated_at,
            "grant_labels": labels[unit.id],
        })
    return result


@router.get("/knowledge/principals")
def principals(user: Identity, db: DB):
    if "knowledge.grant" not in permissions(user):
        raise HTTPException(403, "当前账号没有授权权限")
    return {"departments": [{"id": d.id, "name": d.name, "parent_id": d.parent_id}
                            for d in db.scalars(select(Department))],
            "roles": [{"id": r.id, "name": r.name} for r in db.scalars(select(Role))],
            "users": [{"id": u.id, "name": u.display_name} for u in db.scalars(select(User).where(User.enabled.is_(True)))]}


@router.get("/knowledge/{unit_id}")
def detail(unit_id: str, user: Identity, db: DB):
    unit = managed(db, user, unit_id)
    revisions = []
    recovered = False
    for rev in db.scalars(select(Revision).where(Revision.unit_id == unit.id).order_by(Revision.created_at.desc())):
        job = db.scalar(select(Task).where(Task.revision_id == rev.id))
        if recover_import(db, job):
            recovered = True
        revisions.append({**{k: getattr(rev, k) for k in ("id", "source_id", "filename", "status", "file_sha256", "parsed_hash", "manifest_hash", "provenance_revision_id")},
                          "chunks": [chunk_data(c) for c in db.scalars(select(Chunk).where(Chunk.revision_id == rev.id).order_by(Chunk.chunk_index))],
                          "job": job_data(job), "images": [i["image_name"] for i in job.result.get("images", [])],
                          "warnings": job.result.get("warnings", [])})
    if recovered:
        db.commit()
    grants = [{"kind": g.kind, "subject_id": g.department_id or g.role_id or g.user_id}
              for g in db.scalars(select(UnitGrant).where(UnitGrant.unit_id == unit.id))]
    return {**unit_data(unit), "revisions": revisions, "grants": grants}


def new_revision(db, settings, unit, filename, content, actor, key, provenance=None, chunks=None,
                 import_info=None, attachments=None):
    revision_id, task_id = str(uuid4()), str(uuid4())
    digest = sha(content)
    prefix = f"knowledge_hub/v1/{unit.id}/{revision_id}"
    object_key = f"{prefix}/original{Path(filename).suffix.lower()}"
    storage = MinioStorage.from_settings(settings)
    storage.upload_bytes(object_name=object_key, content=content)
    result = {"upload_sha256": digest, **(import_info or {})}
    if attachments:
        result["uploaded_images"] = save_attachments(storage, prefix, attachments)
    rev = Revision(id=revision_id, unit_id=unit.id, source_id=revision_id, filename=filename,
                   original_object_key=object_key, file_title=unit.title, file_sha256=digest,
                   status="pending", provenance_revision_id=provenance, requested_chunks=chunks)
    db.add(rev); db.flush()
    task = Task(id=task_id, attempt_id=str(uuid4()), revision_id=revision_id, owner_id=actor.id,
                owner_token_version=actor.token_version, kind="knowledge_import", queue="hub_ingestion",
                idempotency_key=key, result=result)
    db.add(task); db.flush()
    return {"document_id": unit.id, "revision_id": revision_id, "job_id": task_id, "task_id": task_id}


def submit_task(request, task_id):
    sender = getattr(request.app.state, "task_sender", None)
    if sender is None:
        sender = request.app.state.task_sender = create_celery_app(request.app.state.settings)
    dispatch(request.app.state.sessions, sender, task_id)


def import_batch_hash(files, paths, category_id, synthetic, allow_duplicate, attachments):
    descriptors = []
    for file, path in zip(files, paths, strict=True):
        if file.size is not None and file.size > MAX_UPLOAD_BYTES:
            descriptors.append((path, file.size, None))
            continue
        content = file.file.read(MAX_UPLOAD_BYTES + 1)
        file.file.seek(0)
        descriptors.append((path, file.size, sha(content)))
    payload = [category_id, synthetic, allow_duplicate, descriptors]
    if attachments:
        payload.append(attachment_digests(attachments))
    return sha(json.dumps(payload, ensure_ascii=False).encode("utf-8"))


def existing_imports(db, user_id, submission_id, batch_hash):
    # 每个文件独立提交。批次锁确保并发原样重发也只能创建一份该位置的记录。
    if db.get_bind().dialect.name == "postgresql":
        digest = hashlib.sha256(f"hub:import:{user_id}:{submission_id}".encode()).digest()
        lock_key = int.from_bytes(digest[:8], "big", signed=True)
        db.execute(select(func.pg_advisory_xact_lock(lock_key)))
    keys = [f"{submission_id}:{index}" for index in range(MAX_UPLOAD_FILES)]
    records = {task.idempotency_key: task for task in db.scalars(
        select(Task).where(Task.owner_id == user_id, Task.idempotency_key.in_(keys))
    )}
    if any(task.result.get("upload_batch_hash") not in {None, batch_hash} for task in records.values()):
        raise HTTPException(409, "提交内容或文件顺序已变化，请使用新的提交编号")
    return records


@router.post("/imports", status_code=202)
def upload(request: Request, user: Identity, db: DB, files: list[UploadFile] = File(...),
           category_id: str = Form("default"), synthetic: bool = Form(False),
           submission_id: str = Form(..., min_length=1, max_length=60), allow_duplicate: bool = Form(False),
           attachments: list[UploadFile] | None = File(None)):
    if request.app.state.settings.redis_url is None:
        raise HTTPException(503, "任务服务尚未配置")
    if not ({"knowledge.write", "knowledge.manage_all"} & permissions(user)):
        raise HTTPException(403, "当前账号没有导入权限")
    if not 1 <= len(files) <= MAX_UPLOAD_FILES:
        raise HTTPException(422, "批量最多20个文件")
    if not db.get(Category, category_id):
        raise HTTPException(422, "分类不存在")
    items, errors = [], []
    paths = [(file.filename or "document").replace("\\", "/") for file in files]
    indexed_attachments = index_attachments(attachments or [])
    batch_hash = import_batch_hash(files, paths, category_id, synthetic, allow_duplicate, indexed_attachments)
    for index, (file, relative_path) in enumerate(zip(files, paths, strict=True)):
        filename = relative_path.rsplit("/", 1)[-1]
        position = {"file_index": index, "relative_path": relative_path}
        key = f"{submission_id}:{index}"
        try:
            if not safe_import_basename(filename):
                raise HTTPException(422, "文件名包含不支持的字符或保留名称")
            if len(filename) > 255 or not Path(filename).stem.strip() or len(Path(filename).stem) > 160:
                raise HTTPException(422, "文件名过长或为空")
            suffix = Path(filename).suffix.lower()
            if suffix not in DOCUMENT_SUFFIXES:
                raise HTTPException(422, "仅支持PDF、DOCX、MD、TXT；DOC请转换后上传")
            content = file.file.read(MAX_UPLOAD_BYTES + 1)
            if not content or len(content) > MAX_UPLOAD_BYTES:
                raise HTTPException(413, "单文件须为1字节至20MiB")
            linked = {}
            if suffix == ".txt":
                from app.workflows.ingestion.plain_text import decode_text
                try:
                    decode_text(content)
                except AppError as error:
                    raise HTTPException(error.http_status, error.message) from None
            if suffix == ".md":
                try: markdown = content.decode("utf-8-sig")
                except UnicodeDecodeError: raise HTTPException(422, "文本须为UTF-8编码")
                linked = referenced_attachments(markdown, relative_path, indexed_attachments)
            if suffix == ".docx":
                try:
                    with zipfile.ZipFile(BytesIO(content)) as archive:
                        if len(archive.infolist()) > 2000 or sum(x.file_size for x in archive.infolist()) > 100*1024*1024:
                            raise HTTPException(413, "DOCX解压内容过大")
                except zipfile.BadZipFile: raise HTTPException(422, "DOCX文件损坏")
            existing = existing_imports(db, user.id, submission_id, batch_hash).get(key)
            digest = sha(content)
            images_hash = attachment_signature(linked)
            if existing:
                if (existing.kind != "knowledge_import" or existing.result.get("upload_sha256") != digest
                        or existing.result.get("upload_images_hash") != images_hash):
                    raise HTTPException(409, "同一提交编号对应的文件内容已变化")
                rev = db.get(Revision, existing.revision_id)
                if existing.result.get("relative_path", rev.filename) != relative_path:
                    raise HTTPException(409, "文件路径已变化，请使用新的提交编号")
                result = {"document_id": rev.unit_id, "revision_id": rev.id, "job_id": existing.id, "task_id": existing.id}
                db.commit()
            else:
                if not allow_duplicate:
                    duplicate = db.scalar(select(Task.id).select_from(Revision)
                        .join(KnowledgeUnit, KnowledgeUnit.id == Revision.unit_id)
                        .join(Task, Task.revision_id == Revision.id)
                        .where(Revision.file_sha256 == digest, KnowledgeUnit.deleted.is_(False),
                               KnowledgeUnit.owner_id == user.id,
                               Task.result["upload_images_hash"].as_string() == images_hash).limit(1))
                    if duplicate:
                        raise HTTPException(409, "存在相同内容，确认后可选择仍创建新资料")
                now = datetime.now(timezone.utc)
                unit = KnowledgeUnit(id=str(uuid4()), category_id=category_id, owner_id=user.id,
                                     title=Path(filename).stem, synthetic=synthetic,
                                     created_at=now, updated_at=now)
                db.add(unit); db.flush()
                result = new_revision(
                    db, request.app.state.settings, unit, filename, content, user, key,
                    import_info={"relative_path": relative_path, "upload_batch_hash": batch_hash,
                                 "upload_images_hash": images_hash},
                    attachments=linked,
                )
                commit_change(db, user, "knowledge.imported", unit.id)
            submit_task(request, result["task_id"])
            items.append({**result, **position})
        except HTTPException as error:
            db.rollback()
            errors.append({**position, "filename": filename, "status": error.status_code, "message": error.detail})
        except AppError as error:
            db.rollback()
            errors.append({**position, "filename": filename, "status": 503, "message": error.message})
    return {"items": items, "errors": errors}


class MetadataInput(Input):
    title: str = Field(min_length=1, max_length=160)
    enabled: bool
    expected_row_version: int = Field(ge=1)
    category_id: str | None = Field(default=None, min_length=1, max_length=36)


@router.put("/knowledge/{unit_id}")
def metadata(unit_id: str, payload: MetadataInput, user: Identity, db: DB):
    unit = managed(db, user, unit_id, lock=True)
    if unit.row_version != payload.expected_row_version:
        raise HTTPException(409, "知识已被更新，请刷新")
    category_id = payload.category_id if payload.category_id is not None else unit.category_id
    if category_id != unit.category_id and not db.get(Category, category_id):
        raise HTTPException(422, "分类不存在")
    title = payload.title.strip()
    if not title:
        raise HTTPException(422, "知识标题不能为空")
    if (unit.title, unit.enabled, unit.category_id) == (title, payload.enabled, category_id):
        return unit_data(unit)
    unit.title, unit.enabled, unit.category_id = title, payload.enabled, category_id
    touch_knowledge(unit)
    commit_change(db, user, "knowledge.updated", unit.id)
    return unit_data(unit)


class PublishInput(Input):
    revision_id: str
    expected_row_version: int = Field(ge=1)


@router.post("/knowledge/{unit_id}/publish")
def publish(unit_id: str, payload: PublishInput, user: Identity, db: DB):
    unit = managed(db, user, unit_id, lock=True)
    rev = db.get(Revision, payload.revision_id)
    if unit.row_version != payload.expected_row_version:
        raise HTTPException(409, "发布版本冲突，请刷新")
    if not rev or rev.unit_id != unit.id or rev.status != "ready":
        raise HTTPException(409, "修订尚未核验完成")
    if unit.active_revision_id == rev.id:
        return unit_data(unit)
    unit.active_revision_id = rev.id
    touch_knowledge(unit)
    commit_change(db, user, "knowledge.published", unit.id)
    return unit_data(unit)


class GrantInput(Input):
    kind: Literal["global", "department", "role", "user"]
    subject_id: str | None = None


class GrantsInput(Input):
    grants: list[GrantInput] = Field(max_length=100)
    expected_row_version: int = Field(ge=1)


@router.put("/knowledge/{unit_id}/grants")
def set_grants(unit_id: str, payload: GrantsInput, user: Identity, db: DB):
    unit = managed(db, user, unit_id, lock=True)
    # manage_all 只扩大可维护单元范围，不授予修改阅读 ACL 的功能权限。
    if "knowledge.grant" not in permissions(user):
        raise HTTPException(403, "当前账号没有授权权限")
    if unit.row_version != payload.expected_row_version:
        raise HTTPException(409, "授权已被更新，请刷新")
    selected = set()
    for grant in payload.grants:
        key = (grant.kind, grant.subject_id)
        if key in selected:
            raise HTTPException(422, "重复授权")
        selected.add(key)
        if grant.kind == "global":
            if grant.subject_id is not None:
                raise HTTPException(422, "全员授权不接受对象编号")
        elif not grant.subject_id or not db.get({"department": Department, "role": Role, "user": User}[grant.kind], grant.subject_id):
            raise HTTPException(422, "授权对象不存在")
    current = {(grant.kind, grant.department_id or grant.role_id or grant.user_id)
               for grant in db.scalars(select(UnitGrant).where(UnitGrant.unit_id == unit.id))}
    if selected == current:
        return unit_data(unit)
    db.execute(delete(UnitGrant).where(UnitGrant.unit_id == unit.id))
    for grant in payload.grants:
        db.add(UnitGrant(id=str(uuid4()), unit_id=unit.id, kind=grant.kind,
                        **({grant.kind + "_id": grant.subject_id} if grant.kind != "global" else {})))
    touch_knowledge(unit)
    commit_change(db, user, "knowledge.grants_updated", unit.id)
    return unit_data(unit)


@router.delete("/knowledge/{unit_id}")
def remove(unit_id: str, user: Identity, db: DB):
    unit = managed(db, user, unit_id, lock=True)
    unit.deleted = True
    touch_knowledge(unit)
    commit_change(db, user, "knowledge.deleted", unit.id)
    return {"deleted": True}


class EditedChunk(Input):
    title_path: list[str] = Field(default_factory=list, max_length=6)
    content: str = Field(min_length=1)

    @model_validator(mode="after")
    def validate_limits(self):
        if (not self.content.strip() or len(self.content.encode("utf-8")) > MAX_CHUNK_BYTES
                or any(len(x.encode("utf-8")) > 512 for x in self.title_path)):
            raise ValueError("切片过大或空白")
        return self


class EditInput(Input):
    provenance_revision_id: str
    chunks: list[EditedChunk] = Field(min_length=1, max_length=MAX_CHUNKS_PER_REVISION)
    expected_row_version: int = Field(ge=1)


@router.post("/knowledge/{unit_id}/revisions", status_code=202)
def edit_chunks(unit_id: str, payload: EditInput, request: Request, user: Identity, db: DB):
    if request.app.state.settings.redis_url is None:
        raise HTTPException(503, "导入执行器尚未启用")
    unit = managed(db, user, unit_id, lock=True)
    if unit.row_version != payload.expected_row_version:
        raise HTTPException(409, "知识已被更新，请刷新")
    previous = db.get(Revision, payload.provenance_revision_id)
    if not previous or previous.unit_id != unit.id:
        raise HTTPException(422, "原修订不存在")
    chunks = [{"chunk_index": i, **c.model_dump()} for i, c in enumerate(payload.chunks)]
    content = "\n\n".join(c["content"] for c in chunks).encode("utf-8")
    if len(content) > 8 * 1024 * 1024:
        raise HTTPException(413, "维护文本过大")
    result = new_revision(db, request.app.state.settings, unit, "人工维护版.md", content, user, "edit-"+uuid4().hex, previous.id, chunks)
    touch_knowledge(unit)
    commit_change(db, user, "knowledge.revision_created", unit.id)
    submit_task(request, result["task_id"])
    return result


def source_response(request, db, user, unit, revision, view, admin):
    original_version, revision_id = unit.row_version, revision.id
    unit_id, user_id, token_version = unit.id, user.id, user.token_version
    if view == "chunks":
        data = [chunk_data(c) for c in db.scalars(select(Chunk).where(Chunk.revision_id == revision.id).order_by(Chunk.chunk_index))]
    elif view == "normalized":
        if revision.markdown is None:
            raise HTTPException(409, "正文尚未解析完成")
        data = revision.markdown.encode("utf-8")
    else:
        key = revision.original_object_key
        db.rollback()
        data = MinioStorage.from_settings(request.app.state.settings).download_bytes(object_name=key)
    db.expire_all()
    fresh_user, fresh_unit = db.get(User, user_id), db.get(KnowledgeUnit, unit_id)
    if not fresh_user.enabled or fresh_user.token_version != token_version:
        raise HTTPException(401, "登录已失效，请重新登录")
    allowed = may_manage(fresh_user, fresh_unit) if admin else readable(db, fresh_user, fresh_unit)
    if (not allowed or fresh_unit.deleted or fresh_unit.row_version != original_version
        or (not admin and fresh_unit.active_revision_id != revision_id)):
        raise HTTPException(403, "当前无权读取此知识")
    if view == "chunks":
        return data
    return Response(data, media_type="text/plain; charset=utf-8" if view == "normalized" else "application/octet-stream",
                    headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
                             "Content-Disposition": "attachment; filename=document"})


@router.get("/knowledge/{unit_id}/source")
def source(unit_id: str, request: Request, user: Identity, db: DB,
           view: Literal["original", "normalized", "chunks"] = "normalized"):
    unit = db.get(KnowledgeUnit, unit_id)
    if not unit or not readable(db, user, unit):
        raise HTTPException(404, "知识不存在或当前不可访问")
    return source_response(request, db, user, unit, db.get(Revision, unit.active_revision_id), view, False)


@router.get("/knowledge/{unit_id}/revisions/{revision_id}/preview")
def preview(unit_id: str, revision_id: str, request: Request, user: Identity, db: DB,
            view: Literal["original", "normalized", "chunks"] = "normalized"):
    unit = managed(db, user, unit_id)
    rev = db.get(Revision, revision_id)
    if not rev or rev.unit_id != unit.id:
        raise HTTPException(404, "修订不存在")
    return source_response(request, db, user, unit, rev, view, True)


@router.get("/knowledge/{unit_id}/revisions/{revision_id}/assets/{name:path}")
def asset(unit_id: str, revision_id: str, name: str, request: Request, user: Identity, db: DB):
    unit, rev = db.get(KnowledgeUnit, unit_id), db.get(Revision, revision_id)
    def allowed():
        return bool(unit and rev and not unit.deleted and rev.unit_id == unit.id and
                    (may_manage(user, unit) or (unit.active_revision_id == rev.id and readable(db, user, unit))))
    if not allowed():
        raise HTTPException(404, "附件不存在或当前不可访问")
    task = db.scalar(select(Task).where(Task.revision_id == revision_id))
    image = next((i for i in task.result.get("images", []) if i["image_name"] == name), None)
    if not image or not image["object_key"].startswith(f"knowledge_hub/v1/{unit_id}/"):
        raise HTTPException(404, "附件不存在")
    key, user_id, version = image["object_key"], user.id, user.token_version
    db.rollback()
    data = MinioStorage.from_settings(request.app.state.settings).download_bytes(object_name=key)
    db.expire_all()
    user = db.get(User, user_id)
    unit, rev = db.get(KnowledgeUnit, unit_id), db.get(Revision, revision_id)
    if not user.enabled or user.token_version != version or not allowed():
        raise HTTPException(403, "当前无权读取此附件")
    return Response(data, media_type=IMAGE_MIME_TYPES.get(Path(name).suffix.lower(), "application/octet-stream"), headers={
        "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
        "Content-Disposition": "attachment; filename=image"})

