"""把同批上传的图片按 Markdown 相对引用归入各自修订。"""
import hashlib
import json
from pathlib import Path

from fastapi import HTTPException

from app.errors import ExternalServiceError, ValidationBusinessError
from app.ingestion_limits import MAX_UPLOAD_BYTES, safe_import_basename
from app.workflows.ingestion.markdown_images import IMAGE_MIME_TYPES, attachment_name, image_references

MAX_ATTACHMENTS = 200
MAX_ATTACHMENT_BYTES = 100 * 1024 * 1024


def index_attachments(files):
    if len(files) > MAX_ATTACHMENTS:
        raise HTTPException(413, "每批最多200张附件图片")
    indexed, total = {}, 0
    for file in files:
        path = (file.filename or "").replace("\\", "/")
        parts = path.split("/")
        if "images" not in parts[:-1] or not all(safe_import_basename(part) for part in parts):
            raise HTTPException(422, "图片附件必须保留同级 images 目录相对路径")
        suffix = "." + parts[-1].rpartition(".")[-1].lower()
        mime = IMAGE_MIME_TYPES.get(suffix)
        if not mime or path in indexed:
            raise HTTPException(422, "附件图片格式不支持或相对路径重复")
        if file.size is not None and file.size > MAX_UPLOAD_BYTES:
            raise HTTPException(413, "单张附件图片不能超过20 MiB")
        content = file.file.read(MAX_UPLOAD_BYTES + 1)
        total += len(content)
        if not content or len(content) > MAX_UPLOAD_BYTES or total > MAX_ATTACHMENT_BYTES:
            raise HTTPException(413, "图片附件须非空，单张最多20 MiB，每批合计最多100 MiB")
        file.file.seek(0)
        indexed[path] = (file, mime, hashlib.sha256(content).hexdigest())
    return indexed


def referenced_attachments(markdown, document_path, indexed):
    directory, _, _ = document_path.rpartition("/")
    prefix = f"{directory}/images/" if directory else "images/"
    attached = {}
    for _, _, path in image_references(markdown):
        try:
            name = attachment_name(path)
        except ValidationBusinessError as error:
            raise HTTPException(error.http_status, error.message) from None
        if name is None:
            continue
        if Path(name).suffix.lower() not in IMAGE_MIME_TYPES:
            raise HTTPException(422, f"图片格式不支持：images/{name[:120]}")
        if prefix + name not in indexed:
            raise HTTPException(422, f"缺少 Markdown 附件 images/{name[:120]}，请选择包含 MD 和同级 images 的文件夹")
        attached[name] = indexed[prefix + name]
    return attached


def attachment_digests(attachments):
    return sorted((name, item[2]) for name, item in attachments.items())


def attachment_signature(attachments):
    if attachments:
        data = json.dumps(attachment_digests(attachments), ensure_ascii=False).encode()
        return hashlib.sha256(data).hexdigest()
    return None


def save_attachments(storage, prefix, attachments):
    saved = {}
    for name, (file, mime, digest) in attachments.items():
        file.file.seek(0)
        key = f"{prefix}/images/{name}"
        storage.upload_bytes(object_name=key, content=file.file.read(MAX_UPLOAD_BYTES + 1), content_type=mime)
        saved[name] = {"object_key": key, "sha256": digest}
    return saved


def restore_attachments(storage, markdown_path, prefix, manifest):
    directory = markdown_path.parent.resolve() / "images"
    for name, item in manifest.items():
        parts = name.split("/")
        key = f"{prefix}/images/{name}"
        if not all(safe_import_basename(part) for part in parts) or item["object_key"] != key:
            raise ValidationBusinessError("图片不属于当前修订", code="IMAGE_PATH_INVALID")
        target = directory.joinpath(*parts).resolve()
        if not target.is_relative_to(directory):
            raise ValidationBusinessError("图片路径超出附件目录", code="IMAGE_PATH_INVALID")
        target.parent.mkdir(parents=True, exist_ok=True)
        storage.download_file(object_name=key, file_path=target)
        with target.open("rb") as content:
            if hashlib.file_digest(content, "sha256").hexdigest() != item["sha256"]:
                raise ExternalServiceError("上传图片完整性校验失败", code="IMAGE_HASH_MISMATCH")
