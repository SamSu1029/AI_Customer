"""把实际引用中的图片匹配到当前修订的附件清单。"""
from pathlib import PurePosixPath
from urllib.parse import quote

from sqlalchemy import select

from app.errors import ValidationBusinessError
from app.ingestion_limits import safe_import_basename
from app.models import Chunk, Revision, Task
from app.workflows.ingestion.markdown_images import IMAGE_MIME_TYPES, attachment_name, image_references


def cited_images(db, turn, *, chunk_id=None):
    """调用方已校验整轮依据可用。仅汇总当前尝试实际引用的图片。"""
    if turn.status != "completed" or not turn.citations:
        return []
    task = db.get(Task, turn.task_id)
    if not task or task.status != "completed" or task.attempt_id != turn.attempt_id:
        return []

    references = []
    for citation in turn.citations:
        if chunk_id is not None and citation["chunk_id"] != chunk_id:
            continue
        chunk = db.get(Chunk, citation["chunk_id"])
        revision = db.get(Revision, chunk.revision_id) if chunk else None
        if not revision:
            continue
        for _, _, path in image_references(chunk.content):
            try:
                name = attachment_name(path)
            except ValidationBusinessError:
                continue
            if not name:
                continue
            relative_path = PurePosixPath(name)
            if relative_path.suffix.lower() in IMAGE_MIME_TYPES and all(
                safe_import_basename(part) for part in relative_path.parts
            ):
                references.append((citation["citation_id"], revision.id, revision.unit_id, name))
    if not references:
        return []

    revision_ids = {revision for _, revision, _, _ in references}
    manifests = {revision: {item["image_name"]: item for item in result.get("images", [])}
                 for revision, result in db.execute(select(Task.revision_id, Task.result).where(
                     Task.revision_id.in_(revision_ids), Task.kind == "knowledge_import", Task.status == "completed"))}
    images = {}
    for citation_id, revision, unit, name in references:
        attachment = manifests.get(revision, {}).get(name)
        key = attachment.get("object_key") if attachment else None
        if not isinstance(key, str) or not key.startswith(f"knowledge_hub/v1/{unit}/"):
            continue
        image_id = (revision, name)
        if image_id not in images:
            description = attachment.get("description")
            images[image_id] = {"name": name, "description": description if isinstance(description, str) else "",
                                "url": f"/api/v1/knowledge/{unit}/revisions/{revision}/assets/{quote(name, safe='')}",
                                "citation_ids": []}
        if citation_id not in images[image_id]["citation_ids"]:
            images[image_id]["citation_ids"].append(citation_id)
    return list(images.values())
