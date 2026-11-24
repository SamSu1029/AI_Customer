"""独立导入Worker：PG状态＋移植的LangGraph＋MinIO/Milvus。"""
import hashlib
import json
import logging
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import select
from redis.exceptions import RedisError

from app.auth import permissions
from app.config import get_settings
from app.errors import AppError, ValidationBusinessError
from app.import_attachments import restore_attachments
from app.ingestion_progress import current_progress, finish_stage, record_images, start_stage
from app.ingestion_limits import MAX_CHUNKS_PER_REVISION, MAX_CHUNK_BYTES, safe_import_basename
from app.ingestion_recovery import IMPORT_ACTOR_KEY, WORKER_RESULT_KEY, worker_identity
from app.models import Task, Revision, KnowledgeUnit, Chunk, User


class ImportCancelled(Exception):
    pass


def execute_import(sessions, publisher, task_id, attempt_id):
    with sessions() as db:
        task = db.scalar(select(Task).where(
            Task.id == task_id, Task.attempt_id == attempt_id,
            Task.status == "queued", Task.kind == "knowledge_import",
        ).with_for_update())
        if task is None:
            return
        task.status, task.phase = "running", "prepare"
        task.updated_at = datetime.now(timezone.utc)
        task.result = {**task.result, WORKER_RESULT_KEY: worker_identity(attempt_id)}
        start_stage(task, "prepare", task.updated_at)
        initial_progress = current_progress(task)
        db.commit()

    def emit(kind, payload):
        try:
            publisher.publish(task_id, attempt_id, kind, payload)
        except (RedisError, OSError):
            pass  # PG状态仍可查询；通知失败不重复业务处理。

    def check(db, *, lock=True):
        statement = select(Task).where(Task.id == task_id)
        task = db.scalar(statement.with_for_update() if lock else statement)
        if task.attempt_id != attempt_id or task.cancel_requested or task.status != "running":
            raise ImportCancelled()
        user = db.get(User, task.result.get(IMPORT_ACTOR_KEY, task.owner_id))
        if not user or not user.enabled or user.token_version != task.owner_token_version or not (
                {"knowledge.write", "knowledge.manage_all"} & permissions(user)):
            raise PermissionError("IMPORT_PERMISSION_CHANGED")
        rev = db.get(Revision, task.revision_id)
        unit = db.get(KnowledgeUnit, rev.unit_id)
        if unit.deleted:
            raise ImportCancelled()
        return task, rev, unit

    def checkpoint(values, *, images=None):
        with sessions() as db:
            task, _, _ = check(db)
            task.result = {**task.result, **values}
            if images is not None:
                record_images(task, images)
                task.updated_at = datetime.now(timezone.utc)
                progress, phase = current_progress(task), task.phase
            db.commit()
        if images is not None:
            emit("progress", {"node": phase, "phase": phase, "ingestion_progress": progress})

    def on_node_start(node, state):
        with sessions() as db:
            task, _, _ = check(db)
            now = datetime.now(timezone.utc)
            if task.phase == "prepare":
                finish_stage(task, "completed", now, node="prepare")
            task.phase, task.updated_at = node, now
            start_stage(task, node, now)
            progress = current_progress(task)
            db.commit()
        emit("progress", {"node": node, "phase": node, "chunk_count": len(state.get("chunks", [])),
                          "ingestion_progress": progress})

    def vision_settings():
        from app.operations_model_config import resolve_model_settings
        with sessions() as db:
            check(db, lock=False)
            return resolve_model_settings(db, settings, "vision")

    def verify_active():
        with sessions() as db:
            check(db, lock=False)

    emit("task_started", {"phase": "prepare", "ingestion_progress": initial_progress})
    try:
        from app.integrations.minio import MinioStorage
        from app.workflows.ingestion.graph import IngestionGraphRunner
        from app.workflows.ingestion.markdown_images import image_object_keys
        from app.workflows.ingestion.nodes.process_markdown_images import ProcessMarkdownImages
        from app.workflows.ingestion.nodes.split_document import SplitDocument
        from app.workflows.ingestion.nodes.convert_to_markdown import ConvertToMarkdown
        settings = get_settings()
        storage = MinioStorage.from_settings(settings)
        with sessions() as db:
            task, rev, unit = check(db)
            original_key, filename, title = rev.original_object_key, rev.filename, rev.file_title
            revision_id, unit_id = rev.id, unit.id
            existing = list(db.scalars(select(Chunk).where(Chunk.revision_id == rev.id).order_by(Chunk.chunk_index)))
            frozen = [{"content": c.content, "title_path": c.title_path} for c in existing]
            requested = rev.requested_chunks
            markdown, batch_id = rev.markdown, task.result.get("mineru_batch_id")
            images = task.result.get("images", [])
            warnings = task.result.get("warnings", [])
            description_cache = task.result.get("image_description_cache", {})
            uploaded_images = task.result.get("uploaded_images", {})
            inherited = []
            if rev.provenance_revision_id and markdown is None:
                previous_task = db.scalar(select(Task).where(Task.revision_id == rev.provenance_revision_id))
                inherited = previous_task.result.get("images", []) if previous_task else []
        directory = settings.workspace_dir / datetime.now().strftime("%Y%m%d") / attempt_id
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / ("cached.md" if markdown is not None else filename)
        if markdown is not None:
            path.write_text(markdown, encoding="utf-8")
        else:
            if not safe_import_basename(filename):
                raise ValidationBusinessError("原文件名不能用作本地文件名", code="IMPORT_FILENAME_INVALID")
            storage.download_file(object_name=original_key, file_path=path)
            if uploaded_images:
                restore_attachments(storage, path, f"knowledge_hub/v1/{unit_id}/{revision_id}", uploaded_images)

        class FrozenSplit(SplitDocument):
            def process(self, state):
                chunks = frozen or (state["chunks"] if requested else None)
                if not chunks:
                    return super().process(state)
                return {"chunks": [{**c, "chunk_index": i,
                    "chunk_id": hashlib.sha256(f"{revision_id}:{i}:{c['content']}".encode()).hexdigest(),
                    "image_object_keys": image_object_keys(c["content"], state["images"])}
                    for i, c in enumerate(chunks)]}

        converter = ConvertToMarkdown(batch_id=batch_id, checkpoint=checkpoint)
        image_processor = ProcessMarkdownImages(
            checkpoint=checkpoint, description_cache=description_cache, inherited_images=inherited,
            saved_images=uploaded_images, requested_chunks=requested, frozen=markdown is not None,
            vision_settings=vision_settings, verify_active=verify_active,
        )
        runner = IngestionGraphRunner({
            "split_document": FrozenSplit(), "convert_to_markdown": converter,
            "process_markdown_images": image_processor,
        }, on_node_start=on_node_start)
        state = {"task_id": attempt_id, "unit_id": unit_id, "source_id": revision_id,
                 "original_filename": filename, "file_title": title, "original_object_key": original_key,
                 "workspace_dir": str(settings.workspace_dir), "local_file_path": str(path),
                 "images": images, "warnings": warnings, "chunks": []}
        for updates in runner.graph.stream(state, stream_mode="updates"):
            for node, data in updates.items():
                state.update(data)
                if node == "attach_metadata":
                    text = Path(state["markdown_path"]).read_text(encoding="utf-8-sig")
                    chunks = state["chunks"]
                    if (not chunks or len(chunks) > MAX_CHUNKS_PER_REVISION
                            or any(len(c["content"].encode("utf-8")) > MAX_CHUNK_BYTES for c in chunks)):
                        raise ValidationBusinessError(
                            f"切片须为 1～{MAX_CHUNKS_PER_REVISION} 个，单个切片最多 {MAX_CHUNK_BYTES} 字节",
                            code="CHUNK_LIMIT_EXCEEDED",
                        )
                    object_key = f"knowledge_hub/v1/{unit_id}/{revision_id}/normalized.md"
                    text_bytes = text.encode("utf-8")
                    with sessions() as db:
                        check(db)
                    # 网络写入不占用任务行锁；完成后再校验是否仍可提交本尝试。
                    storage.upload_bytes(object_name=object_key, content=text_bytes, content_type="text/markdown")
                with sessions() as db:
                    task, rev, unit = check(db)
                    if node == "process_markdown_images":
                        task.result = {**task.result, "images": state["images"], "warnings": state["warnings"]}
                    if node == "attach_metadata":
                        if not existing:
                            for c in chunks:
                                db.add(Chunk(id=c["chunk_id"], revision_id=revision_id, chunk_index=c["chunk_index"],
                                    title_path=c["title_path"], content=c["content"], content_hash=c["content_hash"]))
                        rev.markdown, rev.parsed_hash = text, hashlib.sha256(text_bytes).hexdigest()
                        rev.markdown_object_key = object_key
                    task.updated_at = datetime.now(timezone.utc)
                    finish_stage(task, "completed", task.updated_at, node=node)
                    progress = current_progress(task)
                    db.commit()
                emit("progress", {"node": node, "phase": node, "chunk_count": len(state["chunks"]),
                                  "ingestion_progress": progress})
        with sessions() as db:
            task, rev, _ = check(db)
            manifest = sorted((c["chunk_id"], c["content_hash"]) for c in state["chunks"])
            rev.manifest_hash = hashlib.sha256(json.dumps(manifest).encode()).hexdigest()
            rev.status, task.status, task.phase = "ready", "completed", "ready"
            task.result = {**task.result, "chunk_count": len(manifest), "revision_id": revision_id}
            task.error_code = None
            task.updated_at = datetime.now(timezone.utc)
            progress = current_progress(task)
            db.commit()
        emit("task_completed", {"status": "completed", "revision_id": revision_id,
                                "ingestion_progress": progress})
    except Exception as error:
        code = error.code if isinstance(error, AppError) else (
            "IMPORT_PERMISSION_CHANGED" if isinstance(error, PermissionError) else "IMPORT_FAILED")
        with sessions() as db:
            task = db.scalar(select(Task).where(Task.id == task_id).with_for_update())
            if task.attempt_id != attempt_id or task.status not in {"running", "cancelled"}:
                return
            cancelled = isinstance(error, ImportCancelled) or task.cancel_requested
            if cancelled:
                task.status, task.phase, task.error_code = "cancelled", "cancelled", None
            else:
                logging.getLogger(__name__).warning("import_failed task_id=%s code=%s exception=%s",
                                                   task_id, code, type(error).__name__)
                task.status, task.error_code = "failed", code
                message = error.message if isinstance(error, AppError) else "处理已中断，请检查任务后重试"
                task.result = {**task.result, "error_message": message}
                if isinstance(error, AppError) and error.details.get("node"):
                    task.phase = error.details["node"]
            db.get(Revision, task.revision_id).status = task.status
            task.updated_at = datetime.now(timezone.utc)
            finish_stage(task, task.status, task.updated_at)
            progress = current_progress(task)
            db.commit()
        emit("task_cancelled" if cancelled else "task_failed", {"status": task.status,
             "error_code": task.error_code, "phase": task.phase, "error_message": task.result.get("error_message"),
             "ingestion_progress": progress})
