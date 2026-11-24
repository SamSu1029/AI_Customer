"""检测导入文件类型。"""

from pathlib import Path
from typing import Any

from app.errors import ValidationBusinessError
from app.workflows.ingestion.base import NodeBase
from app.workflows.ingestion.state import IngestionState


class DetectDocumentType(NodeBase):
    """只识别文件类型；格式转换由后续转换节点负责。"""

    name = "detect_document_type"

    def process(self, state: IngestionState) -> dict[str, Any]:
        local_file_path = state.get("local_file_path")
        if not local_file_path:
            raise ValidationBusinessError("本地文件路径不能为空")

        local_file_path_obj = Path(local_file_path)
        if not local_file_path_obj.is_file():
            raise ValidationBusinessError("local_file_path不是普通文件或文件不存在")

        suffix = local_file_path_obj.suffix.lower()
        file_title = state.get("file_title") or local_file_path_obj.stem

        if suffix in {".md", ".markdown"}:
            return {
                "document_type": "md",
                "file_title": file_title,
                "markdown_path": str(local_file_path_obj),
            }
        if suffix == ".txt":
            return {"document_type": "txt", "file_title": file_title}
        if suffix == ".pdf":
            return {
                "document_type": "pdf",
                "file_title": file_title,
            }
        if suffix == ".docx":
            return {
                "document_type": "docx",
                "file_title": file_title,
            }

        raise ValidationBusinessError(
            "当前只支持 PDF、DOCX、TXT 和 Markdown 文件",
            code="UNSUPPORTED_DOCUMENT_TYPE",
            details={"suffix": suffix},
        )
