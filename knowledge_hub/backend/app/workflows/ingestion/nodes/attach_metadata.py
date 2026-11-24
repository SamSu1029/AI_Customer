"""切片元数据。"""
import json
import hashlib
import logging
from pathlib import Path
from typing import Any

from app.errors import ValidationBusinessError
from app.workflows.ingestion.base import NodeBase
from app.workflows.ingestion.state import IngestionState


class AttachMetadata(NodeBase):
    """补齐本项目版本与来源信息。"""

    name = "attach_metadata"

    def process(self, state: IngestionState) -> dict[str, Any]:
        chunks = state.get("chunks")
        if not chunks:
            raise ValidationBusinessError("文档切片不能为空")

        source_id = state.get("source_id")
        if not source_id:
            raise ValidationBusinessError("文档来源 ID 不能为空")

        file_title = state.get("file_title")
        if not file_title:
            raise ValidationBusinessError("文件标题不能为空")

        original_object_key = state.get("original_object_key")
        if not original_object_key:
            raise ValidationBusinessError("原文件对象路径不能为空")

        metadata = {
            "source_id": source_id,
            "file_title": file_title,
            "original_object_key": original_object_key,
        }

        chunks_with_metadata = [
            {
                **chunk,
                **metadata,
                "unit_id": state["unit_id"], "revision_id": state["source_id"],
                "content_hash": hashlib.sha256(chunk["content"].encode("utf-8")).hexdigest(),
            }
            for chunk in chunks
        ]

        return {"chunks": chunks_with_metadata}

