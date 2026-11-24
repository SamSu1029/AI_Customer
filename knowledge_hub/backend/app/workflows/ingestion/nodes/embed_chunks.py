"""使用 BGE-M3 为文档切片生成稠密向量和稀疏向量。"""

import json
import logging
import os
from pathlib import Path
from typing import Any

from app.errors import ExternalServiceError, ValidationBusinessError
from app.integrations.embedding import get_bge_m3_embedding
from app.workflows.ingestion.base import NodeBase
from app.workflows.ingestion.state import IngestionState


logger = logging.getLogger(__name__)


class EmbedChunks(NodeBase):
    """拼接切片的检索文本，分批生成 Dense 与 Sparse 向量。"""

    name = "embed_chunks"

    def process(self, state: IngestionState) -> dict[str, Any]:
        """分批向量化 State 中的 chunks，并将向量直接写回每个切片。"""

        chunks = state.get("chunks")
        if not chunks:
            raise ValidationBusinessError("chunks不能为空")

        # 使用同一个 batch_size 控制步长和切片范围，避免批次之间遗漏数据。
        batch_size = 10
        for i in range(0, len(chunks), batch_size):
            chunk_k_list = chunks[i : i + batch_size]

            # 文件名和标题路径为正文补充上下文，使脱离原文的 chunk 仍可被准确检索。
            chunk_k_content_list = [
                f"文件：{chunk['file_title']}\n"
                f"标题路径：{' / '.join(chunk['title_path'])}\n"
                f"正文：{chunk['content']}"
                for chunk in chunk_k_list
            ]

            # 模型加载和推理属于外部模型组件边界，失败时转换为统一异常。
            try:
                embedding = get_bge_m3_embedding(chunk_k_content_list)
            except Exception as error:
                raise ExternalServiceError("BGE-M3 向量化失败") from error

            dense_vectors = embedding.get("dense", [])
            sparse_vectors = embedding.get("sparse", [])

            # 数量一致后才能按下标写回，否则可能把向量关联到错误的 chunk。
            if len(dense_vectors) != len(chunk_k_list) or len(sparse_vectors) != len(
                chunk_k_list
            ):
                raise ExternalServiceError(
                    "BGE-M3 返回的向量数量与切片数量不一致",
                    details={
                        "chunk_count": len(chunk_k_list),
                        "dense_count": len(dense_vectors),
                        "sparse_count": len(sparse_vectors),
                    },
                )

            # 模型返回顺序与输入顺序一致，因此使用批次内下标完成一一对应。
            for idx, chunk in enumerate(chunk_k_list):
                chunk["dense_vector"] = dense_vectors[idx]
                chunk["sparse_vector"] = sparse_vectors[idx]

        return {"chunks": chunks}

